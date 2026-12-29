"""Read the verified little-endian GDB layout without writing to the source."""

from collections import defaultdict
from copy import deepcopy
from csv import Error as CsvError
from csv import reader as csv_reader
from dataclasses import dataclass
from itertools import pairwise
from math import isclose, isfinite
from mmap import ACCESS_READ, mmap
from os import fstat
from pathlib import Path
from struct import Struct, unpack_from
from types import MappingProxyType
from typing import TypedDict

import numpy as np
import pandas as pd

from .codec import decode_stream, validate_stream_header
from .crs import CrsInfo
from .exceptions import GdbFormatError, UnsupportedGdbFeatureError

_SOURCE_FORMAT = "Geosoft GeoDatabase"  # Stable label in existing read_line/read_all results.
_HEADER_FIELDS = {
    "flags": 0x04, "version": 0x08, "hdr_body_size": 0x0C,
    "max_chans": 0x18, "max_blobs": 0x1C, "undo_pool_size": 0x20,
    "max_lines": 0x24, "max_users": 0x28, "n_obj_total": 0x2C,
    "blob_obj_base": 0x30, "user_obj_base": 0x34, "undo_obj_base": 0x38,
    "n_syms": 0x40, "blob_sym_base": 0x44, "line_sym_base": 0x48,
    "chan_sym_base": 0x4C, "user_sym_base": 0x50, "page_size": 0x64,
    "sym_table_end": 0x68, "first_data_page": 0x6C, "data_page_count": 0x70,
    "compression_level": 0x78,
}
_OBJ = Struct("<IH")
_BLOCK = Struct("<4sIIIII")
_CHANNEL = Struct("<IIddIi")
_RAW_CHANNEL = Struct("<ddIi")
_SYMBOL_SIZE = 128
_ALLOCATED = 0x80000000
_REL_PAGE = 0x3FFFFFFF
_FRAME_COLUMNS = ("SOURCE_FORMAT", "LINE", "FIDUCIAL")
_NUMERIC = {2: "<i2", 3: "<i4", 4: "<f4", 5: "<f8"}
_DUMMY_BITS = {2: 0x8001, 3: 0x80000001, 4: 0xF49DC5AE, 5: 0xC693B8B5B5056E17}
_BF_OUTER = b"\xff\x00\xf0\x0f"
_BF_SECTION = b"\xff\x00\xe1\x1e"
_BF_BODY_MAGIC = b"\x00\x1a\xcc\xff"
_ASCII_BLOBS = {"ATLAS.GDB.LASTACCESSED": 128, "GRIDGEN_BLOB_X": 64, "GRIDGEN_BLOB_Y": 64}


class _SymbolInfo(TypedDict):
    name: str
    symbol: int
    source_format: str
    reg: dict[str, str]


class LineInfo(_SymbolInfo):
    """Catalog entry returned by list_lines."""

    category: int
    type: int
    kind: str
    version: int
    version_major: int
    version_minor: int
    date: float
    number: int
    flight: int
    sentinel_f32: float
    sentinel_low: float
    sentinel_high: float


class ChannelInfo(_SymbolInfo):
    """Catalog entry returned by list_channels."""

    dtype: int
    type: int
    width: int
    decimal: int
    protect: int
    default_fid_inc: float
    attr: int
    array: int
    unit: str | None
    label: str
    class_name: str | None
    formula: str | None


def _u32(buffer, offset):
    return unpack_from("<I", buffer, offset)[0]


def _ascii(field, where, *, require_nul=True):
    value, separator, _ = field.partition(b"\x00")
    if require_nul and not separator:
        raise GdbFormatError(f"Missing NUL terminator in {where}")
    try:
        return value.decode("ascii")
    except UnicodeDecodeError as exc:
        raise UnsupportedGdbFeatureError(f"Non-ASCII text in {where}") from exc


def _header(data):
    if len(data) < 16:
        raise GdbFormatError("Truncated file header")
    if data[:4] != b"!CBD":
        raise GdbFormatError(f"Unknown file magic {data[:4].hex(' ')}")
    version = _u32(data, 8)
    if version != 0x10020000:
        raise UnsupportedGdbFeatureError(f"GDB header version {version:#010x}")
    if len(data) < 280:
        raise GdbFormatError("Truncated 280-byte file header")
    h = {key: _u32(data, offset) for key, offset in _HEADER_FIELDS.items()}
    for key, value in (("flags", 0), ("hdr_body_size", 264),
                       ("page_size", 1024)):
        if h[key] != value:
            raise UnsupportedGdbFeatureError(f"Header {key}={h[key]}, expected {value}")
    if h["compression_level"] not in (0, 1):
        raise UnsupportedGdbFeatureError(f"Header compression_level={h['compression_level']}")
    h["layout_flags"] = h["compression_level"]  # Phase 1 compatibility alias.

    lines, chans, blobs, users = (h[k] for k in (
        "max_lines", "max_chans", "max_blobs", "max_users"
    ))
    pairs = lines * chans
    expected = {
        "blob_obj_base": pairs, "user_obj_base": pairs + blobs,
        "undo_obj_base": pairs + blobs + users,
        "n_obj_total": pairs + blobs + users + h["undo_pool_size"],
        "n_syms": blobs + lines + chans + users,
        "blob_sym_base": 0, "line_sym_base": blobs,
        "chan_sym_base": blobs + lines, "user_sym_base": blobs + lines + chans,
    }
    for key, value in expected.items():
        if h[key] != value:
            raise GdbFormatError(f"Header {key}={h[key]}, calculated {value}")
    for offset, key in (
        (0x3C, "undo_obj_base"), (0x54, "max_blobs"), (0x58, "max_lines"),
        (0x5C, "max_chans"), (0x60, "max_users"),
    ):
        if _u32(data, offset) != h[key]:
            raise GdbFormatError(f"Header copy at {offset:#x} disagrees with {key}")

    h["obj_table_off"] = 16 + h["hdr_body_size"]
    h["sym_table_off"] = h["obj_table_off"] + h["n_obj_total"] * _OBJ.size
    h["data_offset"] = h["first_data_page"] * h["page_size"]
    if h["sym_table_end"] != h["sym_table_off"] + h["n_syms"] * _SYMBOL_SIZE:
        raise GdbFormatError("Symbol table end disagrees with table size")
    if h["sym_table_end"] > h["data_offset"]:
        raise GdbFormatError("Symbol table overlaps data pages")
    if h["data_offset"] + h["data_page_count"] * h["page_size"] != len(data):
        raise GdbFormatError("Declared page extent disagrees with file size")
    h["file_size"] = len(data)
    return MappingProxyType(h)


@dataclass(frozen=True)
class _Block:
    offset: int
    used_bytes: int
    owner: int
    kind: int
    top: int


@dataclass(frozen=True)
class _ChannelData:
    offset: int
    stored_bytes: int
    raw_bytes: int
    kind: int
    dtype: int
    grid: tuple[float, float, int]


def _blocks(data, header):
    objects = {}
    ranges = []
    page_size = header["page_size"]
    for oid in range(header["n_obj_total"]):
        entry = header["obj_table_off"] + oid * _OBJ.size
        raw_page, pages = _OBJ.unpack_from(data, entry)
        relative, top = raw_page & _REL_PAGE, raw_page >> 30
        if top < 2:
            if relative or pages:
                raise GdbFormatError(f"Unallocated object {oid} has a page extent")
            if top == 1 and oid < header["undo_obj_base"]:
                raise GdbFormatError(f"Primary object {oid} is marked as a free undo slot")
            continue
        if not pages or relative + pages > header["data_page_count"]:
            raise GdbFormatError(f"Object {oid} has an invalid page extent")
        offset = header["data_offset"] + relative * page_size
        magic, alloc, used, owner, flags, kind = _BLOCK.unpack_from(data, offset)
        if magic != b"\xcc\xcc\x00\xff":
            raise GdbFormatError(f"Object {oid}: unknown block magic {magic.hex(' ')}")
        if alloc != pages or not 1 <= used <= alloc:
            raise GdbFormatError(f"Object {oid}: inconsistent allocated/used pages")
        if flags != _ALLOCATED:
            raise UnsupportedGdbFeatureError(f"Object {oid}: block flags {flags:#x}")
        if kind not in (100, 200, 202):
            raise UnsupportedGdbFeatureError(f"Object {oid}: block_kind {kind}")
        if owner >= header["undo_obj_base"]:
            raise GdbFormatError(f"Object {oid}: block identifies owner {owner} outside primary range")
        if oid < header["undo_obj_base"]:
            if owner != oid:
                raise GdbFormatError(f"Object {oid}: block identifies owner {owner}")
            if oid >= header["user_obj_base"]:
                raise UnsupportedGdbFeatureError(f"Allocated user object {oid}")
        if owner < header["blob_obj_base"]:
            allowed = (200, 202) if header["compression_level"] == 1 else (200,)
        else:
            allowed = (100,)
        if kind not in allowed:
            raise GdbFormatError(f"Object {oid}: block_kind {kind} incompatible with owner {owner}")
        objects[oid] = _Block(offset, used * page_size, owner, kind, top)
        ranges.append((relative, relative + pages, oid))

    ranges.sort()
    for (_, end, oid), (start, _, other) in pairwise(ranges):
        if end > start:
            raise GdbFormatError(f"Overlapping allocations for objects {oid} and {other}")

    undo_owners = set()
    for oid, block in objects.items():
        if oid < header["undo_obj_base"] or block.top != 2:
            continue
        primary = objects.get(block.owner)
        if primary is None or primary.top != 3 or block.owner in undo_owners:
            raise GdbFormatError(f"Undo object {oid}: inconsistent primary owner {block.owner}")
        undo_owners.add(block.owner)
    for oid, block in objects.items():
        if oid < header["undo_obj_base"] and block.top == 3 and oid not in undo_owners:
            raise GdbFormatError(f"Primary object {oid} has a missing undo backup")
    return objects


def _bf_sections(data, offset, name, *, indexed=False):
    """Validate a BF envelope and yield the bodies of its framed sections."""
    def end_of(pos, limit, magic):
        if pos + 32 > limit:
            raise GdbFormatError(f"Truncated BF header in {name}")
        if data[pos:pos + 4] != magic:
            raise GdbFormatError(f"Unknown BF magic in {name} at {pos:#x}")
        size, _, version = unpack_from("<III", data, pos + 4)
        if version != 1:
            raise UnsupportedGdbFeatureError(f"BF version {version} in {name}")
        end = pos + 32 + size
        if end > limit:
            raise GdbFormatError(f"BF body exceeds its container in {name}")
        return end

    end = end_of(offset, len(data), _BF_OUTER)
    if end != len(data):
        raise GdbFormatError(f"BF outer size disagrees with blob {name}")
    sections = []
    pos = offset + 32
    while pos < end:
        stop = end_of(pos, end, _BF_SECTION)
        if indexed and data[pos + 16:pos + 32] != bytes([len(sections)]) * 16:
            raise GdbFormatError(f"Invalid BF section index in {name}")
        sections.append(data[pos + 32:stop])
        pos = stop
    return sections


def _reg(data, name):
    if len(data) < 0x80:
        raise GdbFormatError(f"Truncated REG blob {name}")
    if data[0x60:0x64] != b"REG " or data[0x70:0x74] != b"VV  ":
        raise UnsupportedGdbFeatureError(f"Unknown REG magic in blob {name}")
    elem, count = unpack_from("<iI", data, 0x78)
    if elem != -256:
        raise UnsupportedGdbFeatureError(f"REG element type {elem} in blob {name}")
    if 0x80 + count * 256 + 4 != len(data):
        raise GdbFormatError(f"REG slot count disagrees with blob {name} length")
    result = {}
    for pos in range(0x80, len(data) - 4, 256):
        tail = data[pos : pos + 256].split(b"\x00", 2)
        if len(tail) != 3 or not tail[0]:
            raise GdbFormatError(f"Invalid key/value slot in REG blob {name}")
        key = _ascii(tail[0], name, require_nul=False)
        if key in result:
            raise GdbFormatError(f"Duplicate REG key {key!r} in blob {name}")
        result[key] = _ascii(tail[1], name, require_nul=False)
    return result


def _parse_ipj(data, name):
    layouts = {940: [560, 92, 64, 64], 1044: [560, 92, 64, 64, 72]}
    if len(data) - 0x1C not in layouts:
        raise GdbFormatError(f"Invalid IPJ payload size in {name}")
    if data[0x2C:0x30] != b"IPJ\x00":
        raise GdbFormatError(f"Invalid IPJ BF tag in {name}")
    sections = _bf_sections(data, 0x1C, name, indexed=True)
    if [len(section) for section in sections] != layouts[len(data) - 0x1C]:
        raise GdbFormatError(f"Invalid IPJ section layout in {name}")
    if data[0x5C:0x60] != _BF_BODY_MAGIC or data[0x60:0x64] != b" JPI":
        raise UnsupportedGdbFeatureError(f"Unknown IPJ magic in blob {name}")
    version = _u32(data, 0x64)
    if version != 1:
        raise UnsupportedGdbFeatureError(f"IPJ version {version} in blob {name}")
    method = _u32(data, 0xA8)
    if method not in (1, 11):
        raise UnsupportedGdbFeatureError(f"IPJ method {method} in {name}")
    authority = epsg = tail_method = None
    if len(sections) == 5:
        authority = _ascii(sections[4][:64], f"{name}.authority") or None
        code, tail_method = unpack_from("<II", sections[4], 64)
        epsg = (code or None) if authority == "EPSG" else None
        if tail_method != method:
            raise GdbFormatError(f"Inconsistent IPJ method IDs in {name}")
    strings = {"name": 0x68, "datum": 0xB4, "ellipsoid": 0xF4, "datum_transform": 0x14C,
               "units": 0x1C4, "projection": 0x20C}
    result = {key: _ascii(data[start:start + 64], f"{name}.{key}")
              for key, start in strings.items()}
    result["a"], result["e"], result["prime_meridian"] = unpack_from("<3d", data, 0x134)
    params = tuple(None if value == -1e32 else value for value in unpack_from("<8d", data, 0x24C))
    result.update(version=version, authority=authority, epsg=epsg, method_id=method,
                  tail_method_id=tail_method,
                  helmert_7param=unpack_from("<7d", data, 0x18C),
                  unit_scale=unpack_from("<d", data, 0x204)[0], proj_params=params,
                  orientation=sections[1], warp=sections[2], vertical=sections[3])
    if method == 11:
        result.update(lat_origin=params[0], lon_origin=params[1], scale_factor=params[4],
                      false_easting=params[5], false_northing=params[6])
    return result


def _element_size(dtype):
    if dtype in _NUMERIC:
        return np.dtype(_NUMERIC[dtype]).itemsize
    if dtype < 0:
        return -dtype
    raise UnsupportedGdbFeatureError(f"Unsupported channel dtype {dtype}")


def _grid_shift(reference, other):
    """Return the channel's starting index on a reference grid with the same step."""
    start, inc, _ = reference
    other_start, other_inc, _ = other
    tolerance = min(1e-9, abs(inc) * 1e-3) if inc else 0
    if isclose(inc, other_inc, rel_tol=1e-12, abs_tol=tolerance):
        if start == other_start:
            return 0
        if inc:
            steps = (other_start - start) / inc
            if isfinite(steps):
                shift = round(steps)
                # Compare displacement, without a relative tolerance on the absolute origin.
                if abs(steps - shift) <= min(1e-3, max(tolerance / abs(inc), abs(steps) * 1e-12)):
                    return shift
    return None


def _crs_from_reg(reg):
    if not reg:
        return {}
    try:
        fields = {key: next(csv_reader([value], strict=True), []) for key, value in reg.items()
                  if key in {"_PJ_NAME", "_PJ_DATUM_TRANSFORM", "_PJ_ELLIPSOID",
                             "_PJ_PROJECTION", "_PJ_UNITS"}}
    except CsvError as exc:
        raise GdbFormatError("Invalid quoted CRS REG field") from exc
    result = {}
    for key, names in (
        ("_PJ_NAME", ("name",)), ("_PJ_DATUM_TRANSFORM", ("datum_transform",)),
        ("_PJ_ELLIPSOID", ("ellipsoid", "a", "e", "prime_meridian")),
        ("_PJ_UNITS", ("units", "unit_scale")),
        ("_PJ_PROJECTION", ("projection", "lat_origin", "lon_origin", "scale_factor",
                            "false_easting", "false_northing")),
    ):
        values = fields.get(key, [])
        if values:
            result[names[0]] = values[0]
        if key == "_PJ_PROJECTION" and result.get("projection") != "Transverse Mercator":
            continue
        try:
            for field, value in zip(names[1:], values[1:]):
                result[field] = float(value)
        except ValueError as exc:
            raise GdbFormatError(f"Invalid numeric value in CRS REG field {key}") from exc
    if result.get("projection") == "Transverse Mercator":
        result["method_id"] = 11
    elif fields.get("_PJ_PROJECTION") == [] and result.get("units") == "dega":
        result["method_id"] = 1
    transform = fields.get("_PJ_DATUM_TRANSFORM", [])
    if len(transform) == 8:
        try:
            result["helmert_7param"] = tuple(map(float, transform[1:]))
        except ValueError as exc:
            raise GdbFormatError("Invalid Helmert parameters in CRS REG") from exc
    return result


class GdbDatabase:
    """Read a supported GDB file. Use as a context manager to release its mapping."""

    def __init__(self, path):
        self.path = Path(path)
        self._data = None
        try:
            with self.path.open("rb") as source:
                if fstat(source.fileno()).st_size < 16:
                    raise GdbFormatError("Truncated file header")
                self._data = mmap(source.fileno(), 0, access=ACCESS_READ)
            self.header = _header(self._data)
            self._objects = _blocks(self._data, self.header)
            self._creation_date = None
            self._lines, self._channels, self._blobs = self._read_symbols()
            self._registers, self._projections = self._read_blobs()
            self._channel_data = self._read_channel_headers()
            self._metadata = self._read_database_metadata()
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        self._require_open()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        if self._data is not None:
            self._data.close()
            self._data = None

    def _require_open(self):
        if self._data is None:
            raise ValueError("GDB database is closed")

    def _read_symbols(self):
        h = self.header
        lines, channels, blobs = {}, {}, {}
        for symbol in range(h["n_syms"]):
            begin = h["sym_table_off"] + symbol * _SYMBOL_SIZE
            record = self._data[begin : begin + _SYMBOL_SIZE]
            category, status = unpack_from("<hH", record, 0x4C)
            if status == 1:
                continue
            if status != 0 and not (status == 2 and symbol >= h["user_sym_base"]):
                raise UnsupportedGdbFeatureError(f"Symbol {symbol}: unsupported status {status}")
            name = _ascii(record[:64], f"symbol {symbol} name")
            if not name:
                raise GdbFormatError(f"Active symbol {symbol} has an empty name")
            info = {"name": name, "symbol": symbol, "source_format": _SOURCE_FORMAT}
            if symbol < h["line_sym_base"]:
                group = blobs
                info["size"] = _u32(record, 0x54)
            elif symbol < h["chan_sym_base"]:
                group = lines
                major, minor, date, number, line_type, flight = unpack_from("<HHdiii", record, 0x50)
                if category != 100 or line_type not in (0, 2) or (major, minor) != (0, 0):
                    raise UnsupportedGdbFeatureError(
                        f"Line {name}: category={category}, type={line_type}, version={major}.{minor}"
                    )
                sentinel_f32, sentinel_low, sentinel_high = unpack_from("<fdd", record, 0x68)
                info.update(category=category, type=line_type, version=minor,
                            version_major=major, version_minor=minor, date=date,
                            number=number, flight=flight, kind="tie" if line_type == 2 else "traverse",
                            sentinel_f32=sentinel_f32, sentinel_low=sentinel_low,
                            sentinel_high=sentinel_high)
            elif symbol < h["user_sym_base"]:
                group = channels
                _element_size(category)
                width, decimal, protect = unpack_from("<3H", record, 0x56)
                attr, array = unpack_from("<HH", record, 0x6C)
                if array == 0:
                    raise UnsupportedGdbFeatureError(f"Channel {name}: array={array}")
                info.update(dtype=category, type=category, width=width, decimal=decimal,
                            protect=protect, default_fid_inc=unpack_from("<d", record, 0x64)[0],
                            attr=attr, array=array)
            else:
                if name == "SUPER":
                    self._creation_date = unpack_from("<d", record, 0x40)[0]
                continue
            if name in group:
                raise GdbFormatError(f"Duplicate active symbol name {name!r}")
            group[name] = info
        return lines, channels, blobs

    def _blob_data(self, oid, block, declared_size=None):
        size = _u32(self._data, block.offset + 0x18)
        if 0x1C + size > block.used_bytes:
            raise GdbFormatError(f"Blob object {oid}: payload exceeds used allocation")
        if declared_size is not None and size != declared_size:
            raise GdbFormatError(f"Blob object {oid}: payload size disagrees with symbol")
        return self._data[block.offset : block.offset + 0x1C + size]

    def _read_blobs(self):
        registers, projections = {}, {}
        h = self.header
        by_oid = {h["blob_obj_base"] + s["symbol"]: s for s in self._blobs.values()}
        for oid, symbol in by_oid.items():
            if oid not in self._objects:
                raise GdbFormatError(f"Active blob {symbol['name']} has no allocated object")
        for oid, block in self._objects.items():
            if not h["blob_obj_base"] <= oid < h["user_obj_base"]:
                continue
            if oid not in by_oid:
                raise GdbFormatError(f"Allocated blob object {oid} has no active symbol")
            symbol = by_oid[oid]
            name = symbol["name"]
            data = self._blob_data(oid, block, symbol["size"])
            if name.startswith("?|IPJ_"):
                projections[name[2:]] = _parse_ipj(data, name)
            elif len(data) >= 0x1C + 104 and data[0x60:0x64] == b"REG ":
                self._require_single_bf(data, 0x1C, name)
                registers[name] = _reg(data, name)
            elif data[0x1C:0x20] == _BF_OUTER and data[0x2C:0x30] == b"REG\x00":
                raise UnsupportedGdbFeatureError(f"Unknown REG magic in blob {name}")
        return registers, projections

    def list_blobs(self):
        """Return the names of all active blobs."""
        self._require_open()
        return sorted(self._blobs)

    def _named_blob(self, name):
        symbol = self._blobs[name]
        oid = self.header["blob_obj_base"] + symbol["symbol"]
        return self._blob_data(oid, self._objects[oid], symbol["size"])

    def read_blob(self, name):
        """Return the exact payload bytes, excluding the 28-byte block framing."""
        self._require_open()
        return self._named_blob(name)[0x1C:]

    @staticmethod
    def _require_single_bf(data, offset, name):
        sections = _bf_sections(data, offset, name)
        if len(sections) != 1:
            raise GdbFormatError(f"Expected one BF section in {name}")
        if not sections[0].startswith(_BF_BODY_MAGIC):
            raise GdbFormatError(f"Unknown BF section body magic in {name}")
        return sections[0]

    def _read_database_metadata(self):
        selection, display, extensions, activity = {}, [], None, None
        if "Line Selection" in self._blobs:
            flags = self.read_blob("Line Selection")
            if len(flags) != (self.header["max_lines"] + 7) // 8 * 8:
                raise GdbFormatError("Line Selection size disagrees with line capacity")
            selection = {name: bool(flags[item["symbol"] - self.header["line_sym_base"]])
                         for name, item in self._lines.items()}
        if "Display List" in self._blobs:
            data = self._named_blob("Display List")
            if data[0x1C:0x20] != _BF_BODY_MAGIC:
                raise GdbFormatError("Unknown Display List preamble magic")
            body = self._require_single_bf(data, 0x28, "Display List")
            if len(body) < 20 or body[4:8] != b"VV  ":
                raise GdbFormatError("Unknown Display List VV magic or truncated header")
            elem, count = unpack_from("<iI", body, 12)
            if elem >= 0:
                raise UnsupportedGdbFeatureError(f"Display List element type {elem}")
            stride = -elem
            if 20 + count * stride != len(body):
                raise GdbFormatError("Display List entries disagree with declared extent")
            for start in range(20, len(body), stride):
                name, separator, remainder = body[start:start + stride].partition(b"\0")
                if not separator:
                    raise GdbFormatError("Missing Display List name terminator")
                symbol = _ascii(remainder, "Display List symbol")
                if not symbol.isdecimal():
                    raise GdbFormatError(f"Invalid Display List symbol {symbol!r}")
                display.append({"name": _ascii(name, "Display List name", require_nul=False),
                                "symbol": int(symbol)})
        if "Database Extension Objects" in self._blobs:
            body = self._require_single_bf(self._named_blob("Database Extension Objects"),
                                           0x1C, "Database Extension Objects")
            if len(body) < 16 or body[4:8] != b"LMSL":
                raise GdbFormatError("Unknown extension LMSL magic or truncated header")
            extensions = {"count": _u32(body, 12)}
        if "OE.DB_ACTIVITY_LOG" in self._blobs:
            activity = _ascii(self.read_blob("OE.DB_ACTIVITY_LOG"), "activity log", require_nul=False)
        extra = {}
        for name, size in _ASCII_BLOBS.items():
            if name in self._blobs:
                payload = self.read_blob(name)
                if len(payload) != size:
                    raise GdbFormatError(f"Invalid ASCII blob size in {name}")
                extra[name] = _ascii(payload, name)
        return {"creation_date": self._creation_date, "activity_log": activity,
                "display_list": display, "line_selection": selection, "extensions": extensions,
                "embedded_geometries": None, **extra}

    def _read_channel_headers(self):
        h = self.header
        lines = {s["symbol"] - h["line_sym_base"]: s for s in self._lines.values()}
        channels = {s["symbol"] - h["chan_sym_base"]: s for s in self._channels.values()}
        result = defaultdict(dict)
        for oid, block in self._objects.items():
            if oid >= h["blob_obj_base"]:
                continue
            li, ci = divmod(oid, h["max_chans"])
            if li not in lines or ci not in channels:
                raise GdbFormatError(f"Object {oid} has no active line/channel pair")
            line, channel = lines[li]["name"], channels[ci]["name"]
            label = f"Line {line}, channel {channel}, object {oid}"
            if block.kind == 200:
                start, inc, count, dtype = _RAW_CHANNEL.unpack_from(self._data, block.offset + 0x18)
                size = stored = count * _element_size(dtype)
                logical_size = 0x30 + size
                page_size = h["page_size"]
                if (logical_size + page_size - 1) // page_size * page_size != block.used_bytes:
                    raise GdbFormatError(f"{label}: raw size disagrees with used pages")
                offset = block.offset + 0x30
            else:
                size, stored, start, inc, count, dtype = _CHANNEL.unpack_from(
                    self._data, block.offset + 0x18
                )
                if not 16 <= stored <= block.used_bytes - 0x38:
                    raise GdbFormatError(f"{label}: invalid compressed byte count {stored}")
                offset = block.offset + 0x38
                try:
                    validate_stream_header(self._data[offset:offset + 16])
                except (GdbFormatError, UnsupportedGdbFeatureError) as exc:
                    raise type(exc)(f"{label}: {exc}") from exc
            if size != count * _element_size(dtype) or dtype != channels[ci]["dtype"]:
                raise GdbFormatError(f"{label}: incompatible dtype, count, or uncompressed size")
            rows, remainder = divmod(count, channels[ci]["array"])
            if remainder:
                raise GdbFormatError(f"{label}: count is not divisible by channel array width")
            if not all(map(isfinite, (start, inc, start + inc * max(0, rows - 1)))):
                raise GdbFormatError(f"{label}: non-finite fiducial grid")
            result[line][channel] = _ChannelData(offset, stored, size, block.kind, dtype,
                                                 (start, inc, rows))
        return dict(result)

    def list_lines(self) -> list[LineInfo]:
        """Return line dictionaries ordered by number and name."""
        self._require_open()
        return [dict(item, reg=dict(self._symbol_register(item)))
                for item in sorted(self._lines.values(), key=lambda item: (item["number"], item["name"]))]

    def _symbol_register(self, symbol):
        return self._registers.get(f"__{symbol['symbol']}", {})

    def list_channels(self) -> list[ChannelInfo]:
        """Return channel dictionaries ordered by name, with REG units when present."""
        self._require_open()
        channels = []
        for name, item in sorted(self._channels.items()):
            reg = self._symbol_register(item)
            channels.append(dict(item, unit=reg.get("UNITS"), label=reg.get("LABEL") or name,
                                 class_name=reg.get("CLASS"), formula=reg.get("FORMULA"),
                                 reg=dict(reg)))
        return channels

    def _crs_catalog(self):
        db_reg = self._registers.get("__dbreg", {})
        primary = tuple(db_reg.get(f"DB_CHAN_{axis}") or None for axis in ("X", "Y"))
        pairs = {}
        for channel, item in self._channels.items():
            reg = {key: value for key, value in self._symbol_register(item).items()
                   if key.startswith("_PJ_")}
            pair = (reg.get("_PJ_X"), reg.get("_PJ_Y"))
            if (channel not in pair or not all(axis in self._channels for axis in pair)
                    or reg.get("_PJ_NAME") == "*unknown" or "Temp99" in pair):
                continue
            combined = pairs.setdefault(pair, {})
            if any(key in combined and combined[key] != value for key, value in reg.items()):
                raise GdbFormatError(f"Coordinate channels disagree on REG for {pair}")
            combined.update(reg)
        for reference in self._projections:
            pair = tuple(reference[4:].split(":"))
            if len(pair) != 2:
                raise GdbFormatError(f"Invalid IPJ coordinate pair {reference!r}")
            pairs.setdefault(pair, {})
        if any(primary):
            if any(axis is not None and axis not in self._channels for axis in primary):
                raise GdbFormatError(f"Primary coordinate channel is not active in {primary}")
            pairs.setdefault(primary, {})
        elif len(pairs) == 1:
            primary = next(iter(pairs))

        results = {}
        for (x, y), reg in pairs.items():
            named_reference = f"IPJ_{x}:{y}"
            reference = named_reference if named_reference in self._projections else reg.get("_PJ_IPJ")
            projection = self._projections.get(reference)
            result = dict(projection) if projection is not None else _crs_from_reg(reg)
            result.update(x_channel=x, y_channel=y, ipj=reference, reg=dict(reg), dbreg=dict(db_reg))
            if result.get("authority") == "EPSG" and result.get("epsg"):
                result["identifier"] = f"EPSG:{result['epsg']}"
            results[x, y] = CrsInfo(result)
        return results.get(primary), list(results.values())

    def get_crs(self) -> CrsInfo | None:
        """Return the primary declared CRS, or None if there is no identifiable primary."""
        self._require_open()
        return self._crs_catalog()[0]

    def get_crs_pairs(self) -> list[CrsInfo]:
        """Return every IPJ and channel-register coordinate pair."""
        self._require_open()
        return self._crs_catalog()[1]

    def get_metadata(self):
        """Return copies of the parsed catalogs, REG values and IPJ records."""
        self._require_open()
        crs, pairs = self._crs_catalog()
        return {
            "header": dict(self.header), "lines": self.list_lines(),
            "channels": self.list_channels(), "crs": crs, "crs_pairs": pairs,
            "db_reg": dict(self._registers.get("__dbreg", {})),
            "registers": deepcopy(self._registers), "projections": deepcopy(self._projections),
            "blobs": deepcopy(self._blobs), **deepcopy(self._metadata),
        }

    def read_channel(self, line, channel, convert_dummies=True):
        """Return a NumPy array of samples, or None for an unallocated pair."""
        self._require_open()
        if line not in self._lines:
            raise KeyError(f"Unknown line {line!r}")
        if channel not in self._channels:
            raise KeyError(f"Unknown channel {channel!r}")
        data = self._channel_data.get(line, {}).get(channel)
        if data is None:
            return None
        try:
            out = self._data[data.offset:data.offset + data.stored_bytes]
            if data.kind == 202:
                out = decode_stream(out, data.raw_bytes)
            if data.dtype < 0:
                width = -data.dtype
                values = np.array(
                    [_ascii(out[pos : pos + width], f"line {line}, channel {channel}, "
                            f"sample {pos // width}")
                     for pos in range(0, len(out), width)], dtype=object
                )
            else:
                values = np.frombuffer(out, dtype=_NUMERIC[data.dtype]).copy()
                if convert_dummies:
                    mask = values.view(f"<u{values.itemsize}") == _DUMMY_BITS[data.dtype]
                    if data.dtype in (2, 3):
                        values = values.astype(np.float64)
                    values[mask] = np.nan
        except (GdbFormatError, UnsupportedGdbFeatureError) as exc:
            raise type(exc)(f"Line {line}, channel {channel}: {exc}") from exc

        width = self._channels[channel]["array"]
        if width > 1:
            return values.reshape(data.grid[2], width)
        return values

    def _selection(self, channels, *, allow_frame_names=False):
        if channels is None:
            selection = sorted(self._channels)
        else:
            selection = [channels] if isinstance(channels, str) else list(channels)
        for name in selection:
            if name not in self._channels:
                raise KeyError(f"Unknown channel {name!r}")
            if not allow_frame_names and name in _FRAME_COLUMNS:
                raise UnsupportedGdbFeatureError(f"Channel {name!r} collides with a frame column")
        if len(set(selection)) != len(selection):
            raise ValueError("Channel selection contains duplicate names")
        return selection

    def _output_columns(self, selection, expand_arrays, *, disambiguate=False):
        columns = {}
        for name in selection:
            width = self._channels[name]["array"]
            columns[name] = ([f"{name}[{i}]" for i in range(width)]
                             if expand_arrays and width > 1 else [name])
        names = [*_FRAME_COLUMNS, *(name for group in columns.values() for name in group)]
        if disambiguate:
            taken = {name.casefold() for name in names}
            used = {name.casefold() for name in _FRAME_COLUMNS}
            for group in columns.values():
                for index, name in enumerate(group):
                    if name.casefold() in used:
                        name = "_" + name
                        while name.casefold() in taken:
                            name = "_" + name
                    group[index] = name
                    used.add(name.casefold())
                    taken.add(name.casefold())
            return columns
        if len(names) != len(set(names)):
            raise UnsupportedGdbFeatureError("Expanded array names collide with frame columns")
        return columns

    def _read_line(self, line, columns, convert_dummies, *, xy_grid=None):
        if line not in self._lines:
            raise KeyError(f"Unknown line {line!r}")
        blocks = self._channel_data.get(line, {})
        shifts = {}
        incompatible = f"Line {line} has incompatible channel fiducial grids"
        if xy_grid is None:
            grids = (data.grid for data in blocks.values())
            reference = next(grids, (0.0, 1.0, 0))
            if any(grid[2] != reference[2] or _grid_shift(reference, grid) != 0 for grid in grids):
                raise UnsupportedGdbFeatureError(incompatible)
        else:
            reference = xy_grid
            for name in columns.keys() & blocks.keys():
                if not blocks[name].grid[2]:
                    continue
                shift = _grid_shift(reference, blocks[name].grid)
                if shift is None:
                    raise UnsupportedGdbFeatureError(incompatible)
                shifts[name] = shift
        start, inc, count = reference
        result = {
            "SOURCE_FORMAT": np.full(count, _SOURCE_FORMAT, dtype=object),
            "LINE": np.full(count, line, dtype=object),
            "FIDUCIAL": start + inc * np.arange(count, dtype=np.float64),
        }
        for name, output in columns.items():
            values = self.read_channel(line, name, convert_dummies)
            shift = shifts.get(name, 0)
            if values is None or shift or len(values) < count:
                dtype = self._channels[name]["dtype"]
                missing = None if dtype < 0 else np.nan
                column_type = object if dtype < 0 else ("<f4" if dtype == 4 else "<f8")
                width = self._channels[name]["array"]
                shape = count if width == 1 else (count, width)
                padded = np.full(shape, missing, dtype=column_type)
                if values is not None:
                    begin, end = max(0, shift), min(count, shift + len(values))
                    if begin < end:
                        padded[begin:end] = values[begin - shift:end - shift]
                values = padded
            values = values[:count]
            if values.ndim == 1:
                result[output[0]] = values
            elif len(output) > 1:
                result.update({column: values[:, index] for index, column in enumerate(output)})
            else:
                cells = np.empty(count, dtype=object)
                cells[:] = list(values)
                result[output[0]] = cells
        return pd.DataFrame(result)

    def _sample_grids(self, line):
        """Yield contiguous ranges of allocated samples on a common line grid."""
        self._require_open()
        grids = [block.grid for block in self._channel_data.get(line, {}).values() if block.grid[2]]
        if not grids:
            return
        reference = grids[0]
        start, inc, _ = reference
        spans = []
        for grid in grids:
            offset = _grid_shift(reference, grid)
            if offset is None:
                raise UnsupportedGdbFeatureError(f"Line {line} has incompatible channel fiducial grids")
            spans.append((offset, offset + grid[2]))
        spans.sort()
        begin, end = spans[0]
        for other_begin, other_end in spans[1:]:
            if other_begin > end:
                yield start + inc * begin, inc, end - begin
                begin, end = other_begin, other_end
            else:
                end = max(end, other_end)
        yield start + inc * begin, inc, end - begin

    def read_line(self, line, channels=None, convert_dummies=True, expand_arrays=False):
        """Return the common fiducial grid and requested channels.

        Missing numeric cells are NaN and missing string cells are None.
        Array channels use vector cells by default or indexed columns if requested.
        A line with no allocated channels has zero rows.
        """
        self._require_open()
        columns = self._output_columns(self._selection(channels), expand_arrays)
        return self._read_line(line, columns, convert_dummies)

    def read_all(self, channels=None, convert_dummies=True, expand_arrays=False):
        """Concatenate lines in number/name order using one fiducial grid per line."""
        self._require_open()
        columns = self._output_columns(self._selection(channels), expand_arrays)
        frames = [self._read_line(line["name"], columns, convert_dummies)
                  for line in self.list_lines()]
        if not frames:
            return pd.DataFrame(columns=[*_FRAME_COLUMNS, *[col for group in columns.values() for col in group]])
        return pd.concat(frames, ignore_index=True)


def open_gdb(path):
    """Open a GDB file read-only and return a GdbDatabase context manager."""
    return GdbDatabase(path)

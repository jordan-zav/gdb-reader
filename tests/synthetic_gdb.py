"""Build independent, deterministic fixtures from the documented byte layout."""

from math import ceil
from struct import pack, pack_into

BF = b"\xff\x00\xf0\x0f"
SECTION = b"\xff\x00\xe1\x1e"
BODY = b"\x00\x1a\xcc\xff"
PAGE = 1024
CHANNELS = {
    "X": (5, 1), "Y": (5, 1), "LONG": (5, 1), "LAT": (5, 1), "Z": (4, 1),
    "I16": (2, 1), "I32": (3, 1), "VECTOR": (4, 4), "LABEL": (-12, 1),
    "REPEAT": (2, 1), "SPARSE": (3, 1),
}


def _ascii(value, width):
    encoded = value.encode("ascii")
    assert len(encoded) < width
    return encoded.ljust(width, b"\0")


def _bf(tag, body, magic=BF):
    assert len(tag) == 16
    return pack("<4sIII16s", magic, len(body), 0x51400E72, 1, tag) + body


def _section(index, body):
    return _bf(bytes([index]) * 16, body, SECTION)


def _reg(values):
    slots = b"".join(_ascii(key + "\0" + value, 256) for key, value in values.items())
    body = BODY + b"REG " + bytes(12) + b"VV  " + bytes(4)
    return _bf(b"REG\0".ljust(16, b"\0"),
               _section(0, body + pack("<iI", -256, len(values)) + slots + bytes(4)))


def ipj(*, geographic=False, epsg=None, helmert=None):
    """Construct one independently framed four- or five-section IPJ payload."""
    method = 1 if geographic else 11
    name = "NAD27" if geographic else "WGS 84 / UTM zone 10N"
    datum = "NAD27" if geographic else "WGS 84"
    a, e = ((6378206.4, 0.08227185422) if geographic else (6378137.0, 0.08181919084))
    first = bytearray(560)
    first[:12] = BODY + b" JPI" + pack("<I", 1)
    for offset, value in [(12, name), (88, datum), (152, "Clarke 1866" if geographic else datum),
                          (240, datum), (360, "dega" if geographic else "m"),
                          (432, "" if geographic else "UTM zone 10N")]:
        first[offset:offset + 64] = _ascii(value, 64)
    pack_into("<I", first, 76, method)
    pack_into("<3d", first, 216, a, e, 0)
    pack_into("<7d", first, 304, *(helmert or (0, 0, 0, 0, 0, 0, 1)))
    pack_into("<d", first, 424, 1)
    params = [-1e32] * 8 if geographic else [0, -123, -1e32, -1e32, 0.9996, 500000, 0, -1e32]
    pack_into("<8d", first, 496, *params)
    bodies = [first, bytes(92), bytes(64), bytes(64)]
    if epsg is not None:
        bodies.append(_ascii("EPSG", 64) + pack("<II", epsg, method))
    payload = b"".join(_section(index, body) for index, body in enumerate(bodies))
    return _bf(b"IPJ\0".ljust(16, b"\0"), payload)


def _sample_bytes(line, channel, *, historical=False):
    short = line == "L30"
    x = pack("<dQdd", 500000, 0xC693B8B5B5056E17, 500020, 500030)
    if short:
        x = pack("<d3Q", 500100, *([0xC693B8B5B5056E17] * 3))
    elif line == "T20":
        x = pack("<4d", 500100, 500110, 500120, 500130)
    if historical:
        x = pack("<4d", 10, 20, 30, 40)
    return {
        "X": x,
        "Y": pack("<3dQ", 5500000, 5500010, 5500020, 0x7FF8000000000000),
        "LONG": pack("<4d", -123, -122.99, -122.98, -122.97),
        "LAT": pack("<4d", 50, 50.01, 50.02, 50.03),
        "Z": pack("<4f", 200, 201, 202, 203),
        "I16": pack("<4h", 22, 23, -32767, 25),
        "I32": pack("<4i", 100000, 0, -2147483647, -100000),
        "VECTOR": pack("<fI14f", 1, 0xF49DC5AE, *range(3, 17)),
        "LABEL": b"".join(_ascii(s, 12) for s in ("alpha", "", "omega", "last")),
        "REPEAT": bytes(8),
        "SPARSE": pack("<4i", 1, 2, 3, 4),
        "LINE": pack("<4i", 1010, 1010, 1010, 1010),
        "fiducial": pack("<4i", 1000, 1100, 1200, 1300),
    }[channel]


def _chunk(raw_size, signature, payload):
    return pack("<II4s", raw_size, 12 + len(payload), signature) + payload


def _channel_block(channel, raw, compressed, channels=CHANNELS, start=100.0):
    dtype, _ = channels[channel]
    size = {2: 2, 3: 4, 4: 4, 5: 8, -12: 12}[dtype]
    count = len(raw) // size
    if not compressed:
        return 200, pack("<ddIi", start, 0.25, count, dtype) + raw
    raw_tag = b"\xc3\xd2\xe1\xf0"
    if channel == "REPEAT":
        # One literal zero plus a length-5 distance-1 copy, followed by a RAW chunk.
        chunks = _chunk(6, b"\xc7\xd6\xe5\xf4", b"\x02\x00\x00\x04\x01")
        chunks += _chunk(2, raw_tag, raw[6:])
    else:
        chunks = _chunk(len(raw), raw_tag, raw)
    stream = bytes.fromhex("0f 0e ff fe 12 34 56 78") + pack("<II", 1, 0) + chunks
    return 202, pack("<IIddIi", len(raw), len(stream), start, 0.25, count, dtype) + stream


def _symbol(name, category=0):
    record = bytearray(128)
    record[:64] = _ascii(name, 64)
    pack_into("<hH", record, 0x4C, category, 0)
    return record


def build_gdb(path, *, compression=1, primary_epsg=32610, geo_epsg=None, reg_only=False,
              primary_ipj=None, with_crs=True, mixed_counts=False, collision=False, shifted=False,
              all_dummy=False, invalid_text=None):
    """Write a GDB fixture and return its path, with three lines and sparse samples."""
    lines = {"L10": (10, 0), "T20": (20, 2), "L30": (30, 0)}
    channels = dict(CHANNELS, LINE=(3, 1), fiducial=(3, 1)) if collision else CHANNELS
    blobs = {
        "ATLAS.GDB.LASTACCESSED": _ascii("2026/11/12  10:11:12", 128),
        "GRIDGEN_BLOB_X": _ascii("X", 64),
        "GRIDGEN_BLOB_Y": _ascii("Y", 64),
        "Future metadata": BF + b"\x01",
        "Line Selection": b"\x01\x00\x01" + bytes(5),
        "OE.DB_ACTIVITY_LOG": b"synthetic entry\r\n0\r\n",
        "Display List": b"",
    }
    if with_crs:
        blobs["__dbreg"] = _reg({"DB_CHAN_X": "X", "DB_CHAN_Y": "Y"})
        if reg_only:
            blob_count = len(blobs) + 1
            symbol = blob_count + len(lines)
            blobs[f"__{symbol}"] = _reg({
                "_PJ_X": "X", "_PJ_Y": "Y", "_PJ_NAME": "WGS 84 / UTM zone 10N",
                "_PJ_DATUM_TRANSFORM": "WGS 84,0,0,0,0,0,0,0",
                "_PJ_ELLIPSOID": "WGS 84,6378137,0.08181919084,0",
                "_PJ_PROJECTION": "Transverse Mercator,0,-123,0.9996,500000,0",
                "_PJ_UNITS": "m,1",
            })
        else:
            blobs["?|IPJ_X:Y"] = ipj(epsg=primary_epsg) if primary_ipj is None else primary_ipj
            blobs["?|IPJ_LONG:LAT"] = ipj(geographic=True, epsg=geo_epsg)
    if invalid_text == "blob":
        blobs["OE.DB_ACTIVITY_LOG"] = b"invalid\xff"
    display_symbol = len(blobs) + len(lines)
    display_body = BODY + b"VV  " + bytes(4) + pack("<iI", -32, 1)
    display_body += _ascii(f"X\0{display_symbol}", 32)
    blobs["Display List"] = BODY + bytes(8) + _bf(bytes(16), _section(0, display_body))

    symbols = []
    for name, payload in blobs.items():
        record = _symbol(name)
        pack_into("<I", record, 0x54, len(payload))
        symbols.append(record)
    for name, (number, kind) in lines.items():
        record = _symbol(name, 100)
        pack_into("<HHdiii", record, 0x50, 0, 0, 45000.5, number, kind, 6)
        symbols.append(record)
    for name, (dtype, width) in channels.items():
        record = _symbol(name, dtype)
        pack_into("<3H", record, 0x56, 12, 3, 0)
        pack_into("<dHH", record, 0x64, 0.25, 0, width)
        symbols.append(record)
    super_record = _symbol("SUPER")
    pack_into("<d", super_record, 0x40, 45001.5)
    symbols.append(super_record)

    nc, nl, nb, nu = len(channels), len(lines), len(blobs), 1
    blob_base, user_base = nl * nc, nl * nc + nb
    undo_base = user_base + nu
    object_count = undo_base + 2
    symbol_end = 280 + object_count * 6 + len(symbols) * 128
    first_page = ceil(symbol_end / PAGE)
    entries = bytearray(object_count * 6)
    data = bytearray()

    def add(oid, owner, kind, payload, top=2):
        pages = ceil((24 + len(payload)) / PAGE)
        pack_into("<IH", entries, oid * 6, (top << 30) | (len(data) // PAGE), pages)
        block = pack("<4sIIIII", b"\xcc\xcc\x00\xff", pages, pages, owner, 0x80000000, kind)
        data.extend((block + payload).ljust(pages * PAGE, b"\0"))

    for li, line in enumerate(lines):
        for ci, channel in enumerate(channels):
            if channel == "SPARSE" and line != "T20":
                continue
            oid = li * nc + ci
            compressed = compression == 1 and channel in ("X", "VECTOR", "REPEAT")
            raw = _sample_bytes(line, channel)
            if all_dummy and line == "L30" and channel == "X":
                raw = pack("<4Q", *([0xC693B8B5B5056E17] * 4))
            if invalid_text == "channel" and line == "T20" and channel == "LABEL":
                raw = b"\xff" + raw[1:]
            if mixed_counts and line == "L10":
                if channel == "LABEL":
                    raw = raw[:12]
                elif channel == "I32":
                    raw += pack("<i", 8)
            shift = {"LABEL": 0.5, "I32": -0.25}.get(channel, 0) if shifted and line == "L10" else 0
            kind, payload = _channel_block(channel, raw, compressed, channels, start=100 + shift)
            add(oid, oid, kind, payload, top=3 if oid == 0 else 2)
    for i, payload in enumerate(blobs.values(), blob_base):
        add(i, i, 100, pack("<I", len(payload)) + payload)
    kind, payload = _channel_block("X", _sample_bytes("L10", "X", historical=True), False)
    add(undo_base, 0, kind, payload)
    add(undo_base + 1, 0, kind, payload, top=3)

    header = bytearray(280)
    header[:4] = b"!CBD"
    pack_into("<II", header, 0x08, 0x10020000, 264)
    pack_into("<19I", header, 0x18, nc, nb, 2, nl, nu, object_count, blob_base, user_base,
              undo_base, undo_base, len(symbols), 0, nb, nb + nl, nb + nl + nc,
              nb, nl, nc, nu)
    pack_into("<6I", header, 0x64, PAGE, symbol_end, first_page, len(data) // PAGE, 0, compression)
    path.write_bytes((header + entries + b"".join(symbols)).ljust(first_page * PAGE, b"\0") + data)
    return path


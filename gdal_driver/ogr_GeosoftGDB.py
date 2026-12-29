# gdal: DRIVER_NAME = "GeosoftGDB"
# gdal: DRIVER_SUPPORTED_API_VERSION = [1]
# gdal: DRIVER_DCAP_VECTOR = "YES"
# gdal: DRIVER_DMD_LONGNAME = "Geosoft Binary Database (!CBD)"
# gdal: DRIVER_DMD_EXTENSIONS = "gdb"
# gdal: DRIVER_DMD_OPENOPTIONLIST = "<OpenOptionList><Option name='X_CHANNEL' type='string' description='Override X coordinate channel name'/><Option name='Y_CHANNEL' type='string' description='Override Y coordinate channel name'/><Option name='Z_CHANNEL' type='string' description='Optional Z coordinate channel name'/><Option name='EXPAND_ARRAYS' type='boolean' default='NO' description='Expand multi-column array channels into separate fields'/></OpenOptionList>"

"""GDAL/OGR RFC 76 read-only Python driver for Geosoft !CBD (.gdb) databases."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from gdal_python_driver import BaseDataset, BaseDriver, BaseLayer

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from gdb_reader import iter_line_features, iter_point_features, open_gdb
from gdb_reader.geo import (
    _check_axis,
    _CoordinatePairError,
    _json_value,
    _unique_name,
    _value,
    resolve_xy_channels,
)

_OF_UPDATE = 0x01


def _parse_bool_option(value: str | bool | None, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    value = str(value).strip().upper()
    if value in {"1", "YES", "TRUE", "ON"}:
        return True
    if value in {"0", "NO", "FALSE", "OFF"}:
        return False
    raise ValueError("EXPAND_ARRAYS requires a boolean value")


def _ogr_field_type(dtype: int) -> str:
    if dtype in (2, 3):
        return "Integer"
    if dtype in (4, 5):
        return "Real"
    return "String"


def _coords_to_wkt_point(coords: tuple[float, ...]) -> str:
    if len(coords) >= 3:
        return f"POINT Z ({coords[0]} {coords[1]} {coords[2]})"
    return f"POINT ({coords[0]} {coords[1]})"


def _coords_to_wkt_linestring(coords: list[tuple[float, ...]]) -> str:
    is_3d = any(len(pt) >= 3 for pt in coords)
    parts = [
        f"{pt[0]} {pt[1]} {pt[2]}" if is_3d else f"{pt[0]} {pt[1]}"
        for pt in coords
    ]
    prefix = "LINESTRING Z" if is_3d else "LINESTRING"
    return f"{prefix} ({', '.join(parts)})"


class LinesLayer(BaseLayer):
    """OGR layer exposing one LineString/LineStringZ feature per survey line."""

    def __init__(self, db, x_channel: str, y_channel: str, z_channel: str | None, srs: str | None):
        super().__init__()
        self._db = db
        self._x_channel = x_channel
        self._y_channel = y_channel
        self._z_channel = z_channel
        self.name = "lines"
        self.fid_name = "FID"
        self.fields = [
            {"name": "line", "type": "String"},
            {"name": "symbol", "type": "Integer"},
            {"name": "number", "type": "Integer"},
            {"name": "line_type", "type": "Integer"},
            {"name": "kind", "type": "String"},
            {"name": "flight", "type": "Integer"},
            {"name": "date", "type": "Real"},
            {"name": "sample_count", "type": "Integer"},
            {"name": "valid_points", "type": "Integer"},
            {"name": "fid_start", "type": "Real"},
            {"name": "fid_inc", "type": "Real"},
        ]
        geom_type = "LineStringZ" if z_channel else "LineString"
        geom_def = {"name": "geom", "type": geom_type}
        if srs:
            geom_def["srs"] = srs
        self.geometry_fields = [geom_def]

    def __iter__(self):
        for fid, feat in enumerate(
            iter_line_features(
                self._db,
                x_channel=self._x_channel,
                y_channel=self._y_channel,
                z_channel=self._z_channel,
            ),
            start=1,
        ):
            coords = feat["geometry"]["coordinates"]
            yield {
                "type": "OGRFeature",
                "id": fid,
                "fields": feat["properties"],
                "geometry_fields": {"geom": _coords_to_wkt_linestring(coords)},
            }


class PointsLayer(BaseLayer):
    """OGR layer exposing one Point/PointZ feature per valid survey sample (or non-spatial table)."""

    def __init__(
        self,
        db,
        x_channel: str | None,
        y_channel: str | None,
        z_channel: str | None,
        srs: str | None,
        expand_arrays: bool,
    ):
        super().__init__()
        self._db = db
        self._x_channel = x_channel
        self._y_channel = y_channel
        self._z_channel = z_channel
        self._expand_arrays = expand_arrays
        self.name = "points"
        catalog = {ch["name"]: ch for ch in db.list_channels()}
        selected = list(catalog.keys())
        columns = db._output_columns(selected, expand_arrays, disambiguate=True)

        fields = [
            {"name": "LINE", "type": "String"},
            {"name": "FIDUCIAL", "type": "Real"},
        ]
        for cname in selected:
            ch = catalog[cname]
            out_cols = columns[cname]
            arr = int(ch.get("array", 1))
            if arr > 1 and not expand_arrays:
                fields.append({"name": out_cols[0], "type": "String"})
            else:
                ftype = _ogr_field_type(int(ch["dtype"]))
                for col_name in out_cols:
                    fields.append({"name": col_name, "type": ftype})
        self.fields = fields
        self._columns = columns
        used = {field["name"].casefold() for field in fields}
        self.fid_name = _unique_name("FID", used)
        self._geom_name = _unique_name("geom", used)

        if x_channel is not None and y_channel is not None:
            geom_type = "PointZ" if z_channel else "Point"
            geom_def = {"name": self._geom_name, "type": geom_type}
            if srs:
                geom_def["srs"] = srs
            self.geometry_fields = [geom_def]
        else:
            self.geometry_fields = []

    def __iter__(self):
        if self._x_channel is not None and self._y_channel is not None:
            for fid, feat in enumerate(
                iter_point_features(
                    self._db,
                    x_channel=self._x_channel,
                    y_channel=self._y_channel,
                    z_channel=self._z_channel,
                    expand_arrays=self._expand_arrays,
                ),
                start=1,
            ):
                yield {
                    "type": "OGRFeature",
                    "id": fid,
                    "fields": {key: _value(value) for key, value in feat["properties"].items()},
                    "geometry_fields": {
                        self._geom_name: _coords_to_wkt_point(feat["geometry"]["coordinates"])
                    },
                }
            return

        # Non-spatial fallback when database has no declared coordinate pair.
        fid = 0
        cols = [field["name"] for field in self.fields]
        integers = {field["name"] for field in self.fields if field["type"] == "Integer"}
        for line in self._db.list_lines():
            name = line["name"]
            for grid in self._db._sample_grids(name):
                frame = self._db._read_line(name, self._columns, True, xy_grid=grid)
                for row in frame[cols].itertuples(index=False, name=None):
                    fid += 1
                    props = {col: _json_value(value) for col, value in zip(cols, row)}
                    yield {
                        "type": "OGRFeature",
                        "id": fid,
                        "fields": {
                            col: int(value) if col in integers and value is not None else _value(value)
                            for col, value in props.items()
                        },
                        "geometry_fields": {},
                    }


class Dataset(BaseDataset):
    """GDAL Dataset wrapping a read-only GdbDatabase instance."""

    def __init__(self, filename: str, open_options: dict | None = None):
        super().__init__()
        opts = {key.upper(): value for key, value in (open_options or {}).items()}
        self._db = open_gdb(filename)
        try:
            self.layers = self._open_layers(opts)
        except BaseException:
            self.close()
            raise

    def _open_layers(self, opts):
        x_opt = opts.get("X_CHANNEL") or None
        y_opt = opts.get("Y_CHANNEL") or None
        z_opt = opts.get("Z_CHANNEL") or None
        expand_arrays = _parse_bool_option(opts.get("EXPAND_ARRAYS"), default=False)

        try:
            x_ch, y_ch, crs = resolve_xy_channels(self._db, x_channel=x_opt, y_channel=y_opt)
        except _CoordinatePairError:
            if any(axis is not None for axis in (x_opt, y_opt, z_opt)):
                raise
            return [PointsLayer(self._db, None, None, None, None, expand_arrays)]

        if z_opt is not None:
            _check_axis({channel["name"]: channel for channel in self._db.list_channels()}, z_opt)
        srs = crs.to_wkt1() if crs is not None else None
        return [
            LinesLayer(self._db, x_ch, y_ch, z_opt, srs),
            PointsLayer(self._db, x_ch, y_ch, z_opt, srs, expand_arrays),
        ]

    def close(self):
        if self._db is not None:
            self._db.close()
            self._db = None


class Driver(BaseDriver):
    """GDAL RFC 76 driver registering !CBD binary .gdb databases."""

    def identify(
        self, filename: str, first_bytes: bytes, open_flags: int, open_options: dict | None = None,
    ) -> bool:
        if len(first_bytes) >= 4:
            return first_bytes[:4] == b"!CBD"
        if not filename or not os.path.isfile(filename):
            return False
        try:
            with open(filename, "rb") as handle:
                return handle.read(4) == b"!CBD"
        except OSError:
            return False

    def open(
        self,
        filename: str,
        first_bytes: bytes = b"",
        open_flags: int = 0,
        open_options: dict | None = None,
    ):
        if not self.identify(filename, first_bytes, open_flags, open_options or {}):
            return None
        if open_flags & _OF_UPDATE:
            return None
        return Dataset(filename, open_options)

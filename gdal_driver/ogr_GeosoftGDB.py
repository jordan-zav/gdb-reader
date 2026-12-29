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

from gdb_reader import (  # noqa: E402
    iter_line_features,
    iter_point_features,
    open_gdb,
)
from gdb_reader.geo import resolve_xy_channels  # noqa: E402


def _parse_bool_option(value: str | bool | None, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().upper() in {"1", "YES", "TRUE", "ON"}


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

    def __init__(self, db, x_channel: str, y_channel: str, z_channel: str | None, wkt1: str | None):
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
        if wkt1:
            geom_def["srs"] = wkt1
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
            if len(coords) < 2:
                continue
            yield {
                "type": "OGRFeature",
                "id": fid,
                "fields": feat["properties"],
                "geometry_fields": {"geom": _coords_to_wkt_linestring(coords)},
            }


class PointsLayer(BaseLayer):
    """OGR layer exposing one Point/PointZ feature per valid survey sample."""

    def __init__(
        self,
        db,
        x_channel: str,
        y_channel: str,
        z_channel: str | None,
        wkt1: str | None,
        expand_arrays: bool,
    ):
        super().__init__()
        self._db = db
        self._x_channel = x_channel
        self._y_channel = y_channel
        self._z_channel = z_channel
        self._expand_arrays = expand_arrays
        self.name = "points"
        self.fid_name = "FID"

        fields = [
            {"name": "LINE", "type": "String"},
            {"name": "FIDUCIAL", "type": "Real"},
        ]
        for ch in db.list_channels():
            cname = ch["name"]
            if cname in ("LINE", "FIDUCIAL"):
                cname = f"_{cname}"
            arr = int(ch.get("array", 1))
            ftype = _ogr_field_type(int(ch["dtype"]))
            if arr > 1 and expand_arrays:
                for idx in range(arr):
                    fields.append({"name": f"{cname}_{idx}", "type": ftype})
            elif arr > 1:
                fields.append({"name": cname, "type": "String"})
            else:
                fields.append({"name": cname, "type": ftype})
        self.fields = fields

        geom_type = "PointZ" if z_channel else "Point"
        geom_def = {"name": "geom", "type": geom_type}
        if wkt1:
            geom_def["srs"] = wkt1
        self.geometry_fields = [geom_def]

    def __iter__(self):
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
            props = {}
            for k, v in feat["properties"].items():
                if isinstance(v, list):
                    props[k] = ",".join("" if item is None else str(item) for item in v)
                else:
                    props[k] = v
            yield {
                "type": "OGRFeature",
                "id": fid,
                "fields": props,
                "geometry_fields": {
                    "geom": _coords_to_wkt_point(feat["geometry"]["coordinates"])
                },
            }


class Dataset(BaseDataset):
    """GDAL Dataset wrapping a read-only GdbDatabase instance."""

    def __init__(self, filename: str, open_options: dict | None = None):
        super().__init__()
        opts = open_options or {}
        self._db = open_gdb(filename)
        x_opt = opts.get("X_CHANNEL") or None
        y_opt = opts.get("Y_CHANNEL") or None
        z_opt = opts.get("Z_CHANNEL") or None
        expand_arrays = _parse_bool_option(opts.get("EXPAND_ARRAYS"), default=False)

        x_ch, y_ch, crs = resolve_xy_channels(self._db, x_channel=x_opt, y_channel=y_opt)
        wkt1 = crs.to_wkt1() if crs is not None else None
        self.layers = [
            LinesLayer(self._db, x_ch, y_ch, z_opt, wkt1),
            PointsLayer(self._db, x_ch, y_ch, z_opt, wkt1, expand_arrays),
        ]

    def close(self):
        if self._db is not None:
            self._db.close()
            self._db = None


class Driver(BaseDriver):
    """GDAL RFC 76 driver registering !CBD binary .gdb databases."""

    def identify(self, filename: str, first_bytes: bytes, open_flags: int, open_options: dict = {}) -> bool:
        if first_bytes:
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
        return Dataset(filename, open_options)

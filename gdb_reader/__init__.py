"""Clean-room, read-only access to supported GDB files."""

from .crs import CrsInfo
from .exceptions import GdbError, GdbFormatError, UnsupportedGdbFeatureError
from .geo import (
    iter_line_features,
    iter_point_features,
    resolve_xy_channels,
    to_csv,
    to_gdal_vrt,
    to_geodataframe,
    to_geojson,
    to_gpkg,
)
from .reader import ChannelInfo, GdbDatabase, LineInfo, open_gdb

__all__ = [
    "ChannelInfo",
    "CrsInfo",
    "GdbDatabase",
    "GdbError",
    "GdbFormatError",
    "LineInfo",
    "UnsupportedGdbFeatureError",
    "iter_line_features",
    "iter_point_features",
    "open_gdb",
    "resolve_xy_channels",
    "to_csv",
    "to_gdal_vrt",
    "to_geodataframe",
    "to_geojson",
    "to_gpkg",
]

# Changelog

## 0.1.0 (2026-12-29)

- Initial clean-room, read-only pure-Python reader for binary `!CBD` databases (version `0x10020000`).
- Supports direct (`block_kind=200`) and compressed (`block_kind=202`, RAW + LZRW1) channels, `int16`/`int32`/`float32`/`float64`/fixed-width ASCII with confirmed dummy sentinels, and row-major multi-column array channels.
- Parses 4-section and 5-section binary `IPJ` projections, channel `_PJ_*` registry fallbacks, `Line Selection`, `Display List`, `LMSL`, activity logs, and `SUPER` creation timestamps.
- Adds GIS/GDAL interoperability layer: pure-Python OGC GeoPackage 1.2 (`sqlite3`), OGR VRT + CSV, GeoJSON, `GeoDataFrame`, `to_wkt1()`/`to_proj4()`, and `gdb-reader` CLI.

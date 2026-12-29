# Scope and Limitations

## Verified scope

- **Container**: `!CBD` signature, format version `0x10020000`, `hdr_body_size = 264`, `page_size = 1024`, `compression_level` in `{0, 1}`, and `mmap` read-only access (including databases > 4 GiB).
- **Channel blocks**: uncompressed `block_kind = 200` and compressed `block_kind = 202` (`RAW` `C3 D2 E1 F0` and `LZRW1` `C7 D6 E5 F4`).
- **Data types & dummies**: `int16` (`dtype=2`, dummy `-32767`), `int32` (`dtype=3`, dummy `-2147483647`), `float32` (`dtype=4`, dummy `0xF49DC5AE`), `float64` (`dtype=5`, dummy `0xC693B8B5B5056E17`), fixed-width NUL-terminated ASCII (`dtype < 0`), and row-major array channels (`array >= 1`).
- **CRS & metadata**: 4-section and 5-section binary `IPJ` projections (geographic `method_id=1` and Transverse Mercator / UTM `method_id=11`), `_PJ_*` channel `REG` fallbacks, `__dbreg`, `Line Selection`, `Display List`, `EXT/LMSL`, activity logs, and `SUPER` creation date.
- **GIS exports**: pure-Python GeoPackage 1.2, OGR VRT + CSV, GeoJSON, and `GeoDataFrame`, verified round-trip with GDAL/OGR (`pyogrio`) and `pyproj`.

## Known limitations

- **Read-only**: writing or modifying `.gdb` files is out of scope.
- **Strict variant rejection**: unseen header versions, page sizes, compression codecs, or integer/string encodings raise `UnsupportedGdbFeatureError`. Known text fields require ASCII. Unknown blobs can be read as opaque bytes.
- **No embedded vector geometries**: `!CBD` databases store point/line trajectories only through coordinate channels (`DB_CHAN_X`, `DB_CHAN_Y`); embedded polygons, masks, or populated line bounding boxes were not present in the analyzed format.
- **Auxiliary IPJ & opaque blobs**: `IPJ` sections 1–3 (vertical/orientation/warp metadata) and unknown non-`REG` blobs are preserved as raw bytes without semantic decoding.
- **Non-aligned fiducials**: `read_line()` requires a common grid. GIS exports align attributes to the X channel grid only when increments match and origin differences are integer multiples of the step. The non-spatial OGR layer covers all aligned allocated sample positions. The reader performs no interpolation.
- **In-memory reads**: `read_channel()` and `read_line()` materialize arrays/DataFrames in RAM.

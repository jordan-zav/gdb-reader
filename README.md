<p align="center"><strong>English</strong> · <a href="README.es.md">Español</a></p>

<div align="center">

# GDB Reader

**Clean-room, read-only pure-Python Geosoft GDB (!CBD) reader for GIS and GDAL interoperability**

Python 3.10+ · GeoPackage 1.2 · OGR VRT · GeoJSON · Python API and CLI

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3775A9?logo=python&logoColor=white)](https://github.com/jordan-zav/gdb-reader)
[![Dependencies: NumPy + pandas](https://img.shields.io/badge/deps-NumPy%20%2B%20pandas-0f766e)](#installation)
[![GDAL / GeoPackage](https://img.shields.io/badge/GIS-GeoPackage%201.2%20%2B%20VRT-589632)](#gis-and-gdal-interoperability)
[![License: MIT](https://img.shields.io/badge/license-MIT-334155)](LICENSE)

</div>

## How it works

GDB Reader is an independent, clean-room, read-only implementation of the binary `!CBD` database format. It opens databases through a read-only `mmap` handle (safe for files larger than 4 GiB), discovers the object directory and symbol table dynamically from the 280-byte header, decodes direct (`block_kind=200`) and compressed (`block_kind=202`, RAW and LZRW1) channel blocks, and reconstructs 2D/3D line and point geometries from declared coordinate channels.

Channel types `int16`, `int32`, `float32`, `float64`, and fixed-width ASCII are decoded with their verified dummy sentinels. Multi-column array channels are reshaped in row-major order.

## Installation

With Python 3.10 or newer, install from the repository checkout:

~~~shell
python -m pip install -e ".[geo,dev]"
python -m pytest -v
~~~

The core package requires only `numpy` and `pandas`. The `geo` extra adds `pyproj`, `shapely`, `geopandas`, and `pyogrio` for `GeoDataFrame` conversion and GDAL/OGR interoperability checks. File exports (`to_gpkg`, `to_gdal_vrt`, `to_geojson`) use only the Python standard library.

## Python API

~~~python
from gdb_reader import open_gdb, to_gpkg

with open_gdb("survey.gdb") as db:
    line = db.list_lines()[0]["name"]
    channels = db.list_channels()
    crs = db.get_crs()
    samples = db.read_line(line, expand_arrays=True)
    values = db.read_channel(line, channels[0]["name"])
    to_gpkg(db, "survey_points.gpkg", mode="points", lines=[line])
~~~

Use `get_crs_pairs()` to inspect all coordinate pairs, `get_metadata()` for the database inventory, and `read_blob(name)` for raw metadata blobs.

## Command line

The console entry point is `gdb-reader` (also available as `python -m gdb_reader`):

~~~shell
gdb-reader info survey.gdb --json
gdb-reader lines survey.gdb
gdb-reader channels survey.gdb
gdb-reader export survey.gdb survey_lines.gpkg
gdb-reader export survey.gdb survey_points.vrt --mode points --expand-arrays
~~~

Export targets must be new files. Run `gdb-reader export --help` for line, channel, layer, and coordinate overrides. Channel selection and array expansion apply to point exports. The CLI returns 2 for invalid usage and 1 for read or export failures.

## GIS and GDAL interoperability

- **GeoPackage 1.2** (`to_gpkg`): pure-Python `sqlite3` writer producing OGC `GP` binary WKB geometries, `gpkg_spatial_ref_sys` with `to_wkt1()`, and exact bounding boxes readable directly in GDAL/OGR and QGIS.
- **OGR Virtual Format** (`to_gdal_vrt`): writes a companion CSV and `.vrt` with `<LayerSRS>` set to `to_wkt1()` for direct ingestion by `ogrinfo`, `ogr2ogr`, `pyogrio`, or QGIS.
- **GDAL RFC 76 Python driver** ([ogr_GeosoftGDB.py](gdal_driver/ogr_GeosoftGDB.py)): register the format directly in `ogrinfo`, `ogr2ogr`, or QGIS. Get the plugin from the source checkout or source distribution. The wheel installs the reader and CLI. Use a GDAL build with RFC 76 support and make the reader and its dependencies available to GDAL's Python interpreter. Run these commands from the source root.

~~~shell
# Linux / macOS
export GDAL_DRIVER_PATH="$PWD/gdal_driver"
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
ogrinfo --formats
ogrinfo -so survey.gdb lines
ogr2ogr survey_lines.gpkg survey.gdb lines
~~~

~~~powershell
# Windows PowerShell
$env:GDAL_DRIVER_PATH = (Resolve-Path gdal_driver).Path
$env:PYTHONPATH = (@($PWD.Path, $env:PYTHONPATH) | Where-Object { $_ }) -join [IO.Path]::PathSeparator
ogrinfo -so survey.gdb points -oo EXPAND_ARRAYS=YES
~~~

- **GeoJSON and GeoDataFrame** (`to_geojson`, `to_geodataframe`): preserve source coordinates and attach `crs_name` / `crs_wkt` or a `pyproj.CRS`. For projected or non-WGS84 coordinates, use GeoPackage or VRT with consumers that expect RFC 7946 GeoJSON.

The driver accepts `X_CHANNEL`, `Y_CHANNEL`, `Z_CHANNEL` and `EXPAND_ARRAYS` as open options. Array fields hold JSON strings by default and expand to indexed fields with `EXPAND_ARRAYS=YES`. Without a declared coordinate pair or explicit overrides, the driver exposes a non-spatial points table.

CRS preservation is strict: exports never assume WGS84, never reproject coordinates silently, and never guess a CRS from coordinate magnitudes. Explicit coordinate channels receive a CRS only when they match a declared pair.

## Scope and limitations

See [Limitations](docs/LIMITATIONS.md) · [Limitaciones](docs/LIMITATIONS.es.md) and [Binary format](docs/FORMAT.md) · [Formato binario](docs/FORMAT.es.md). The reader raises explicit errors (`GdbFormatError`, `UnsupportedGdbFeatureError`) on unknown header versions, codecs, or channel types rather than guessing silently.

## Clean-room validation and public test data

The binary format specification and reader were inferred and verified strictly through clean-room analysis of public airborne geophysical `.gdb` databases from the [Natural Resources Canada Geophysical Data Repository](https://geophysical-data.canada.ca/Portal/Search) (distributed under the [Open Government Licence – Canada](https://open.canada.ca/en/open-government-licence-canada)), without inspecting or decompiling proprietary software. No third-party survey datasets are redistributed in this repository; contributors and GDAL/OGR maintainers can download open `.gdb` files directly from that portal to test against real-world surveys.

| Aggregate validation metric | Verified result |
| --- | --- |
| Public `.gdb` databases decoded exhaustively (4 MiB – 4.08 GiB) | **22 / 22** (0 decode errors) |
| Survey lines decoded (traverse and tie lines) | **6,622** |
| Channel blocks decoded (`block_kind` 200 and 202, RAW + LZRW1) | **416,885** |
| Total scalar elements decoded (including 256-bin array channels) | **5,028,804,385** |
| Cell-by-cell reference CSV parity (60 lines × 32 channels) | **1,748,572** numeric cells (`max_abs_err = 0.0`, `7,479` dummies), **62,449** fiducials, **249,796** strings |
| GIS readback verified on external engines | **GDAL 3.11.4** (`pyogrio`, `ogrinfo`, `ogr2ogr`) and **QGIS 4.4.1** (GeoPackage 1.2 and OGR VRT 2D/3D) |

## Citation and license

Jordan Zavaleta, *GDB Reader: clean-room pure-Python Geosoft GDB (!CBD) reader*. See [CITATION.cff](CITATION.cff), [CHANGELOG.md](CHANGELOG.md), [GDAL driver RFC](docs/GDAL_DRIVER_RFC.md), and [MIT License](LICENSE).

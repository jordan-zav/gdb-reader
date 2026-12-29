<p align="center"><a href="README.md">English</a> · <strong>Español</strong></p>

<div align="center">

# GDB Reader

**Lector clean-room de solo lectura en Python puro para bases Geosoft GDB (!CBD), listo para SIG y GDAL**

Python 3.10+ · GeoPackage 1.2 · OGR VRT · GeoJSON · API de Python y CLI

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3775A9?logo=python&logoColor=white)](https://github.com/jordan-zav/gdb-reader)
[![Dependencias: NumPy + pandas](https://img.shields.io/badge/deps-NumPy%20%2B%20pandas-0f766e)](#instalación)
[![GDAL / GeoPackage](https://img.shields.io/badge/GIS-GeoPackage%201.2%20%2B%20VRT-589632)](#interoperabilidad-sig-y-gdal)
[![Licencia: MIT](https://img.shields.io/badge/license-MIT-334155)](LICENSE)

</div>

## Funcionamiento

GDB Reader es una implementación independiente, clean-room y de solo lectura del formato binario `!CBD`. Abre los archivos mediante `mmap` de solo lectura (apto para archivos mayores de 4 GiB), calcula dinámicamente el directorio de objetos y la tabla de símbolos desde la cabecera de 280 bytes, decodifica bloques directos (`block_kind=200`) y comprimidos (`block_kind=202`, RAW y LZRW1), y reconstruye geometrías 2D/3D de líneas y puntos desde los canales de coordenadas declarados.

Decodifica canales `int16`, `int32`, `float32`, `float64` y ASCII de ancho fijo con sus sentinelas dummy verificados, y reorganiza canales arreglo en orden row-major.

## Instalación

Con Python 3.10 o superior, desde la raíz del repositorio:

~~~shell
python -m pip install -e ".[geo,dev]"
python -m pytest -v
~~~

El núcleo solo requiere `numpy` y `pandas`. El extra `geo` añade `pyproj`, `shapely`, `geopandas` y `pyogrio` para `GeoDataFrame` y pruebas reales de interoperabilidad con GDAL/OGR. Los exportadores (`to_gpkg`, `to_gdal_vrt`, `to_geojson`) usan únicamente la biblioteca estándar de Python.

## API de Python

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

Usa `get_crs_pairs()` para inspeccionar todos los pares de coordenadas, `get_metadata()` para el inventario de la base y `read_blob(name)` para leer blobs crudos.

## Línea de comandos

El comando instalado es `gdb-reader` (equivalente a `python -m gdb_reader`):

~~~shell
gdb-reader info survey.gdb --json
gdb-reader lines survey.gdb
gdb-reader channels survey.gdb
gdb-reader export survey.gdb survey_lines.gpkg
gdb-reader export survey.gdb survey_points.vrt --mode points --expand-arrays
~~~

Las rutas de salida deben ser archivos nuevos. Ejecuta `gdb-reader export --help` para ver los filtros y las opciones de capa y ejes. La selección de canales y la expansión de arreglos se aplican al exportar puntos. La CLI devuelve 2 si el uso es inválido y 1 si falla la lectura o la exportación.

## Interoperabilidad SIG y GDAL

- **GeoPackage 1.2** (`to_gpkg`): escritor en Python puro con `sqlite3` que genera geometrías WKB con cabecera binaria `GP`, tabla `gpkg_spatial_ref_sys` con `to_wkt1()` y extensiones exactas legibles directamente por GDAL/OGR y QGIS.
- **OGR Virtual Format** (`to_gdal_vrt`): genera un CSV compañero y un `.vrt` con `<LayerSRS>` fijado con `to_wkt1()` para `ogrinfo`, `ogr2ogr`, `pyogrio` o QGIS.
- **Controlador GDAL RFC 76 en Python** ([ogr_GeosoftGDB.py](gdal_driver/ogr_GeosoftGDB.py)): registra el formato directamente en `ogrinfo`, `ogr2ogr` o QGIS. El controlador está en el repositorio y en la distribución de código fuente. La rueda instala el lector y la CLI. Usa una compilación de GDAL compatible con RFC 76 y pon el lector y sus dependencias al alcance del intérprete de Python que utiliza GDAL. Ejecuta estos comandos desde la raíz del código fuente.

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

- **GeoJSON y GeoDataFrame** (`to_geojson`, `to_geodataframe`): conservan las coordenadas nativas y adjuntan `crs_name` / `crs_wkt` o un `pyproj.CRS`. Para coordenadas proyectadas o ajenas a WGS84, usa GeoPackage o VRT si el consumidor espera GeoJSON conforme a RFC 7946.

El controlador acepta `X_CHANNEL`, `Y_CHANNEL`, `Z_CHANNEL` y `EXPAND_ARRAYS` como opciones de apertura. Por defecto, los arreglos se guardan como cadenas JSON. Con `EXPAND_ARRAYS=YES` se crean campos indexados. Sin un par de coordenadas declarado ni ejes explícitos, el controlador expone una tabla de puntos sin geometría.

La preservación del CRS es estricta: nunca se asume WGS84, nunca se reproyecta en silencio y nunca se adivina un CRS por la magnitud de las coordenadas. Los canales explícitos reciben un CRS solo cuando coinciden con un par declarado.

## Alcance y limitaciones

Consulta [Limitations](docs/LIMITATIONS.md) · [Limitaciones](docs/LIMITATIONS.es.md) y [Binary format](docs/FORMAT.md) · [Formato binario](docs/FORMAT.es.md). El lector lanza excepciones explícitas (`GdbFormatError`, `UnsupportedGdbFeatureError`) ante versiones, códecs o tipos de canal desconocidos en lugar de adivinar en silencio.

## Validación clean-room y datos públicos de prueba

La especificación binaria y el lector se infirieron y verificaron estrictamente mediante análisis clean-room de bases `.gdb` aerogeofísicas públicas del [Repositorio de Datos Geofísicos de Natural Resources Canada](https://geophysical-data.canada.ca/Portal/Search) (publicadas bajo la [Open Government Licence – Canada](https://open.canada.ca/en/open-government-licence-canada)), sin inspeccionar ni descompilar software propietario. Este repositorio no redistribuye datos de terceros; quienes deseen probar o contribuir al soporte en GDAL/OGR pueden descargar archivos `.gdb` abiertos directamente desde ese portal.

| Métrica agregada de validación | Resultado verificado |
| --- | --- |
| Bases `.gdb` públicas decodificadas de forma exhaustiva (4 MiB – 4.08 GiB) | **22 / 22** (0 errores de decodificación) |
| Líneas de levantamiento decodificadas (travesía y amarre) | **6,622** |
| Bloques de canal decodificados (`block_kind` 200 y 202, RAW + LZRW1) | **416,885** |
| Elementos escalares totales decodificados (incluidos arreglos de 256 canales) | **5,028,804,385** |
| Paridad celda a celda contra CSV de referencia (60 líneas × 32 canales) | **1,748,572** celdas numéricas (`max_abs_err = 0.0`, `7,479` dummies), **62,449** fiducials y **249,796** textos |
| Lectura de regreso verificada en motores SIG externos | **GDAL 3.11.4** (`pyogrio`, `ogrinfo`, `ogr2ogr`) y **QGIS 4.4.1** (GeoPackage 1.2 y OGR VRT 2D/3D) |

## Cita y licencia

Jordan Zavaleta, *GDB Reader: clean-room pure-Python Geosoft GDB (!CBD) reader*. Consulta [CITATION.cff](CITATION.cff), [CHANGELOG.md](CHANGELOG.md), [GDAL driver RFC](docs/GDAL_DRIVER_RFC.md) y [Licencia MIT](LICENSE).

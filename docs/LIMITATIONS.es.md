# Alcance y limitaciones

## Alcance verificado

- Contenedor: firma !CBD, version 0x10020000, hdr_body_size igual a 264, page_size igual a 1024, compression_level en 0 o 1 y acceso mmap de solo lectura (incluidos archivos mayores de 4 GiB).
- Bloques de canal: block_kind 200 sin comprimir y block_kind 202 comprimido (fragmentos RAW C3 D2 E1 F0 y LZRW1 C7 D6 E5 F4).
- Tipos y sentinelas dummy: int16 (dtype 2, dummy -32767), int32 (dtype 3, dummy -2147483647), float32 (dtype 4, dummy 0xF49DC5AE), float64 (dtype 5, dummy 0xC693B8B5B5056E17), ASCII fijo terminado en NUL (dtype negativo) y arreglos row-major (array mayor o igual que 1).
- CRS y metadatos: bloques binarios IPJ de 4 y 5 secciones (geografico method_id 1 y Transverse Mercator / UTM method_id 11), respaldo _PJ_* en REG de canal, __dbreg, Line Selection, Display List, EXT/LMSL, registros de actividad y fecha de creacion en SUPER.
- Exportaciones SIG: GeoPackage 1.2 en Python puro, OGR VRT con CSV, GeoJSON y GeoDataFrame, verificados en lectura de regreso con GDAL/OGR (pyogrio) y pyproj.

## Limitaciones conocidas

- Solo lectura: la escritura o modificacion de archivos .gdb queda fuera de alcance.
- Rechazo estricto de variantes: las versiones de cabecera, tamanos de pagina, compresores o codificaciones de enteros y texto no verificados producen UnsupportedGdbFeatureError. Los campos de texto conocidos requieren ASCII. Los blobs desconocidos pueden leerse como bytes opacos.
- Sin geometrias vectoriales embebidas: las bases !CBD representan trayectorias de puntos y lineas mediante canales de coordenadas (DB_CHAN_X, DB_CHAN_Y); no se observaron poligonos ni envolventes pobladas en el formato.
- Secciones auxiliares de IPJ y blobs opacos: las secciones 1 a 3 del IPJ (metadatos verticales, orientacion o alabeo) y blobs no REG desconocidos se conservan como bytes crudos sin interpretacion semantica.
- Fiduciales no alineados: read_line() exige una rejilla comun. Las exportaciones SIG alinean atributos a la rejilla de X solo cuando los incrementos coinciden y el desplazamiento de origen es multiplo entero del paso. La capa OGR sin geometria abarca todas las posiciones de muestra asignadas y alineadas. El lector no interpola.
- Lectura en memoria: read_channel() y read_line() materializan los arreglos y DataFrames en RAM.

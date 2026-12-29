# Especificacion binaria del formato GDB (!CBD)

Especificacion clean-room inferida del analisis binario de solo lectura. Los enteros y flotantes multibyte usan little-endian. Los desplazamientos con signo + son relativos al inicio de la estructura correspondiente.

## Cabecera del archivo (0x0000 a 0x0117, 280 bytes)

- +0x00 bytes[4]: firma !CBD (0x21 0x43 0x42 0x44).
- +0x04 u32: flags reservados (0).
- +0x08 u32: version del formato (0x10020000).
- +0x0C u32: hdr_body_size (264). El directorio de objetos comienza en 16 + hdr_body_size.
- +0x18 a +0x28: cinco u32 con capacidades (max_chans, max_blobs, undo_pool_size, max_lines, max_users).
- +0x2C u32: n_obj_total.
- +0x30, +0x34, +0x38, +0x3C: cuatro u32 con bases de objeto (blob_obj_base, user_obj_base, undo_obj_base y copia).
- +0x40 u32: n_syms.
- +0x44 a +0x50: cuatro u32 con bases de simbolo (blobs, lineas, canales y usuarios).
- +0x54 a +0x60: cuatro u32 con copias de capacidades.
- +0x64 u32: page_size (1024 bytes).
- +0x68 u32: sym_table_end.
- +0x6C, +0x70: u32 first_data_page y u32 data_page_count.
- +0x78 u32: compression_level (0 sin compresion, 1 con compresion).

La tabla de simbolos sigue al directorio, que ocupa seis veces n_obj_total bytes. Los datos comienzan en first_data_page multiplicado por page_size. Se comprueban los limites, las copias de los campos y la longitud declarada del archivo.

## Directorio de objetos y tabla de simbolos

Cada entrada del directorio mide 6 bytes (u32 raw_pg, u16 npages). Los 30 bits bajos de raw_pg indican la pagina relativa a first_data_page. Los 2 bits altos indican el estado: 0 sin asignar, 1 ranura libre de deshacer, 2 primario activo o respaldo vigente, 3 primario con respaldo vigente o copia historica retirada.

El indice del par linea-canal es (line_sym - line_sym_base) * max_chans + (chan_sym - chan_sym_base). El de un blob es blob_obj_base + blob_sym.

Cada primario en estado 3 tiene un unico respaldo vigente en estado 2 enlazado por el identificador de propietario. Las copias historicas en estado 3 se validan por propietario, cabecera y extension, y se excluyen de la lectura de datos activos. Las extensiones asignadas deben ser disjuntas.

Cada registro de la tabla de simbolos mide 128 bytes: +0x00 char[64] ASCII terminado en NUL, +0x4C i16 categoria/dtype, +0x4E u16 estado (0 activo, 1 libre, 2 sistema). En lineas: +0x54 f64 fecha decimal, +0x5C i32 numero, +0x60 i32 tipo (0 travesia, 2 amarre), +0x64 i32 vuelo. En canales: +0x56 ancho, +0x58 decimales, +0x5A proteccion, +0x64 f64 incremento fiducial, +0x6E u16 array. En el usuario SUPER: +0x40 f64 fecha de creacion.

## Bloques de datos (block_kind 200 y 202)

Cabecera comun de 24 bytes: magic CC CC 00 FF, alloc_pages, used_pages, obj_id, flags (0x80000000) y block_kind.

- block_kind 200 (directo sin comprimir): +0x18 f64 fid_start, +0x20 f64 fid_inc, +0x28 u32 count, +0x2C i32 dtype, +0x30 muestras crudas.
- block_kind 202 (comprimido por fragmentos): +0x18 u32 uncomp_bytes, +0x1C u32 comp_bytes, +0x20 f64 fid_start, +0x28 f64 fid_inc, +0x30 u32 count, +0x34 i32 dtype, +0x38 firma 0F 0E FF FE 12 34 56 78, +0x40 u32 version 1, +0x44 u32 reservado 0, +0x48 fragmentos consecutivos con codec RAW (C3 D2 E1 F0) o LZRW1 (C7 D6 E5 F4).

Cada fragmento tiene 12 bytes de cabecera: tamaño decodificado u32, tamaño total u32 y marca de cuatro bytes. RAW exige que el tamaño de la carga sea igual al decodificado. LZRW1 consume palabras de control u16 del bit menos significativo al mas significativo. El bit cero lee un literal y el bit uno lee dos bytes b0 y b1. La longitud de copia es (b0 & 0x0F) + 1 y la distancia es ((b0 & 0xF0) << 4) | b1. La copia avanza byte a byte, admite solapamiento y se limita al mismo fragmento. El fragmento y la secuencia deben consumirse completos.

| dtype | Representacion | Dummy |
| --- | --- | --- |
| 2 | i16 | -32767, bits 0x8001 |
| 3 | i32 | -2147483647, bits 0x80000001 |
| 4 | f32 | bits 0xF49DC5AE |
| 5 | f64 | -1e32, bits 0xC693B8B5B5056E17 |
| Negativo | ASCII estricto terminado en NUL dentro del ancho -dtype | Cadena vacia |

El campo count cuenta elementos. Al dividirlo por el ancho del arreglo se obtiene el numero de filas y el resto debe ser cero. Los elementos de una fila son contiguos. La conversion opcional de valores dummy numericos compara sus patrones de bits.

## Blobs de metadatos y CRS (block_kind 100)

La carga util comienza en +0x1C con longitud u32 en +0x18. Los blobs estructurados usan envoltorio BF (FF 00 F0 0F contenedor exterior y FF 00 E1 1E secciones).

- IPJ (4 secciones = 940 bytes, 5 secciones = 1044 bytes): seccion 0 con nombre, method_id (1 geografico, 11 Transverse Mercator / UTM), datum, elipsoide, semieje mayor a, excentricidad e, transformacion, unidades y hasta 8 parametros de proyeccion; secciones 1 a 3 auxiliares; seccion 4 opcional con autoridad y codigo EPSG.
- REG (__dbreg, __chan_sym, __line_sym): pares clave-valor de 256 bytes (UNITS, CLASS, LABEL, FORMULA, _PJ_*, DB_CHAN_X, DB_CHAN_Y).
- Otros blobs: Line Selection (1 byte por linea), Display List (VV), Database Extension Objects (LMSL) y blobs ASCII de actividad o seleccion.

La cabecera BF mide 32 bytes y contiene el tamaño de cuerpo en +0x04 y la version 1 en +0x0C. Las secciones deben ocupar el cuerpo completo. En un IPJ, la marca interior repite el indice de la seccion en sus 16 bytes. Los parametros de Transverse Mercator ocupan los indices 0, 1, 4, 5 y 6 del vector de proyeccion. El valor -1e32 indica ausencia. La quinta seccion repite el metodo de la primera y declara un codigo EPSG cuando la autoridad dice EPSG y el codigo es distinto de cero.

DB_CHAN_X y DB_CHAN_Y declaran el par principal. El blob ?|IPJ_X:Y define ese par y los registros _PJ_ de canal sirven de respaldo. Se omiten las referencias de marcador *unknown y Temp99. Cuando no hay declaracion principal, se puede usar un unico par disponible. Con varios pares se necesitan ejes explicitos.

Se conservan el datum, el elipsoide, el meridiano, la proyeccion, las unidades y el codigo EPSG declarado. Las rotaciones Helmert binarias se convierten de radianes a segundos de arco y el multiplicador de escala a una correccion en partes por millon para WKT1. REG ya usa segundos de arco y partes por millon. Los blobs no reconocidos conservan su carga util cruda sin la cabecera de 28 bytes. Consulta el [RFC del controlador](GDAL_DRIVER_RFC.md) para el mapeo OGR propuesto.

## Lectura y exportacion

Un par sin asignar carece de arreglo. Las tablas rellenan canales numericos ausentes con NaN y canales de texto ausentes con None. Las tablas requieren el mismo numero de filas y desplazamiento cero. Se comparan los incrementos con tolerancia relativa de 1e-12 y absoluta de hasta 1e-9, limitada a 0.001 pasos. El desplazamiento entre origenes admite un error maximo de 0.001 pasos.

Las geometrias usan la rejilla de X y alinean canales con incrementos iguales y desplazamientos en pasos enteros. Se omiten posiciones no finitas y se exportan lineas con al menos dos posiciones validas. Se conservan las coordenadas nativas y el CRS declarado. Los atributos ausentes y los valores dummy de texto vacio se vuelven nulos en las entidades SIG.

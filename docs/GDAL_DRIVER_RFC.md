# RFC: read-only native GDAL/OGR driver for geoscience GDB

## Scope and identification

Implement a vector driver in C++ for single-file !CBD containers, with the supported profile defined in the [binary format specification](FORMAT.md). The Python package and its independent synthetic fixtures provide behavioral reference points. Develop from the published byte layout and generated fixtures. The driver opens read-only and exposes two layers, lines and points. Dataset creation, edits, arbitrary projection methods, and interpretation of opaque extension bodies are outside the initial scope.

Register an identify callback that checks the four-byte signature and distinguishes this file container from directory-based datasets that share the extension. Open must check the reserved flags, version 0x10020000, body size 264, page size 1024, and supported compression level before exposing any layer. Reject update access. Translate malformed data, unsupported variants, and I/O failures into distinct GDAL errors.

## Container and indexing

Use RAII ownership of the read-only file and mapping. Provide checked range reads through a backend that can use mmap on local files. A buffered seek/read backend using VSI large-file APIs can implement the same contract, including mapping failures and windowed access. Only advertise virtual I/O after the VSI backend is implemented and tested. Decode little-endian values by byte loads or memcpy plus byte swapping. Avoid unaligned typed loads and host struct layout dependencies.

Read the 280-byte header, derive the directory and symbol offsets, and validate capacity sums/products, symbol bases, duplicates, the declared end of the symbol table, and page bounds. A six-byte directory entry contains a u32 page/state word and a u16 page count. Mask the lower 30 bits before computing the absolute page. Dispatch states by table range. State 0 is unassigned, state 1 is free undo, state 2 is active primary or current backup, and state 3 is a primary with a backup or a retired undo version. Unallocated and free entries have no extent. Validate every allocated extent, common block header, and owner. Sort allocated intervals to reject overlaps. Enforce a one-to-one relation between state-3 primaries and state-2 undo copies. Validate retired copies and their owner range while excluding them from feature reads.

Index the 128-byte symbols by range and name. Skip free entries before interpreting names. Read line IDs, kinds, flights and decimal-year dates, and channel element type, width, decimals, protection, nominal increment, attribute and array count. Decode ASCII up to a required terminator where specified. Check active block owners against the channel slot or blob ID. Keep REG metadata separate from feature data and preserve unknown blobs as opaque payloads.

## Block decoding and sample cursor

Check the common 24-byte block header, page counts, flags and kind. For direct kind 200, produce a bounded payload view starting at byte 48. For kind 202, bound the stream starting at byte 56 by its declared stream size. Check the declared decoded size against element count times element width. Level 0 permits only direct channel blocks and level 1 permits both kinds.

Validate the 16-byte stream header and each 12-byte chunk header. RAW copies exactly its declared decoded length. LZRW1 uses little-endian 16-bit control words, low bit first, with literal bytes for zero bits and two-byte references for one bits. Decode length as (b0 & 15) + 1, distance as ((b0 & 240) << 4) | b1. Check remaining input and output before each operation, then copy forward to support overlap. Reset the reference window at every chunk boundary. Demand exact consumption and matching output sizes. The maximum reference distance is 4095, so a ring buffer suffices for a streaming implementation. Maintain any partial element or array row between chunk reads.

Support signed i16 and i32 for dtype 2 and 3, IEEE f32 and f64 for 4 and 5, and fixed-width strict ASCII of width −dtype for negative types. Widen before negating dtype or multiplying lengths. Reject unsupported positive codes or inconsistent symbol/block types. Match dummy patterns before casting or widening: 0x8001, 0x80000001, 0xF49DC5AE, and 0xC693B8B5B5056E17 respectively. Empty ASCII strings are text dummies. Treat count as elements and require divisibility by array width. One row contains consecutive array components in source order.

## Coordinate catalogs and OGRSpatialReference

Resolve DB_CHAN_X and DB_CHAN_Y from __dbreg. Match their pair against ?|IPJ_X:Y or the channel REG fallback. Enumerate other pairs without implicitly selecting among multiple candidates. Explicit X/Y overrides use the matched definition, if present. Ignore placeholder references identified by the format. Parse IPJ BF wrapper and ordered sections 0–3 or 0–4 with exact size accounting, validated signatures, versions, and repeated indexes. Section 0 supplies the parameters, sections 1–3 stay opaque, and section 4 supplies explicit authority and code when present.

Parse quoted CSV in the _PJ_NAME, _PJ_DATUM_TRANSFORM, _PJ_ELLIPSOID, _PJ_PROJECTION, and _PJ_UNITS REG values. Map these respectively to CRS name, transformation name and optional seven parameters, ellipsoid name and semi-major axis/eccentricity/prime meridian, projection name and origin/scale/offsets, and unit name and scale. Recognize Transverse Mercator by name. An empty projection record with dega units denotes geographic coordinates. The matching binary IPJ definition takes priority over REG.

Build OGRSpatialReference from the stored parameters using SetGeogCS and, for method 11, SetProjCS, SetLinearUnits and SetTM or equivalent WKT import. For inverse flattening use (1 + sqrt(1 − e²)) / e², or zero for a sphere. Use degrees for geographic latitude and longitude unless the source declares a different angular scale. For the projected CRS convert false offsets as needed for any API that expects metres. Method 1 uses the geographic definition directly. Transverse Mercator uses IPJ parameter indexes 0, 1, 4, 5, and 6. Treat −1e32 as absent and reject incomplete parameters for a supported CRS instead of filling them from defaults. Validate finite values, positive axis and unit scale, and 0 ≤ e < 1.

Preserve translations and convert binary rotations from radians to arcseconds. Convert a nonzero scale multiplier to (scale − 1) × 1e6 ppm, treating a zero multiplier field as zero correction. REG rotations and scale correction already use arcseconds and ppm. Carry these through SetTOWGS84 or equivalent WKT import. Attach explicit EPSG authority to the constructed CRS when declared. Preserve the stored definition even if an authority lookup would supply differing parameters. Use traditional GIS axis mapping for X/Y coordinate order. Unknown CRS gives a null spatial reference, without modifying coordinates.

## OGR layers and fiducials

The dataset owns both feature definitions and the shared immutable container index. Each OGRLayer keeps an independent cursor with ResetReading and GetNextFeature. Iterate in line symbol order and point sample order. Apply OGR spatial and attribute filters after feature construction. Use checked GIntBig identifiers. A deterministic initial approach uses the source line slot as a line FID and a prefix sum of X-row counts plus sample index for point FIDs. Filtered or invalid positions can leave gaps. Advertise fast counts, extent, and random access only if equivalent implementations are available.

The lines layer uses LineString or LineStringZ with line name, source type, flight, and source decimal-year date. Emit a feature for each line with at least two valid coordinate positions. The points layer uses Point or PointZ with LINE, FIDUCIAL and selected channels. Array components may be split into scalar fields. To preserve component nulls in an unsplit array use a JSON string field. Choose numeric scalar types from dtype and use OGR nulls for dummies and missing values. Disambiguate collisions with reserved field names deterministically. Expose LINE_SELECTION and Display List as metadata without silently filtering layer content by them.

Drive iteration from the X grid, with fiducial at sample i equal to X start + i × X increment. Align channels only if increments agree within the documented tolerances and the origin difference is within tolerance of an integer multiple of the reference increment. With shift defined as (other start − X start) / X increment, an X row i reads row i − shift from the other channel. Never extrapolate or interpolate. Missing or out-of-range coordinate samples and nonfinite coordinates suppress the geometry position. Absent, out-of-range, dummy and nonfinite numeric attributes become nulls. Drop lines with fewer than two valid positions. Allow explicit scalar Z and coordinate channel overrides, validating all named coordinate channels.

## Large files and resource limits

Use checked 64-bit file offsets and lengths and separately check each conversion to size_t. Compute page offsets in 64 bits before addition or multiplication. A file over 4 GiB must work whether accessed by a full read-only mapping, aligned views, or bounded reads. Keep indexes independent of mapped pointer lifetimes. Use bounded chunk and row cursors, with allocations checked before reserving memory from file-controlled lengths. Layers should stream points without building a dataset-wide table. A line geometry requires memory proportional to one line's valid positions. An optional chunk index can accelerate seekable channel reads after validation. Release views before closing the file and keep error paths exception-safe.

## Synthetic acceptance vectors

Generate files from documented constants and assert byte-level and feature-level expectations.

| Case | Input and expected result |
| --- | --- |
| Header and extent | Minimal valid header with 1024-byte pages. Reject bad signature, version, capacity/base mismatch and a truncated last page. |
| Undo states | Active primary with current backup and historical copy. Return active samples only. Reject duplicated current backup, wrong owner, and overlapping extents. |
| Kind 200 | i16 bytes 16 00 17 00 01 80 19 00 yield 22, 23, null, 25. |
| Kind 202 | LZRW1 payload 02 00 00 04 01 emits six zero bytes. Append a RAW chunk containing two zero bytes to decode four i16 zeros. Reject zero distance, cross-chunk references, truncation and extra bytes. |
| Arrays and text | Four f32 components [1, dummy, 3, 4] form one row. A fixed-width ASCII slot with an initial NUL is missing. Reject count not divisible by width. |
| Coordinate metadata | Cover four-section geographic IPJ without authority, five-section projected IPJ with explicit authority, REG-only fallback, ambiguous primary, and corrupt BF sizes. Compare native coordinate tuples and normalized SRS semantics. |
| Fiducial grids | X starts at 100 with step 0.25. A second grid at 100.25 starts at X row 1. Verify null attributes outside its range and reject a half-step shift. |
| OGR iteration | Compare point/line geometry, fields and CRS with the synthetic Python outputs. Verify repeated reads, filter application and independent layer cursors. |
| Large file | Sparse fixture with a valid allocated extent beyond 4 GiB. Compare sample values with a small equivalent fixture and verify bounded memory use. |

Use the standalone synthetic tests for reference outputs, including GeoPackage and OGR VRT readback with GDAL. The native driver is ready when direct OGR iteration matches the documented schema and synthetic feature semantics and the negative vectors fail cleanly. For real-world interoperability testing, open airborne geophysical `.gdb` datasets are available from the [Natural Resources Canada Geophysical Data Repository](https://geophysical-data.canada.ca/Portal/Search) under the [Open Government Licence – Canada](https://open.canada.ca/en/open-government-licence-canada).

Across 22 public airborne surveys (4 MiB to 4.08 GiB), the reference Python reader decoded 6,622 lines, 416,885 channel blocks, and 5,028,804,385 scalar elements with 0 errors, achieving exact cell-by-cell reference parity (1,748,572 numeric cells with `max_abs_err = 0.0`, 62,449 fiducials, and 249,796 strings) and verified GeoPackage 1.2 / OGR VRT readback in GDAL 3.11.4 and QGIS 4.4.1.

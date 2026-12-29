# Verified GDB binary format

This specification describes the read-only interpretation of version 0x10020000. Multibyte integers and floating-point values are little-endian. Offsets are relative to the structure named in each section. Range ends are exclusive. Unlisted bytes have no confirmed interpretation.

## File header

The header occupies 280 bytes.

| Offset | Type | Field |
| --- | --- | --- |
| 0x00 | bytes[4] | Signature !CBD |
| 0x04 | u32 | Reserved flags, zero |
| 0x08 | u32 | Version, 0x10020000 |
| 0x0C | u32 | Header body size, 264 |
| 0x18 through 0x28 | 5 × u32 | Channel, blob, undo, line, and user capacities |
| 0x2C | u32 | Total object count |
| 0x30, 0x34, 0x38, 0x3C | 4 × u32 | Blob, user, and undo object bases, then duplicate undo base |
| 0x40 | u32 | Symbol count |
| 0x44 through 0x50 | 4 × u32 | Blob, line, channel, and user symbol bases |
| 0x54 through 0x60 | 4 × u32 | Duplicate blob, line, channel, and user capacities |
| 0x64 | u32 | Page size, 1024 |
| 0x68 | u32 | End of symbol table |
| 0x6C, 0x70 | 2 × u32 | First data page and data page count |
| 0x78 | u32 | Compression level, 0 or 1 |

The object directory starts at 16 plus the header body size. The symbol table follows the directory, at directory offset plus six times the object count. Data starts at first data page times page size. Validate all derived offsets, duplicated values, ranges, and file length.

## Object directory and undo pool

Each six-byte entry contains a u32 page word and u16 page count. The lower 30 bits of the word give the page relative to the first data page. The upper two bits encode the state.

| State | Meaning |
| --- | --- |
| 0 | Unallocated, zero extent |
| 1 | Free undo slot, zero extent |
| 2 | Active primary or current backup, depending on range |
| 3 | Primary with a current backup or retired historical copy, depending on range |

The line-channel object index is (line symbol − line symbol base) × max channel count + (channel symbol − channel symbol base). Blob index is blob object base plus blob symbol index. User slots follow blobs, and the undo pool follows users. A state-3 primary must have exactly one state-2 backup linked by owner ID. A historical state-3 undo block must point to a primary owner and pass extent and header validation. Historical blocks are excluded from the active backup relation. Check assigned extents for overlap.

## Symbols

Each symbol is 128 bytes. At 0x00 is a NUL-terminated ASCII name in 64 bytes, at 0x4C an i16 category, and at 0x4E a u16 state. State 1 marks free slots, whose names can contain binary padding. State 2 identifies system symbols in the user range.

| Group | Offset | Field |
| --- | --- | --- |
| Blob | 0x54 | u32 payload length |
| Line | 0x4C | Category 100 |
| Line | 0x50, 0x52 | u16 version fields, observed as zero |
| Line | 0x54, 0x5C | f64 decimal year and i32 line number |
| Line | 0x60, 0x64 | i32 type (0 flight, 2 tie) and i32 flight |
| Line | 0x68, 0x6C, 0x74 | f32, f64, and f64 sentinels |
| Channel | 0x4C | i16 element type |
| Channel | 0x56, 0x58, 0x5A | u16 display width, decimals, and protection |
| Channel | 0x64 | f64 default fiducial increment |
| Channel | 0x6C, 0x6E | u16 attribute and u16 column count, at least one |
| SUPER user | 0x40 | f64 creation date as a decimal year |

## Block headers and compression

The common 24-byte header starts with CC CC 00 FF. The u32 fields at 0x04, 0x08, 0x0C, 0x10, and 0x14 contain allocated pages, used pages, owner, flags (0x80000000), and block kind. Allocated pages must match the directory and used pages must be between 1 and the allocation. Padding outside the logical payload is excluded.

| Kind | Fields after common header | Payload |
| --- | --- | --- |
| 100, blob | 0x18 u32 payload size | At 0x1C, exact declared size |
| 200, direct channel | 0x18 and 0x20 f64 fiducial start and increment, 0x28 u32 count, 0x2C i32 dtype | At 0x30, count × element size. Used pages are the ceiling of (48 + payload size) / page size |
| 202, compressed channel | 0x18 and 0x1C u32 decoded bytes and stream bytes, 0x20 and 0x28 f64 fiducial start and increment, 0x30 u32 count, 0x34 i32 dtype | At 0x38, exact declared stream length |

Compression level 0 permits kind 200 for channels. Level 1 permits kinds 200 and 202. The stream starts with 0F 0E FF FE 12 34 56 78, u32 version 1, and u32 zero. Each chunk begins with u32 decoded size, u32 total chunk length including its 12-byte header, and a four-byte tag. C3 D2 E1 F0 denotes RAW and requires identical encoded and decoded payload sizes. C7 D6 E5 F4 denotes LZRW1.

LZRW1 consumes u16 control words from low to high bit. A zero bit reads one literal byte. A one bit consumes bytes b0 and b1, with copy length (b0 & 0x0F) + 1 and distance ((b0 & 0xF0) << 4) | b1. Copy forward byte by byte from that distance, allowing overlap. Back-references must stay within the current chunk. Require exact input consumption and validate each output size, the stream total, and count × element size.

| dtype | Element representation | Dummy |
| --- | --- | --- |
| 2 | i16 | −32767, bits 0x8001 |
| 3 | i32 | −2147483647, bits 0x80000001 |
| 4 | f32 | Bits 0xF49DC5AE |
| 5 | f64 | −1e32, bits 0xC693B8B5B5056E17 |
| < 0 | Strict ASCII, NUL-terminated within width −dtype | Empty string |

Count measures elements. Divide by the symbol's column count to obtain rows, rejecting nonzero remainder. Array components are contiguous within each row. Match numeric dummy values by their exact bit pattern before optional conversion to missing values. Table reads require equal row counts and a zero grid shift. Grid matching uses a relative tolerance of 1e−12 and an absolute tolerance up to 1e−9, limited to 0.001 of a sample step. Origin alignment measures displacement in sample steps, with a maximum error of 0.001 step.

## BF wrappers and metadata

A BF wrapper has a 32-byte header. Outer signature is FF 00 F0 0F and inner section signature is FF 00 E1 1E. Header fields at 0x04, 0x08, and 0x0C are a u32 body length, a word that may be nonzero, and version 1. Section extents must fit within the declared outer body.

- REG is recognized by ASCII REG followed by a space at block offset 0x60 and a minimum payload length. Offset 0x70 contains VV followed by two spaces. At 0x78 is i32 −256 and at 0x7C the entry count. Entries start at 0x80 in 256-byte slots, with NUL-terminated ASCII key and value. Four uninterpreted bytes follow. A register named with two underscores and the decimal symbol number links it to a line or channel. Recognized channel keys include UNITS, LABEL, CLASS, and FORMULA. The channel name supplies a missing label.
- Line Selection spans ceil(max_lines / 8) × 8 bytes. Each line slot consumes one byte. Nonzero indicates selection.
- Display List begins with a 12-byte prefix whose first four bytes are 00 1A CC FF. A BF wrapper starts at block offset 0x28 and contains one VV section. Within its body, VV followed by two spaces starts at offset 4, the i32 element type and u32 count start at offsets 12 and 16, and the slots start at offset 20. The slot width is the absolute value of its negative element type (observed widths 82 and 130). Each slot begins with NUL-terminated name and decimal symbol number.
- Database Extension Objects starts with a BF wrapper at block offset 0x1C and contains one section. Its body has LMSL at offset 4 and a u32 extension count at offset 12. Zero is the confirmed count.
- OE.DB_ACTIVITY_LOG exposes the activity history as text. ATLAS.GDB.LASTACCESSED has 128 bytes, and GRIDGEN_BLOB_X and GRIDGEN_BLOB_Y have 64 bytes each. The latter three expose ASCII up to the first NUL.
- Unknown non-REG blobs are opaque. The returned raw blob excludes the 28-byte block header. Geometry comes from sampled coordinates.

## IPJ and coordinate references

The IPJ payload is 940 bytes for four sections or 1044 for five. The outer BF tag is IPJ followed by NUL. Each inner header repeats the consecutive section index across its 16-byte tag area at 0x10. Require exact size accounting for the outer and inner bodies. Text fields are 64-byte NUL-terminated strings whose trailing padding can contain binary residues.

| Section | Position relative to block | Fields |
| --- | --- | --- |
| 0 | 0x05C body | 0x05C body magic 00 1A CC FF, 0x060 space-JPI signature, 0x064 u32 version 1, 0x068 name, 0x0A8 u32 method, 0x0B4 datum, 0x0F4 ellipsoid |
| 0 | continued | 0x134 semi-major axis, 0x13C eccentricity, 0x144 prime meridian, 0x14C transformation name, 0x18C seven f64 Helmert parameters, 0x1C4 units, 0x204 f64 unit scale, 0x20C projection, 0x24C eight f64 projection parameters |
| 1 | 0x28C section header | Orientation, 92-byte body |
| 2 | 0x308 section header | Deformation, 64-byte body |
| 3 | 0x368 section header | Vertical reference, 64-byte body |
| 4 | 0x3C8 section header, optional | 0x3E8 authority, 0x428 u32 authority code, 0x42C u32 repeated method |

Method 1 is geographic. Method 11 is Transverse Mercator and uses parameter indexes 0, 1, 4, 5, and 6 for latitude of origin, longitude of origin, scale, false easting, and false northing. The value −1e32 denotes an absent parameter. Auxiliary section bodies are opaque. A four-section definition carries no explicit authority or EPSG code. In the optional fifth section, the repeated method must agree with section 0. A nonzero code is interpreted as EPSG only when the authority is EPSG.

DB_CHAN_X and DB_CHAN_Y in __dbreg declare the primary coordinate pair. A blob named ?|IPJ_X:Y provides the binary definition for X and Y. Channel _PJ_ records provide additional pairs and a fallback for a pair without IPJ. Ignore placeholder references *unknown and Temp99. If the primary pair is undeclared, a single available pair can serve as the primary. With multiple pairs and no declaration, the primary CRS is unknown.

Derive inverse flattening from eccentricity, with zero for a sphere. Preserve the source datum, ellipsoid, prime meridian, projection, and units. Convert binary Helmert rotations from radians to arcseconds and scale multiplier to parts per million for WKT1 TOWGS84. The REG equivalents already carry rotations in arcseconds and scale difference in parts per million. Preserve explicit EPSG codes. See the [driver RFC](GDAL_DRIVER_RFC.md) for proposed OGR mapping.

## Read and export behavior

A missing line-channel slot yields no array. Joined tables fill absent numeric channels with NaN and absent text with None. Geometry export uses the X grid as the reference, aligning channels only at equal increments with whole-step shifts. Skip samples with nonfinite coordinates, and emit lines only when they have at least two valid positions. Keep native coordinates and any declared CRS. Missing attributes and empty ASCII dummies become null in GIS features.

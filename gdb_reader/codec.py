"""Decode the verified RAW and LZRW1 chunk formats."""

from struct import Struct

from .exceptions import GdbFormatError, UnsupportedGdbFeatureError

RAW = b"\xc3\xd2\xe1\xf0"
LZRW1 = b"\xc7\xd6\xe5\xf4"
STREAM_SIGNATURE = bytes.fromhex("0f 0e ff fe 12 34 56 78")
_STREAM_HEADER = Struct("<8sII")
_CHUNK_HEADER = Struct("<II4s")


def _decode_lzrw1(payload: bytes, expected: int) -> bytearray:
    out = bytearray()
    pos = 0
    while len(out) < expected:
        if pos + 2 > len(payload):
            raise GdbFormatError("Truncated LZRW1 control word")
        flags = payload[pos] | (payload[pos + 1] << 8)
        pos += 2
        for bit in range(16):
            if len(out) == expected:
                break
            if flags & (1 << bit):
                if pos + 2 > len(payload):
                    raise GdbFormatError("Truncated LZRW1 back-reference")
                first, second = payload[pos], payload[pos + 1]
                pos += 2
                length = (first & 0x0F) + 1
                distance = ((first & 0xF0) << 4) | second
                if not 1 <= distance <= len(out):
                    raise GdbFormatError(f"Invalid LZRW1 distance {distance}")
                if length > expected - len(out):
                    raise GdbFormatError("LZRW1 back-reference exceeds chunk output size")
                start = len(out) - distance
                if distance >= length:
                    out.extend(out[start:start + length])
                else:
                    pattern = out[start:]
                    repeats, tail = divmod(length, distance)
                    out.extend(pattern * repeats + pattern[:tail])
            else:
                if pos == len(payload):
                    raise GdbFormatError("Truncated LZRW1 literal")
                out.append(payload[pos])
                pos += 1
    if pos != len(payload):
        raise GdbFormatError("Unused bytes at end of LZRW1 chunk")
    return out


def validate_stream_header(stream: bytes) -> None:
    if len(stream) < _STREAM_HEADER.size:
        raise GdbFormatError("Truncated compression stream header")
    signature, version, reserved = _STREAM_HEADER.unpack_from(stream)
    if signature != STREAM_SIGNATURE:
        raise UnsupportedGdbFeatureError(f"Unknown stream_sig {signature.hex(' ')}")
    if version != 1:
        raise UnsupportedGdbFeatureError(f"Compression stream version {version}")
    if reserved != 0:
        raise UnsupportedGdbFeatureError(f"Compression stream reserved field {reserved:#x}")


def decode_stream(stream: bytes, expected: int) -> bytes:
    """Return exactly the declared output size, consuming the entire stream."""
    validate_stream_header(stream)
    pos = _STREAM_HEADER.size
    out = bytearray()
    while pos < len(stream):
        if len(stream) - pos < _CHUNK_HEADER.size:
            raise GdbFormatError("Truncated compression chunk header")
        unpacked, total, magic = _CHUNK_HEADER.unpack_from(stream, pos)
        if not _CHUNK_HEADER.size <= total <= len(stream) - pos:
            raise GdbFormatError(f"Invalid compression chunk size {total}")
        if unpacked > expected - len(out):
            raise GdbFormatError("Compression chunks exceed declared uncompressed size")
        payload = stream[pos + _CHUNK_HEADER.size : pos + total]
        if magic == RAW:
            if len(payload) != unpacked:
                raise GdbFormatError("RAW payload size differs from declared output size")
            out.extend(payload)
        elif magic == LZRW1:
            out.extend(_decode_lzrw1(payload, unpacked))
        else:
            raise UnsupportedGdbFeatureError(f"Unknown codec_magic {magic.hex(' ')}")
        pos += total
    if len(out) != expected:
        raise GdbFormatError(
            f"Decoded {len(out)} bytes, expected {expected}"
        )
    return bytes(out)

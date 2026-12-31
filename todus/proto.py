"""Minimal protobuf encoding/decoding (varint + length-delimited)."""
from __future__ import annotations


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _tag(field: int, wire: int) -> bytes:
    return _varint((field << 3) | wire)


def pb_string(field: int, value: str) -> bytes:
    b = value.encode('utf-8')
    return _tag(field, 2) + _varint(len(b)) + b


def pb_bytes(field: int, value: bytes) -> bytes:
    return _tag(field, 2) + _varint(len(value)) + value


def pb_uint(field: int, value: int) -> bytes:
    return _tag(field, 0) + _varint(value)


def pb_bool(field: int, value: bool) -> bytes:
    return _tag(field, 0) + _varint(1 if value else 0)


def _read_varint(data: bytes, pos: int):
    result = 0
    shift = 0
    while True:
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


def pb_decode(data: bytes):
    """Decode protobuf into a list of (field_number, wire_type, value).
    value is int for varint, bytes for length-delimited."""
    out = []
    pos = 0
    while pos < len(data):
        tag, pos = _read_varint(data, pos)
        field, wire = tag >> 3, tag & 7
        if wire == 0:
            value, pos = _read_varint(data, pos)
        elif wire == 2:
            ln, pos = _read_varint(data, pos)
            value = data[pos:pos + ln]
            pos += ln
        elif wire == 5:
            value = data[pos:pos + 4]
            pos += 4
        elif wire == 1:
            value = data[pos:pos + 8]
            pos += 8
        else:
            raise ValueError(f'unsupported wire type {wire}')
        out.append((field, wire, value))
    return out


def get_str(fields, num):
    for f, w, v in fields:
        if f == num and w == 2:
            return v.decode('utf-8')
    return None


def get_uint(fields, num):
    for f, w, v in fields:
        if f == num and w == 0:
            return v
    return None


def get_msg(fields, num):
    for f, w, v in fields:
        if f == num and w == 2:
            return v
    return None

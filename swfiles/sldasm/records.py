# SPDX-License-Identifier: LGPL-2.1-or-later
"""Low-level readers for the serialized object streams inside a SOLIDWORKS file.

Strings are MFC CString records (FF FE FF, length, UTF-16LE). Classes are
declared once per archive (FF FF, schema, length, ASCII name) and referred to
later by 0x8000|index tokens. We do not rebuild the full object graph; we read
the records whose layout is pinned down by test files, and keep every other
byte untouched.
"""

import math
import struct

STRING = b"\xff\xfe\xff"
CLASS = b"\xff\xff\x01\x00"


def u16(b, o):
    return struct.unpack_from("<H", b, o)[0] if 0 <= o and o + 2 <= len(b) else None


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0] if 0 <= o and o + 4 <= len(b) else None


def f64(b, o):
    if o < 0 or o + 8 > len(b):
        return None
    v = struct.unpack_from("<d", b, o)[0]
    return v if math.isfinite(v) else None


def finds(b, needle, start=0, stop=None):
    stop = len(b) if stop is None else stop
    i = b.find(needle, start, stop)
    while i >= 0:
        yield i
        i = b.find(needle, i + 1, stop)


def string_at(b, o):
    """(text, end) for a CString starting at ``o`` (the FF FE FF), else None."""
    if b[o:o + 3] != STRING or o + 4 > len(b):
        return None
    n, start = b[o + 3], o + 4
    if n == 0xFF:
        n = u16(b, o + 4)
        if n is None:
            return None
        start = o + 6
    end = start + 2 * n
    if end > len(b):
        return None
    try:
        return b[start:end].decode("utf-16-le"), end
    except UnicodeDecodeError:
        return None


def strings(b, start=0, stop=None):
    """Every printable CString in b[start:stop] as (offset, text, end)."""
    out = []
    for o in finds(b, STRING, start, stop):
        got = string_at(b, o)
        if got is None:
            continue
        text, end = got
        if stop is not None and end > stop:
            continue
        if text and text.isprintable():
            out.append((o, text, end))
    return out


def classes(b, start=0, stop=None):
    """Every class declaration in b[start:stop] as (offset, name)."""
    out = []
    for o in finds(b, CLASS, start, stop):
        n = u16(b, o + 4)
        if not n or n > 128 or o + 6 + n > len(b):
            continue
        raw = b[o + 6:o + 6 + n]
        if all(48 <= c <= 57 or 65 <= c <= 90 or 97 <= c <= 122 or c in (45, 95) for c in raw):
            out.append((o, raw.decode("ascii")))
    return out


def encode_string(text):
    raw = text.encode("utf-16-le")
    n = len(raw) // 2
    if n < 0xFF:
        return STRING + bytes([n]) + raw
    return STRING + b"\xff" + struct.pack("<H", n) + raw


def name_record(b, text, start=0, stop=None):
    """Offsets of ``text`` stored as an object name: a class token (>= 0x8000) then the CString."""
    needle = encode_string(text)
    out = []
    for o in finds(b, needle, start, stop):
        tok = u16(b, o - 2)
        if tok is not None and tok & 0x8000 and tok != 0xFFFF:
            out.append(o)
    return out


# A named dimension parameter ("D1"): name, then this header, then the f64 value.
_SCALAR = bytes.fromhex("0000000000000040ffffffff00000000fffeff000000")


def scalar_after_name(b, name_off):
    """(value_offset, value) of the dimension stored with the name at ``name_off``."""
    got = string_at(b, name_off)
    if got is None:
        return None
    _, end = got
    if b[end:end + len(_SCALAR)] != _SCALAR:
        return None
    at = end + len(_SCALAR)
    v = f64(b, at)
    return None if v is None else (at, v)

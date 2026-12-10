# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and repack the modern (2015+) SOLIDWORKS document container.

The container is a ZIP-like archive: local entries (rotated stream names,
raw DEFLATE payloads), a central directory and a footer. Stored offsets are
biased by 8 bytes. Repacking keeps every byte we do not change, so a file
with no edits comes back byte for byte.

Layout and the repack approach follow the project's 0.5.0 standalone
feature writer (native_trial/standalone-feature-writer.py).
"""

import itertools
import struct
import zlib

OFFSET_BIAS = 8
LOCAL_SIGNATURE = b"\x14\x00\x06\x00\x08\x00"
MAX_FILE = 512 * 1024 ** 2
MAX_STREAM = 256 * 1024 ** 2
MAX_STREAMS = 8192
TRAILER_SEARCH = 1024 ** 2


class ContainerError(ValueError):
    pass


class Stream:
    __slots__ = ("name", "local", "payload", "central", "crc", "packed_size", "size", "data")

    def __init__(self, name, local, payload, central, crc, packed_size, size, data):
        self.name, self.local, self.payload, self.central = name, local, payload, central
        self.crc, self.packed_size, self.size, self.data = crc, packed_size, size, data

    @property
    def end(self):
        return self.payload + self.packed_size


class Archive:
    """A parsed container. ``streams`` maps stream name -> Stream (inflated in .data)."""

    def __init__(self, raw, central, footer, streams):
        self.raw, self.central, self.footer, self.streams = raw, central, footer, streams

    def get(self, name, default=None):
        s = self.streams.get(name)
        if s is None:
            for k, v in self.streams.items():
                if k.endswith("/" + name):
                    s = v
                    break
        return s.data if s is not None else default

    def names(self):
        return list(self.streams)


def _name(raw, rotate):
    text = bytes(((b >> rotate) | (b << (8 - rotate))) & 255 for b in raw)
    if not text or any(b < 32 or b >= 127 for b in text):
        raise ContainerError("invalid stream name")
    return text.decode("ascii")


def _inflate(packed, size, crc, name):
    try:
        d = zlib.decompressobj(-15)
        body = d.decompress(packed, size + 1)
    except zlib.error as exc:
        raise ContainerError("bad DEFLATE data in %r" % name) from exc
    if len(body) != size:
        raise ContainerError("size mismatch in %r" % name)
    if zlib.crc32(body) & 0xFFFFFFFF != crc:
        raise ContainerError("CRC mismatch in %r" % name)
    return body


def _directories(raw):
    pos = max(0, len(raw) - TRAILER_SEARCH)
    while True:
        zero = raw.find(b"\x00" * 4, pos)
        if zero < 0:
            return
        pos = zero + 1
        footer = zero - 4
        if footer < 8 or footer + 22 > len(raw):
            continue
        count, total, size, stored, comment = struct.unpack_from("<HHIIH", raw, footer + 8)
        central = stored + OFFSET_BIAS
        if (count != total or not 1 <= count <= MAX_STREAMS or size < count * 46
                or central + size != footer or footer + 22 + comment > len(raw)):
            continue
        if raw[central + 6:central + 12] == LOCAL_SIGNATURE:
            yield central, footer, count


def _parse(raw, central, footer, count):
    rotate = raw[7] & 7
    marker = raw[central:central + 4]
    cursor, streams = central, {}
    for _ in range(count):
        if cursor + 46 > footer or raw[cursor:cursor + 4] != marker or raw[cursor + 6:cursor + 12] != LOCAL_SIGNATURE:
            raise ContainerError("invalid directory entry")
        crc, packed, size, nlen, xlen, clen = struct.unpack_from("<IIIHHH", raw, cursor + 16)
        nxt = cursor + 46 + nlen + xlen + clen
        if not nlen or nxt > footer:
            raise ContainerError("directory entry overruns")
        rawname = raw[cursor + 46:cursor + 46 + nlen]
        name = _name(rawname, rotate)
        local = struct.unpack_from("<I", raw, cursor + 42)[0] + OFFSET_BIAS
        if local + 30 + nlen + packed > central or raw[local + 4:local + 10] != LOCAL_SIGNATURE:
            raise ContainerError("bad local entry for %r" % name)
        lfields = struct.unpack_from("<IIIHH", raw, local + 14)
        if lfields[:4] != (crc, packed, size, nlen) or raw[local + 30:local + 30 + nlen] != rawname:
            raise ContainerError("local/central disagree for %r" % name)
        payload = local + 30 + nlen + lfields[4]
        if size > MAX_STREAM:
            raise ContainerError("stream too large: %r" % name)
        body = _inflate(raw[payload:payload + packed], size, crc, name) if packed else b""
        if name in streams:
            raise ContainerError("duplicate stream %r" % name)
        streams[name] = Stream(name, local, payload, cursor, crc, packed, size, body)
        cursor = nxt
    order = sorted(streams.values(), key=lambda s: s.local)
    for a, b in zip(order, order[1:]):
        if a.end > b.local:
            raise ContainerError("overlapping entries")
    return Archive(raw, central, footer, streams)


def parse(raw):
    if not 8 <= len(raw) <= MAX_FILE:
        raise ContainerError("not a SOLIDWORKS file (size)")
    found, last = [], None
    for central, footer, count in _directories(raw):
        try:
            found.append(_parse(raw, central, footer, count))
        except ContainerError as exc:
            last = exc
    if len(found) != 1:
        raise ContainerError("no single valid directory (%s)" % (last or "none found"))
    return found[0]


def read(path):
    with open(path, "rb") as fh:
        return parse(fh.read())


def _deflate(body, level=9, mem=8):
    c = zlib.compressobj(level, zlib.DEFLATED, -15, mem)
    return c.compress(body) + c.flush()


def repack(archive, replacements):
    """Bytes of ``archive`` with the named streams replaced (inflated bodies).

    Streams that are not replaced keep their exact packed bytes; all gaps
    between entries are kept. Offsets in the directory and footer are fixed up.
    The result is parsed again and every stream checked before it is returned.
    """
    missing = set(replacements) - set(archive.streams)
    if missing:
        raise ContainerError("streams not in the file: %s" % ", ".join(sorted(missing)))
    raw = archive.raw
    out = bytearray()
    cursor = 0
    meta = {}
    for s in sorted(archive.streams.values(), key=lambda e: e.local):
        out += raw[cursor:s.local]
        new_local = len(out)
        header = bytearray(raw[s.local:s.payload])
        if s.name in replacements and replacements[s.name] != s.data:
            body = replacements[s.name]
            packed = _deflate(body)
            fields = (zlib.crc32(body) & 0xFFFFFFFF, len(packed), len(body))
            struct.pack_into("<III", header, 14, *fields)
        else:
            packed = raw[s.payload:s.end]
            fields = (s.crc, s.packed_size, s.size)
        meta[s.name] = (new_local, fields)
        out += header
        out += packed
        cursor = s.end
    out += raw[cursor:archive.central]
    new_central = len(out)
    directory = bytearray(raw[archive.central:archive.footer])
    for s in archive.streams.values():
        at = s.central - archive.central
        local, fields = meta[s.name]
        struct.pack_into("<III", directory, at + 16, *fields)
        struct.pack_into("<I", directory, at + 42, local - OFFSET_BIAS)
    out += directory
    footer = bytearray(raw[archive.footer:])
    struct.pack_into("<I", footer, 16, new_central - OFFSET_BIAS)
    out += footer
    result = bytes(out)
    check = parse(result)
    if set(check.streams) != set(archive.streams):
        raise ContainerError("stream list changed while repacking")
    for name, s in check.streams.items():
        want = replacements.get(name, archive.streams[name].data)
        if s.data != want:
            raise ContainerError("repacked stream %r does not read back" % name)
    return result


def _encode_name(text, rotate):
    return bytes(((b << rotate) | (b >> (8 - rotate))) & 255 for b in text.encode("ascii"))


def add_streams(raw, new):
    """Bytes of the container ``raw`` with streams added: ``new`` = {name: inflated body}.

    Each new entry copies the local header and directory entry of the existing stream it is placed before
    (entries stay in name order, as SOLIDWORKS writes them) with its own name, CRC and sizes. Every other byte
    is kept; offsets, the entry count and the directory size are fixed up. The result is parsed again and
    every stream checked before it is returned."""
    archive = parse(raw)
    if not new:
        return raw
    clash = set(new) & set(archive.streams)
    if clash:
        raise ContainerError("streams already in the file: %s" % ", ".join(sorted(clash)))
    for name in new:
        if not name or any(ord(ch) < 32 or ord(ch) >= 127 for ch in name):
            raise ContainerError("invalid stream name %r" % name)
    rotate = raw[7] & 7
    order = sorted(archive.streams.values(), key=lambda e: e.local)
    by_dir = sorted(archive.streams.values(), key=lambda e: e.central)

    def model_for(name):
        later = [s for s in order if s.name > name]
        return later[0] if later else order[-1]

    def entry_end(s):
        nlen, xlen, clen = struct.unpack_from("<HHH", raw, s.central + 28)
        return s.central + 46 + nlen + xlen + clen

    added = {}                     # name -> (model stream, packed, crc)
    for name, body in new.items():
        packed = _deflate(body)
        added[name] = (model_for(name), packed, zlib.crc32(body) & 0xFFFFFFFF, len(body))

    def local_entry(name):
        m, packed, crc, size = added[name]
        head = bytearray(raw[m.local:m.local + 30])
        enc = _encode_name(name, rotate)
        struct.pack_into("<III", head, 14, crc, len(packed), size)
        struct.pack_into("<HH", head, 26, len(enc), 0)
        return bytes(head) + enc, packed

    out = bytearray()
    cursor = 0
    locals_new = {}
    pending = sorted(added)
    for s in order:
        out += raw[cursor:s.local]
        while pending and model_for(pending[0]) is s and pending[0] < s.name:
            head, packed = local_entry(pending[0])
            locals_new[pending[0]] = len(out)
            out += head + packed
            pending.pop(0)
        locals_new[s.name] = len(out)
        out += raw[s.local:s.end]
        cursor = s.end
    for name in pending:           # names after every existing one
        head, packed = local_entry(name)
        locals_new[name] = len(out)
        out += head + packed
    out += raw[cursor:archive.central]
    new_central = len(out)
    directory = bytearray()
    dpend = sorted(added)
    for s in by_dir:
        while dpend and model_for(dpend[0]) is s and dpend[0] < s.name:
            name = dpend.pop(0)
            m, packed, crc, size = added[name]
            ent = bytearray(raw[m.central:m.central + 46])
            enc = _encode_name(name, rotate)
            struct.pack_into("<III", ent, 16, crc, len(packed), size)
            struct.pack_into("<HHH", ent, 28, len(enc), 0, 0)
            struct.pack_into("<I", ent, 42, locals_new[name] - OFFSET_BIAS)
            directory += ent + enc
        ent = bytearray(raw[s.central:entry_end(s)])
        struct.pack_into("<I", ent, 42, locals_new[s.name] - OFFSET_BIAS)
        directory += ent
    for name in dpend:
        m, packed, crc, size = added[name]
        ent = bytearray(raw[m.central:m.central + 46])
        enc = _encode_name(name, rotate)
        struct.pack_into("<III", ent, 16, crc, len(packed), size)
        struct.pack_into("<HHH", ent, 28, len(enc), 0, 0)
        struct.pack_into("<I", ent, 42, locals_new[name] - OFFSET_BIAS)
        directory += ent + enc
    out += directory
    out += raw[max(entry_end(s) for s in by_dir):archive.footer]     # any gap before the footer, kept
    footer = bytearray(raw[archive.footer:])
    count = len(archive.streams) + len(added)
    struct.pack_into("<HHII", footer, 8, count, count, len(out) - new_central, new_central - OFFSET_BIAS)
    out += footer
    result = bytes(out)
    check = parse(result)
    want = {k: v.data for k, v in archive.streams.items()}
    want.update(new)
    if set(check.streams) != set(want):
        raise ContainerError("stream list wrong after adding")
    for name, s in check.streams.items():
        if s.data != want[name]:
            raise ContainerError("stream %r does not read back" % name)
    return result

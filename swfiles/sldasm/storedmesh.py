# SPDX-License-Identifier: LGPL-2.1-or-later
"""How an assembly file last drew its parts: the triangles of every part, read from the .SLDASM alone.

Two places, the same numbers in both. A face is

    u32 4, 8, 2, k        then k u32: the length of each triangle strip
    u32 12, 100, 2, n     then n points, 3 float32 each, in metres, in the part's own coordinates; n = the sum of the lengths
    (the normals, the edges and the exact outline follow; not needed here)

Contents/DisplayLists (2022 and older, and files saved by them): a record per component, "part-1@assembly" or
"sub-1@assembly/part-2@sub", with its configuration and the path of its file. The faces come behind the first component of a part;
later ones of the same file and configuration have none.
FaceTessellations/Directory and its numbered streams (newer): an entry per component, "part-1@assembly", u32, 16 bytes, the mesh's
own 8 bytes, the name of the stream, its place there. Where the 8 bytes before its own are not zero they name the mesh of another component,
which this one shares. In the stream a mesh begins with u32, its 8 bytes and the number of faces of the first body.
"""
import struct

STRIPS = struct.pack("<3I", 4, 8, 2)
POINTS = struct.pack("<3I", 12, 100, 2)
ONE = struct.pack("<d", 1.0)
MM = 1000.0


def _strings(data, start=0, end=None):
    """(offset, end, text) of the wide strings (ff fe ff, length, UTF-16)."""
    end = len(data) if end is None else end
    at = start
    while True:
        at = data.find(b"\xff\xfe\xff", at, end)
        if at < 0 or at + 4 > end:
            return
        n, first = data[at + 3], at + 4
        if n == 255:
            if first + 2 > end:
                return
            n, first = struct.unpack_from("<H", data, first)[0], first + 2
        raw = data[first:first + 2 * n]
        try:
            text = raw.decode("utf-16-le")
        except UnicodeDecodeError:
            text = None
        if text is None or len(raw) != 2 * n or any(ord(c) < 32 for c in text):
            at += 1
            continue
        yield at, first + 2 * n, text
        at = first + 2 * n


def faces(data, start=0, end=None):
    """(offset, [strip lengths], offset of the points, number of points) of each face between start and end."""
    end = len(data) if end is None else end
    at = start
    while True:
        at = data.find(STRIPS, at, end)
        if at < 0 or at + 16 > end:
            return
        k, = struct.unpack_from("<I", data, at + 12)
        head = at + 16 + 4 * k
        if 0 < k and head + 16 <= end and data[head:head + 12] == POINTS:
            lengths = struct.unpack_from("<%dI" % k, data, at + 16)
            n, = struct.unpack_from("<I", data, head + 12)
            if n == sum(lengths) and min(lengths) >= 3 and head + 16 + 12 * n <= end:
                yield at, lengths, head + 16, n
                at = head + 16 + 12 * n
                continue
        at += 4


def triangles(data, start, end):
    """Per face: a list of triangles, each three (x, y, z) in mm."""
    out = []
    for _at, lengths, first, n in faces(data, start, end):
        flat = struct.unpack_from("<%df" % (3 * n), data, first)
        if not all(abs(v) < 1e4 for v in flat):         # no number, or a part of 10 km
            raise ValueError("a point of the stored picture is out of range")
        pts = [(flat[3 * i] * MM, flat[3 * i + 1] * MM, flat[3 * i + 2] * MM) for i in range(n)]
        face, i = [], 0
        for length in lengths:
            for j in range(i, i + length - 2):
                a, b, c = pts[j], pts[j + 1], pts[j + 2]
                if a != b and b != c and a != c:
                    face.append((a, b, c) if (j - i) % 2 == 0 else (b, a, c))
            i += length
        out.append(face)
    return out


def _plain(name):
    """"sub-1@assembly/part-2@sub" -> ("sub-1", "part-2")."""
    return tuple(piece.rpartition("@")[0] or piece for piece in name.split("/"))


def _colour(data, start, end):
    """The part's colour, (r, g, b) from 0 to 1. Visual properties are: r, g, b, 0, two u32, the texture's name (mostly empty), the
    material's name ("Steel" when none was chosen), then doubles that begin with 1.0. The part's own come last, after those of
    single features."""
    out, before = None, None
    for at, stop, text in _strings(data, start, end):
        if text and before is not None and before[1] == at and data[stop:stop + 8] == ONE:
            rgb = before[0] - 12
            if rgb >= start and data[rgb + 3] == 0:
                out = tuple(v / 255.0 for v in data[rgb:rgb + 3])
        before = at, stop
    return out


class Picture:
    """One part: the stream, where its faces begin and end, how many the first body has (0: not told), its colour."""

    def __init__(self, data, start, end, count, colour):
        self.data, self.start, self.end, self.count, self.colour = data, start, end, count, colour

    def faces(self):
        """A list of triangles per face, or None when the file says there are more faces than were found."""
        got = triangles(self.data, self.start, self.end)
        return got if got and len(got) >= self.count else None


def _records(data):
    """{name: ((file, configuration), start, end)} of Contents/DisplayLists."""
    rows = [(at, end, text) for at, end, text in _strings(data) if "@" in text and text.partition("@")[0][-1:].isdigit()]
    out = {}
    for (_at, end, text), stop in zip(rows, [row[0] for row in rows[1:]] + [len(data)]):
        near = [t for _a, _e, t in _strings(data, end, min(stop, end + 4000))]
        file = next((t for t in near if t.lower().endswith(".sldprt")), None)
        if file is not None:
            out.setdefault(_plain(text), ((file.replace("/", "\\").rpartition("\\")[2].lower(), near[0]), end, stop))
    return out


def _from_tessellations(archive, directory):
    """{name: (stream, start, end, faces of the first body)}"""
    entries, hashes = {}, {}
    for _at, end, text in _strings(directory):
        if "@" not in text or end + 28 > len(directory):
            continue
        shared, own = directory[end + 12:end + 20], directory[end + 20:end + 28]
        stream = next((t for a, _e, t in _strings(directory, end + 28, end + 300) if a == end + 28), None)
        entries[_plain(text)] = shared if any(shared) else own
        if stream:
            hashes[own] = stream
    places = {}
    for stream in set(hashes.values()):
        data = archive.get("FaceTessellations/" + stream) or b""
        begins = sorted((data.find(h), h) for h, s in hashes.items() if s == stream and data.find(h) >= 0)
        for (at, h), stop in zip(begins, [b[0] for b in begins[1:]] + [len(data)]):
            if at + 12 <= len(data):
                places[h] = (data, at + 12, stop, struct.unpack_from("<I", data, at + 8)[0])
    return {name: places[h] for name, h in entries.items() if h in places}


def read(archive):
    """{("part-1",) or ("sub-1", "part-2"): Picture} of a parsed .SLDASM (container.parse)."""
    lists = archive.get("Contents/DisplayLists") or b""
    directory = archive.get("FaceTessellations/Directory")
    records = _records(lists)
    places = _from_tessellations(archive, directory) if directory else {}
    first, colours = {}, {}
    for source, start, end in records.values():
        if source not in colours or colours[source] is None:
            colours[source] = _colour(lists, start, end)
        if source not in first and next(faces(lists, start, end), None) is not None:
            first[source] = (lists, start, end, 0)
    out = {}
    for name in list(records) + [n for n in places if n not in records]:
        source = records[name][0] if name in records else None
        place = places.get(name) or first.get(source)
        if place is not None:
            out[name] = Picture(*place, colours.get(source))
    return out

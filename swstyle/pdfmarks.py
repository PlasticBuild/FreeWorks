# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bookmarks in a PDF of a drawing: its sheets, and the views on each sheet, as SOLIDWORKS writes them.

Qt's PDF writer has no bookmarks. They are added at the end of the file it wrote, the way PDF lets a file be changed:
the old bytes stay, the new objects, the new catalog and a second cross-reference table follow."""
import re

MM = 72.0 / 25.4            # a PDF counts in points


class Unknown(ValueError):
    """The file is not built the way Qt's writer builds it."""


def _text(title):
    """A title as a PDF text string."""
    return b"<" + (b"\xfe\xff" + title.encode("utf-16-be", "replace")).hex().encode("ascii") + b">"


def _offsets(data):
    """{object number: where it starts} of the file's one cross-reference table, and its trailer."""
    end = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", data)
    start = int(end.group(1)) if end else -1
    if not end or data[start:start + 4] != b"xref":
        raise Unknown("no cross-reference table")
    out, at = {}, start + 4
    section = re.compile(rb"\s*(\d+)\s+(\d+)[ \r]*\n")
    row = re.compile(rb"(\d{10}) (\d{5}) ([nf])[ \r]?\n?")
    while True:
        head = section.match(data, at)
        if not head:
            break
        at = head.end()
        for i in range(int(head.group(2))):
            m = row.match(data, at)
            if not m:
                raise Unknown("a broken cross-reference table")
            if m.group(3) == b"n":
                out[int(head.group(1)) + i] = int(m.group(1))
            at = m.end()
    trailer = re.compile(rb"\s*trailer\s*<<(.*?)>>\s*startxref", re.S).match(data, at)
    if not trailer or b"/Prev" in trailer.group(1) or b"/Encrypt" in trailer.group(1):
        raise Unknown("not a file with one plain trailer")
    return out, trailer.group(1), start


def _dictionary(data, offsets, number):
    """What object number holds between << and >>. Only for objects without a stream."""
    m = re.compile(rb"\s*%d 0 obj\s*<<(.*?)>>\s*endobj" % number, re.S).match(data, offsets.get(number, len(data)))
    if not m or b"stream" in m.group(1):
        raise Unknown("object %d" % number)
    return m.group(1)


def _ref(key, text):
    m = re.search(rb"/%s\s+(\d+)\s+0\s+R" % key, text)
    if not m:
        raise Unknown(key.decode())
    return int(m.group(1))


def _pages(data, offsets, node, depth=0):
    """The object numbers of the pages, first to last."""
    text = _dictionary(data, offsets, node)
    kids = re.search(rb"/Kids\s*\[([^\]]*)\]", text)
    if not kids:
        return [node]
    if depth > 8:
        raise Unknown("a page tree without an end")
    return [p for k in re.findall(rb"(\d+)\s+0\s+R", kids.group(1)) for p in _pages(data, offsets, int(k), depth + 1)]


def with_marks(data, marks):
    """data, a PDF as Qt writes it, with bookmarks. marks: [(title, page from 0, box or None, marks below it)].
    box: (left, bottom, right, top) in mm on the page, what the bookmark shows; None: the whole page."""
    offsets, trailer, before = _offsets(data)
    root, size = _ref(b"Root", trailer), int(re.search(rb"/Size\s+(\d+)", trailer).group(1))
    catalog = _dictionary(data, offsets, root)
    if b"/Outlines" in catalog:
        raise Unknown("bookmarks already")
    pages = _pages(data, offsets, _ref(b"Pages", catalog))
    new = {}                # object number: its text
    count = [size]

    def number():
        count[0] += 1
        return count[0] - 1

    def level(rows, parent):
        """The numbers of the first and the last of rows; the sheets are open, so each row counts."""
        rows = [r for r in rows if 0 <= r[1] < len(pages)]
        numbers = [number() for _r in rows]
        for i, (title, page, box, below) in enumerate(rows):
            text = b"/Title %s\n/Parent %d 0 R\n" % (_text(title), parent)
            if i:
                text += b"/Prev %d 0 R\n" % numbers[i - 1]
            if i + 1 < len(rows):
                text += b"/Next %d 0 R\n" % numbers[i + 1]
            first, last, many = level(below, numbers[i]) if below else (0, 0, 0)
            if many:
                text += b"/First %d 0 R\n/Last %d 0 R\n/Count %d\n" % (first, last, many)
            show = b"/Fit" if box is None else b"/FitR " + b" ".join(b"%.2f" % (v * MM) for v in box)
            new[numbers[i]] = text + b"/Dest [%d 0 R %s]\n" % (pages[page], show)
        return (numbers[0], numbers[-1], len(numbers)) if numbers else (0, 0, 0)

    top = number()
    first, last, many = level(marks, top)
    if not many:
        return data
    every = many + sum(len([b for b in m[3] if 0 <= b[1] < len(pages)]) for m in marks if 0 <= m[1] < len(pages))
    new[top] = b"/Type /Outlines\n/First %d 0 R\n/Last %d 0 R\n/Count %d\n" % (first, last, every)
    new[root] = catalog.rstrip() + b"\n/Outlines %d 0 R\n" % top
    out = bytearray(data if data.endswith(b"\n") else data + b"\n")
    where = {}
    for n in sorted(new):
        where[n] = len(out)
        out += b"%d 0 obj\n<<\n" % n + new[n].lstrip() + b">>\nendobj\n"
    table = len(out)
    out += b"xref\n0 1\n0000000000 65535 f \n"
    for n in sorted(new):
        out += b"%d 1\n%010d 00000 n \n" % (n, where[n])
    out += b"trailer\n<<" + re.sub(rb"/Size\s+\d+", b"/Size %d" % count[0], trailer).rstrip()
    out += b"\n/Prev %d\n>>\nstartxref\n%d\n%%%%EOF\n" % (before, table)
    return bytes(out)


def of_drawing(sheets):
    """The bookmarks of a drawing: each sheet with its shown views, by the names they have in the tree."""
    from . import drawdxfnotes, drawmenu
    out = []
    for n, page in enumerate(sheets):
        away, below = drawdxfnotes.hidden(page, layers=False), []
        for v in drawdxfnotes._tree(page):
            if not v.isDerivedFrom("TechDraw::DrawViewPart") or v.Name in away:
                continue
            box = drawmenu.view_box(v)
            if box is not None:
                edge = 0.1 * max(box[2] - box[0], box[3] - box[1], 10.0)
                box = (box[0] - edge, box[1] - edge, box[2] + edge, box[3] + edge)
            below.append((v.Label, n, box, ()))
        out.append((page.Label, n, None, below))
    return out


def add(path, marks):
    """The bookmarks at the end of the PDF at path. The file stays as it is when that fails."""
    with open(path, "rb") as f:
        data = f.read()
    more = with_marks(data, marks)[len(data):]
    with open(path, "r+b") as f:
        try:
            f.seek(len(data))
            f.write(more)
            f.flush()
        except OSError:
            f.truncate(len(data))
            raise

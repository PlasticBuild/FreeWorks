# SPDX-License-Identifier: LGPL-2.1-or-later
"""The colours of the faces in an IGES file.

FreeCAD's writer (26.3) turns the faces of cones, round pads and chamfered round parts into other surfaces while it
writes, and loses their colour on the way as soon as the file holds more than one body; and it takes the two ends of a
plain extrusion for one face. The faces themselves are in the file one by one, in the order of the bodies written, so
their colours are put in afterwards: the colour number of each trimmed surface (type 144) or B-Rep face (type 510), and
the colours it names (type 314).

Nothing is written unless the file holds just as many faces as the bodies do, and each one lies on the corners of the
body's face that has its place in the order."""
import os


_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


FACES = (144, 510)
HOLDERS = ("App::Part", "App::LinkGroup", "Assembly::AssemblyObject")
UNITS = {1: 25.4, 2: 1.0, 4: 304.8, 5: 1609344.0, 6: 1000.0, 7: 1e6, 8: 0.0254, 9: 0.001, 10: 10.0, 11: 0.0000254}
# the colours IGES has numbers for
NAMED = {(0, 0, 0): 1, (1, 0, 0): 2, (0, 1, 0): 3, (0, 0, 1): 4, (1, 1, 0): 5, (1, 0, 1): 6, (0, 1, 1): 7, (1, 1, 1): 8}
NEAR = 0.003            # two colours as near as this are one


def _num(text):
    return float(text.replace("D", "E").replace("d", "e") or 0)


def _fields(text, comma=",", end=";"):
    """The parameters of one record. A text in it ("5HM6;10") may hold the two separators."""
    out, i, n = [], 0, len(text)
    while i < n:
        j = i
        while j < n and text[j].isdigit():
            j += 1
        if j > i and j < n and text[j] == "H":
            size = int(text[i:j])
            out.append(text[j + 1:j + 1 + size])
            i = j + 1 + size
            while i < n and text[i] not in (comma, end):
                i += 1
        else:
            while j < n and text[j] not in (comma, end):
                j += 1
            out.append(text[i:j].strip())
            i = j
        if i >= n or text[i] == end:
            break
        i += 1
    return out


class _File:
    """The text of an IGES file, one entity at a time."""

    def __init__(self, path):
        with open(path, "rb") as f:
            self.lines = f.read().decode("latin-1").splitlines(True)
        self.rows = {k: [] for k in "SGDPT"}
        for i, line in enumerate(self.lines):
            if len(line) > 72 and line[72] in self.rows:
                self.rows[line[72]].append(i)
        head = "".join(self.lines[i][:72] for i in self.rows["G"])
        comma = ","
        if head[:2] == "1H":
            comma = head[2]
        head = _fields(head, comma, ";")
        self.unit = UNITS[int(head[13] or 1)] / (_num(head[12]) or 1.0)       # one length of the file in mm
        self.types = [int(self.lines[i][:8]) for i in self.rows["D"][::2]]
        self._read, self._moves = {}, {}

    def record(self, n):
        """The parameters of entity n (the number of its first line in the directory)."""
        got = self._read.get(n)
        if got is None:
            rows = self.rows["D"]
            first, count = int(self.lines[rows[n - 1]][8:16]), int(self.lines[rows[n]][24:32] or 1)
            got = _fields("".join(self.lines[i][:64] for i in self.rows["P"][first - 1:first - 1 + count]))
            self._read[n] = got
        return got

    def colour(self, n):
        """The colour of entity n as (red, green, blue) of 0 to 1, None when it has none."""
        c = int(self.lines[self.rows["D"][n]][16:24] or 0)
        if c >= 0:
            return next((rgb for rgb, k in NAMED.items() if k == c), None)
        return tuple(_num(x) / 100.0 for x in self.record(-c)[1:4])

    def move(self, n):
        """The matrix entity n is placed by (12 numbers), None when it lies where it says."""
        m = int(self.lines[self.rows["D"][n - 1]][48:56] or 0)
        if not m:
            return None
        if m not in self._moves:
            self._moves[m] = [_num(x) for x in self.record(m)[1:13]]
        return self._moves[m]

    def starts(self, n):
        """Where the curves of entity n start; [] when that is not said in a way known here."""
        kind, r = self.types[(n - 1) // 2], self.record(n)
        if kind == 144:
            loops = [int(x) for x in r[4:4 + 1 + int(r[3] or 0)] if x and int(x)]
            out = [p for k in loops for p in self.starts(k)]
        elif kind == 142:
            out = self.starts(int(r[4])) if int(r[4] or 0) else []
        elif kind == 102:
            out = [p for k in r[2:2 + int(r[1])] for p in self.starts(int(k))]
        elif kind == 110:
            out = [tuple(_num(x) for x in r[1:4])]
        elif kind == 100:
            out = [(_num(r[4]), _num(r[5]), _num(r[1]))]
        elif kind == 126:
            k, m = int(r[1]), int(r[2])
            at = 7 + (k + m + 2) + (k + 1)
            out = [tuple(_num(x) for x in r[at:at + 3])]
        elif kind == 510:
            out = [p for k in r[4:4 + int(r[2])] for p in self.starts(int(k))]
        elif kind == 508:
            out, at = [], 2
            for _ in range(int(r[1])):
                if r[at] == "0":            # an edge; 1 is a single corner
                    edges, k = self.record(int(r[at + 1])), 5 * (int(r[at + 2]) - 1) + 2
                    corners, j = self.record(int(edges[k + 1])), 3 * (int(edges[k + 2]) - 1) + 2
                    out.append(tuple(_num(x) for x in corners[j:j + 3]))
                at += 5 + 2 * int(r[at + 4] or 0)
        else:
            return []
        m = self.move(n)
        if m:
            out = [tuple(m[4 * i] * p[0] + m[4 * i + 1] * p[1] + m[4 * i + 2] * p[2] + m[4 * i + 3] for i in range(3))
                   for p in out]
        return out

    def paint(self, looks):
        """looks: {entity: (red, green, blue)}. Changes the directory and adds the colours that are missing."""
        known = {n: self.colour_of_record(n) for n in (2 * i + 1 for i, t in enumerate(self.types) if t == 314)}
        fresh, directory, params = [], len(self.rows["D"]), len(self.rows["P"])
        end = "\r\n" if self.lines[0].endswith("\r\n") else "\n"
        for n, rgb in looks.items():
            number = next((k for c, k in NAMED.items() if _same(c, rgb)), None)
            if number is None:
                at = next((k for k, c in known.items() if _same(c, rgb)), None)
                if at is None:
                    at = directory + 1
                    known[at] = rgb
                    fresh.append((at, rgb))
                    directory += 2
                number = -at
            row = self.rows["D"][n]
            line = self.lines[row]
            self.lines[row] = line[:16] + "%8d" % number + line[24:]
        if not fresh:
            return
        new_d, new_p = [], []
        for at, rgb in fresh:
            params += 1
            new_d.append("%8d%8d%8d%8d%8d%8d%8d%8d00000200D%7d%s" % (314, params, 0, 0, 0, 0, 0, 0, at, end))
            new_d.append("%8d%8d%8d%8d%8d%16s%8s%8dD%7d%s" % (314, 0, 0, 1, 0, "", "", 0, at + 1, end))
            text = "314,%s;" % ",".join("%.9g" % (100.0 * c) if c else "0." for c in rgb)
            new_p.append("%-64s%8dP%7d%s" % (text, at, params, end))
        last = self.rows["T"][0]
        counts = "S%7dG%7dD%7dP%7d" % (len(self.rows["S"]), len(self.rows["G"]), directory, params)
        self.lines[last] = "%-72sT%7d%s" % (counts, 1, end)
        i, j = self.rows["D"][-1] + 1, self.rows["P"][-1] + 1
        self.lines = self.lines[:i] + new_d + self.lines[i:j] + new_p + self.lines[j:]

    def colour_of_record(self, n):
        return tuple(_num(x) / 100.0 for x in self.record(n)[1:4])

    def save(self, path):
        spare = path + ".colors"
        try:
            with open(spare, "wb") as f:
                f.write("".join(self.lines).encode("latin-1"))
            os.replace(spare, path)
        finally:
            if os.path.exists(spare):
                os.remove(spare)


def _same(a, b):
    return all(abs(x - y) <= NEAR for x, y in zip(a, b))


def _faces(items, places):
    """[(corners, colour)] of every face of the objects written, in the order they are written in."""
    from . import saveas
    out = []
    for o, place in zip(items, places):
        holder = o.TypeId in HOLDERS
        if place is None:
            place = o.Placement if holder else None
        elif not holder:
            place = place.multiply(o.Placement.inverse())
        for _label, sh, src, look, _trail in saveas._shown_bodies([o]):
            looks, faces = (look,) if look is not None else tuple(src.ViewObject.ShapeAppearance), sh.Faces
            colours = [tuple(m.DiffuseColor[:3]) for m in looks] or [None]
            if len(colours) != len(faces):
                colours = colours[:1] * len(faces)
            for face, rgb in zip(faces, colours):
                pts = [v.Point if place is None else place.multVec(v.Point) for v in face.Vertexes]
                out.append((pts, rgb))
    return out


def _fits(f, n, corners, near):
    """True when each curve of face n starts at a corner; None when the file does not say where."""
    pts = f.starts(n)
    if not pts or not corners:
        return None
    return all(any(abs(p[0] * f.unit - c.x) < near and abs(p[1] * f.unit - c.y) < near and abs(p[2] * f.unit - c.z) < near
                   for c in corners) for p in pts)


def put(path, items, places=None):
    """Gives the faces in the file at path the colours of the objects written, places: where each one stands in the file,
    None where it stands in the document. Returns how many faces got another colour; 0 when nothing was wrong, or when
    the faces could not be told apart: the file stays as it is then."""
    try:
        if not any(getattr(o, "ViewObject", None) is not None for o in items):
            return 0
        f = _File(path)
        written = [2 * i + 1 for i, t in enumerate(f.types) if t in FACES]
        colours = [f.colour(n) for n in written]
        # a body written by itself keeps its colours apart (saveas._shares_faces); one in a component may not
        if None not in colours and not any(o.TypeId in HOLDERS or o.isDerivedFrom("App::Link") for o in items):
            return 0
        faces = _faces(items, places or [None] * len(items))
        if len(written) != len(faces):
            return 0
        wrong = {}
        for n, (_pts, rgb), has in zip(written, faces, colours):
            if rgb is not None and (has is None or not _same(has, rgb)):
                wrong[n] = rgb
        if not wrong:
            return 0
        reach = max((abs(x) for pts, _rgb in faces for p in pts for x in p), default=0.0)
        near = 0.002 + 1e-6 * reach
        said = [_fits(f, n, pts, near) for n, (pts, _rgb) in zip(written, faces)]
        if False in said or True not in said:
            _fw_log("igeslook.py:order", "%d of %d faces are not where they were expected" % (said.count(False), len(said)))
            return 0
        f.paint(wrong)
        f.save(path)
        return len(wrong)
    except Exception as err:
        _fw_log("igeslook.py:put", err)
        return 0


MOST = 200000           # pairs of a face and an entity to look at, when the reader changed the order


def _own(f, i, corners, written, colours, near, search):
    """The colour that the file has for face i of the document: of the entity with its place in the order, or of all that lie on
    its corners when these have one colour. None when that can't be told."""
    if _fits(f, written[i], corners, near):
        return colours[i]
    found = [colours[k] for k in range(len(written)) if _fits(f, written[k], corners, near)] if search else []
    return found[0] if found and None not in found and all(_same(found[0], c) for c in found) else None


def show(path, doc):
    """Gives the faces of doc, just read from the IGES file at path, the colours that the reader lost: FreeCAD's (26.3) leaves
    round faces gray as soon as the file holds more than one body. Only a face with a colour that is nowhere in the file gets
    another one. Returns how many did."""
    try:
        import FreeCAD as App
        shown = [o for o in doc.Objects if o.isDerivedFrom("Part::Feature") and o.Shape.Faces and o.ViewObject is not None]
        faces = [(o, k, face) for o in shown for k, face in enumerate(o.Shape.Faces)]
        f = _File(path)
        written = [2 * i + 1 for i, t in enumerate(f.types) if t in FACES]
        colours = [f.colour(n) for n in written]
        there = {c for c in colours if c is not None}
        if len(written) != len(faces) or not there:
            return 0
        looks = {o.Name: list(o.ViewObject.ShapeAppearance) for o in shown}
        looks = {o.Name: looks[o.Name] if len(looks[o.Name]) == len(o.Shape.Faces) else looks[o.Name][:1] * len(o.Shape.Faces)
                 for o in shown}
        lost = [i for i, (o, k, _face) in enumerate(faces)
                if not any(_same(looks[o.Name][k].DiffuseColor, c) for c in there)]
        changed = {}
        for i in lost:
            o, k, face = faces[i]
            corners = [v.Point for v in face.Vertexes]
            near = 0.002 + 1e-6 * max((abs(x) for p in corners for x in p), default=0.0)
            rgb = _own(f, i, corners, written, colours, near, len(lost) * len(written) <= MOST)
            if rgb is not None:
                old = looks[o.Name][k]
                looks[o.Name][k] = App.Material(
                    DiffuseColor=tuple(float(c) for c in rgb) + tuple(old.DiffuseColor[3:]), AmbientColor=old.AmbientColor,
                    SpecularColor=old.SpecularColor, EmissiveColor=old.EmissiveColor, Shininess=old.Shininess,
                    Transparency=old.Transparency)
                changed[o.Name] = changed.get(o.Name, 0) + 1
        for name in changed:
            doc.getObject(name).ViewObject.ShapeAppearance = looks[name]
        return sum(changed.values())
    except Exception as err:
        _fw_log("igeslook.py:show", err)
        return 0

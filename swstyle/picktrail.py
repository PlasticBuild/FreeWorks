# SPDX-License-Identifier: LGPL-2.1-or-later
"""What a picked edge or face IS, read from FreeCAD's element history (0.5.5, reliable edits).

SolidWorks keeps a fillet on its edge and a sketch on its face when an earlier feature changes, however far the
geometry moves, and reports the pick as missing only when that edge or face is really gone. FreeCAD's element names
hold the same knowledge, but not in a form that can be compared: the same pocket floor is

    #3f:1;:H-39c,F                  while the pocket is inside the plate
    #3f:1;:M;CUT;:H-39c:7,F         once the pocket runs out of the plate's side

so FreeCAD loses the pick, and looking for the nearest element instead can take another one. trail() reads a name
down to where the element was made and leaves out everything that only says "a later step cut it or passed it on":

    <sketch line g1 of sketch 39b> extruded by feature 39c, its end face

Two elements with the same trail are the same element, or pieces of it (an edge a cut went through). Ids in FreeCAD's
name table are read out, never compared, so a trail stays the same after save and reopen.

A trail is (piece text, group text): the group text also leaves out FreeCAD's running numbers (the 4th edge of a
face), which can change places when the face gets more edges. Texts are short digests.
"""

import re

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


_PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
SWITCH = "PickHistoryFollow"
_DEPTH = 400        # steps read down one name (a long part has one or two per feature)

_ID = re.compile(r"#([0-9a-f]+)(?::([0-9a-f]+))?")
_TAG = re.compile(r";:H(-?)([0-9a-f]*)(?::[0-9a-f]+)?(?:,([FEVW]))?")    # no number: the same as the tag before it
_STEP = re.compile(r";:([A-Z])([0-9]*)")
_COPY = re.compile(r";(_[0-9]+|D[0-9a-f]+)")
_CUT = re.compile(r";K-?[0-9a-f]+")
_CODE = re.compile(r";([A-Z]{2,4})(?![a-z0-9])")


def on():
    """Switch Mod/FreeWorks PickHistoryFollow (default on); env FW_PICK_HISTORY=0/1."""
    import os
    env = os.environ.get("FW_PICK_HISTORY")
    if env in ("0", "1"):
        return env == "1"
    try:
        return __import__("FreeCAD").ParamGet(_PARAMS).GetBool(SWITCH, True)
    except Exception:
        return True


class _Unread(Exception):
    """A name this module does not understand: no trail (the caller goes on without history)."""


def _digest(text):
    if len(text) <= 48:
        return text
    import hashlib
    short = "~" + hashlib.blake2b(text.encode("utf-8", "replace"), digest_size=12).hexdigest()
    if len(_long) > 200000:
        _long.clear()
    _long[short] = text
    return short


_long = {}      # what _digest made shorter -> as it was


def made_from(texts):
    """[[id of a feature, 0]] and [[id of a sketch, line]] of all that the elements with these trails are made from."""
    out, todo, seen = set(), list(texts), set()
    while todo:
        text = todo.pop()
        if text in seen:
            continue
        seen.add(text)
        text = _long.get(text, text)
        todo += _SHORTER.findall(text)
        for line, who, then in _FROM.findall(text):
            out.add((int(who, 16), int(line or 0)))
            if then:
                out.add((int(then, 16), 0))
    return sorted(list(x) for x in out if x[0])


def _balanced(text, i):
    """The end of the bracket that opens at text[i]."""
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "(":
            depth += 1
        elif text[j] == ")":
            depth -= 1
            if not depth:
                return j + 1
    raise _Unread("bracket")


def _split(text):
    """The names in a bracket: 'a;:H1,F|b;:H2,F' or 'a;:H1,F,b;:H2,F'."""
    out, depth, start = [], 0, 0
    for j, c in enumerate(text):
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif not depth and (c == "|" or (c == "," and not re.match(r",[FEVW](?=[;),|]|$)", text[j:]))):
            out.append(text[start:j])
            start = j + 1
    out.append(text[start:])
    return [x for x in out if x]


_LINE = re.compile(r"g[0-9]+;SKT$")
_INSIDE = (False, 0)        # the tag of a step inside the feature that numbered the element (";:H:7": no id)
_PLAIN = re.compile(r"(Face|Edge|Vertex)[0-9]+$")   # the 3rd face of a box: a shape whose elements have no names yet
_FROM = re.compile(r"(?:g([0-9]+);SKT)?@([0-9a-f]+)(?:\.([0-9a-f]+))?")   # a sketch line and the feature that made the step
# an end face of a boss, cut, revolve, loft or sweep (Trails.ends): line, sketch, which end, feature. A revolve's and a sweep's
# are named by all lines around them; a loft's far end is written in two ways
_END = re.compile((r"g([0-9]+);SKT@(~)/(?:(FAC)(?:@~/GSEW)?|FAC@~/(G[A-Z]+0)|GRVL(?:@~/URVL)+@~/(LRVL)(?:\([^()]*\))?"
                   r"|GPSH@~/(UPSH2?)@~/GSEW@~/LSEW(?:\([^()]*\))?(?:@~/LSEW)?)@(~)$").replace("~", "[^/{}()&]+"))
_SHORTER = re.compile(r"~[0-9a-f]{24}")             # _digest
# the steps before the last one of an end face made with draft, other lines around it -> its last step without draft
_ENDS = {((), True): "FAC", (("GXTR", "UXTR"), True): "GXTR0",
         (("UXTR",), False): "FAC", (("GXTR", "UXTR", "UXTR", "LMAK"), False): "GXTR0"}      # one round line


# a flat end of a revolve all the way round is named by a corner of the profile, else by its line: g2v2 or g3
_RING = re.compile(r"(g[0-9]+v[0-9]+);SKT(@[0-9a-f]*)/GRVL@([0-9a-f]+)/(?:LRVL@\3/)*LRVL@([0-9a-f]+)")


class Turned(object):
    """The names of the flat ends of a document's revolves, and of all that is made from them, in one way: by the line of
    the profile, whether the revolve goes all the way round or not."""

    def __init__(self, doc):
        self.doc = doc
        self._lines = {}
        self._known = {}

    def text(self, text):
        got = self._known.get(text)
        if got is None:
            full = _long.get(text, text)
            new = _RING.sub(self._by_line, _SHORTER.sub(lambda m: self.text(m.group(0)), full))
            got = self._known[text] = text if new == full else _digest(_in_brackets_sorted(new))
        return got

    def _by_line(self, m):
        corner, at, sketch, feature = m.groups()
        key = corner, sketch, feature
        if key not in self._lines:
            try:
                self._lines[key] = self._line(*key)
            except Exception as err:
                _fw_log("turned", err)
                self._lines[key] = None
        return m.group(0) if self._lines[key] is None else "%s;SKT%s/GRVL@%s" % (self._lines[key], at, feature)

    def _line(self, corner, sketch, feature):
        """The one line of the sketch that ends in this corner and is square to the axis."""
        import Part
        axis = self.doc.getObject(int(feature, 16)).Axis
        shape = self.doc.getObject(int(sketch, 16)).Shape
        at = shape.getElementName(corner + ";SKT")
        at = shape.getElement(at[0] if isinstance(at, (tuple, list)) else at)
        out = []
        for edge in shape.ancestorsOfType(at, Part.Edge):
            a, b = (v.Point for v in (edge.Vertexes[0], edge.Vertexes[-1]))
            if edge.Curve.TypeId == "Part::GeomLine" and abs((b - a).normalize().dot(axis)) < 1e-6:
                out.append(_mapped(shape, "Edge%d" % shape.findSubShape(edge)[1]))
        return out[0].partition(";")[0] if len(out) == 1 else None


def _in_brackets_sorted(text):
    """text with the names in each {a&b} and (a,b) in order again."""
    out, i = "", 0
    while i < len(text):
        if text[i] not in "{(":
            out += text[i]
            i += 1
            continue
        end, by, parts, depth, start = {"{": "}", "(": ")"}[text[i]], {"{": "&", "(": ","}[text[i]], [], 0, i + 1
        for j in range(i, len(text)):
            if text[j] in "{(":
                depth += 1
            elif text[j] in "})":
                depth -= 1
                if not depth:
                    break
            elif text[j] == by and depth == 1:
                parts.append(text[start:j])
                start = j + 1
        parts.append(text[start:j])
        out += text[i] + by.join(sorted(_in_brackets_sorted(x) for x in parts)) + end
        i = j + 1
    return out


def _own(merged):
    """The parsed names again, with steps of their own (the read ones are kept by table id)."""
    return [([[a, b, list(c), d] for a, b, c, d in steps], list(more)) for steps, more in merged]


class Reader(object):
    """Reads the names of one shape. Keep one only while the shape's name table does not change (one pass)."""

    def __init__(self, hasher, straight=True, copies=True, numbers=None, context=(), home=None):
        """straight: an extrusion with draft is read as the same extrusion without it (see _undraft).
        copies: with the number of the pattern copy; without it an element reads the same in every copy.
        numbers: picknumbers.Numbers when shapes without history were made again, else None.
        context: Numbers.context of the shape's feature.
        home: asmhome.Home, to read a configuration's copy of a part in the part's own ids (mates only)."""
        self.hasher = hasher
        self.numbers = numbers
        self.context = context
        self._givers = dict(context)
        self.home = home
        self.straight = straight
        self.copies = copies
        self.drafted = {}       # the names read that way -> made for both sides of the sketch
        self.ids = {}
        self.known = {}

    @staticmethod
    def _undraft(steps, kind, rel):
        """FreeCAD makes an extrusion with draft in another way and says so in its names (MAK for XTR); its end faces
        are named by the lines around them. Adding draft must not lose what was picked: the step's text as it is
        without draft, or None when this is no such step. An end face's own steps are put into steps."""
        if kind in "GU":
            return kind + "XTR"
        like = [[x[0] for x in st] for st in [steps] + [r[0] for r in rel]]
        if kind != "L" or not all(_LINE.match(x[0]) and x[1:] == like[0][1:] for x in like):
            return None
        end = _ENDS.get((tuple(like[0][1:]), bool(rel)))
        if end == "FAC":
            del steps[1:]
        elif end:
            steps[1:] = [["FAC", "", steps[1][2], ""]]
        return end

    # a parsed name: (steps, merged) - steps [[text, index, [tags], related]], merged [names merged into it]
    # (related is None in a step read without its draft)
    def _data(self, num, idx):
        if self.hasher is None:
            raise _Unread("no table")
        try:
            data = self.hasher.getID(int(num, 16)).Data
        except Exception:
            raise _Unread("id")
        return _indexed(data, idx)

    def _by_id(self, num, idx, depth):
        key = (num, idx)
        got = self.ids.get(key)
        if got is None:
            got = self.ids[key] = self._parse(self._data(num, idx), depth + 1)
        return got

    def _parse(self, name, depth=0):
        if depth > _DEPTH:
            raise _Unread("depth")
        steps, merged, i = [], [], 0
        if name.startswith("#"):
            m = _ID.match(name)
            s0, m0 = self._by_id(m.group(1), m.group(2), depth)
            steps = [[a, b, list(c), d] for a, b, c, d in s0]
            merged = _own(m0)
            i = m.end()
        elif name.startswith("("):
            j = _balanced(name, 0)
            inner = [self._text(self._parse(x, depth + 1), None) for x in _split(name[1:j - 1])]
            steps = [["(" + ",".join(sorted(x[0] for x in inner)) + ")", "", [], ""]]
            i = j
        else:
            j = name.find(";")
            j = len(name) if j < 0 else j
            steps = [[name[:j], "", [], ""]]
            i = j
        while i < len(name):
            m = _TAG.match(name, i)
            if m:
                if m.group(2):
                    tag = [(m.group(1) == "-", int(m.group(2), 16))]
                else:
                    tag = next(([(False, x[2][-1][1])] for x in reversed(steps) if x[2]),
                               [_INSIDE] if _PLAIN.match(steps[0][0]) else [])
                for st in [steps] + [x[0] for x in merged]:     # what follows is said of the faces merged into it too
                    st[-1][2] += tag
                i = m.end()
                continue
            m = _STEP.match(name, i)
            if m:
                kind, num = m.group(1), m.group(2)
                i = m.end()
                rel = []
                if name.startswith("(", i):
                    j = _balanced(name, i)
                    rel = [self._parse(x, depth + 1) for x in _split(name[i + 1:j - 1])]
                    i = j
                elif name.startswith("#", i):
                    r = _ID.match(name, i)
                    i = r.end()
                    data = self._data(r.group(1), r.group(2))
                    if data.startswith("(") and _balanced(data, 0) == len(data):
                        rel = [self._parse(x, depth + 1) for x in _split(data[1:-1])]
                    else:
                        rel = [self._parse(r.group(0), depth + 1)]
                c = _CODE.match(name, i)
                code = ""
                if c:
                    code, i = c.group(1), c.end()
                if code == "GFS" and len(steps) == 1 and not steps[0][2] and _PLAIN.match(steps[0][0]):
                    raise _Unread("contour")    # selected contours: every sketch line is "Edge1" there, told apart by a
                    #                             running number that changes with the sizes
                if kind == "M":         # cut, joined or passed on: still the same element
                    merged += _own(rel)
                    continue
                if rel and kind == "G" and code in ("CUT", "FUS", "CMN"):
                    # an edge where two faces meet: named by both, whichever FreeCAD writes first
                    both = [self._text((steps, merged), None)] + [self._text(r, None) for r in rel]
                    steps = [["X" + code + "{" + "&".join(sorted(set(x[0] for x in both))) + "}", num, [], ""]]
                    continue
                step = self._undraft(steps, kind, rel) if code == "MAK" and self.straight else None
                r = ",".join(sorted(self._text(x, None)[0] for x in rel)) if step is None else None
                steps.append([step or kind + code, "" if num == "0" else num, [], r])
                if num == "0":
                    steps[-1][0] += "0"
                continue
            m = _COPY.match(name, i)
            if m:
                if self.copies or len(steps) == 1 and self.numbers is not None and _PLAIN.match(steps[0][0]):
                    steps.append([m.group(1), "", [], ""])
                i = m.end()
                continue
            m = _CUT.match(name, i)
            if m:
                i = m.end()
                continue
            m = _CODE.match(name, i)
            if m:
                if m.group(1) == "SKT":
                    steps[-1][0] += ";SKT"
                elif m.group(1) == "SEW":       # sewtol: whichever feature sewed it, and whatever comes before that one
                    steps.append(["SEW", "", [(True, 0)], ""])
                else:
                    steps.append([m.group(1), "", [], ""])
                i = m.end()
                continue
            raise _Unread(name[i:i + 12])
        return steps, merged

    @staticmethod
    def _maker(tags, owner, sketch, plain=False):
        """The feature that made the step: the shape names a step by its input, then by the feature it became.
        plain: the element had no name before, so the input is the feature that made it (a box, not the cut after)."""
        if not tags:
            return str(owner) if owner is not None else ""
        neg, first = tags[0]
        if neg or plain:
            return "%x" % first
        for n, t in tags[1:]:
            if t != first:
                return "%x" % t if not sketch else "%x.%x" % (first, t)
        if owner is not None and owner != "%x" % first:
            return owner if not sketch else "%x.%s" % (first, owner)
        return "%x" % first

    def _at_home(self, who, plain):
        """The maker of a step by its ids in the part. One that is not known there has no history: its id can be another
        feature's in the part. Nor has a number of a shape without names, which is only good in its own document."""
        if self.home is None or not who:
            return who
        got = [x if x == "0" else self.home.ids.get(x) for x in who.split(".")]
        if None in got or (plain and who in self.home.loose):
            raise _Unread("home")
        return ".".join(got)

    @staticmethod
    def _inside(steps):
        """(what the feature that numbered the element did to it itself, see cutnames.inner, in how many steps)"""
        out = ""
        for n, (text, num, tags, rel) in enumerate(steps):
            if n:
                out = "?" if out or rel or rel is None else text + num
            if tags:
                return (out, n) if tags[0] == _INSIDE else ("", 0)
        return "", 0

    def _text(self, parsed, owner):
        """(piece text, group text, group text has running numbers left out)"""
        steps, _merged = parsed
        a, b, weak = [], [], False
        skip = 0
        inside, more = self._inside(steps) if _PLAIN.match(steps[0][0]) else ("", 0)
        if any(x[2] and x[2][0] == _INSIDE for x in steps):
            steps = [[x[0], x[1], [t for t in x[2] if t != _INSIDE], x[3]] for x in steps]
        for n, (text, num, tags, rel) in enumerate(steps):
            if skip:            # a copy number that belongs to the number before it
                skip -= 1
                continue
            own = owner if n == len(steps) - 1 else None
            plain = not n and _PLAIN.match(text) is not None
            who = self._maker(tags, own, text.endswith(";SKT"), plain)
            if plain and self.numbers is not None:
                # "Edge2;:G;OFS;:H4d": offset right away, the shape it is the 2nd edge of is said there
                of = who or next(("%x" % x[2][0][1] for x in steps if x[2]), "")
                first = of
                if self._givers:
                    of = self._givers.get(of, of)
                    who = self._givers.get(who, who)
                mark = steps[1][0] if len(steps) > 1 and _COPY.fullmatch(";" + steps[1][0]) else ""
                # (0.5.5) a marked number says all by itself, as in cutnames._numbered: "Edge12;D56d", where FreeCAD has two
                # elements with the number 12 and marks one of them with a number that is new at each rebuild
                said, skip = self.numbers.read(of, text, mark, self.copies, first, "" if mark else inside) if of else (None, 0)
                if said is not None and self.home is not None:
                    raise _Unread("home")
                if said is not None:        # what a cut without names made: that says all
                    skip = max(skip, more)
                    a.append(said)
                    b.append(said)
                    continue
                if mark and not self.copies:
                    skip = 1                # (kept by _parse for numbers.read)
                text = self.numbers.label(of, text) if of else text
            who = self._at_home(who, plain)
            r = "(" + rel + ")" if rel else ""
            b.append(text + r + "@" + who)
            a.append(text + num + r + "@" + who)
            weak = weak or bool(num)
        return _digest("/".join(a)), _digest("/".join(b)), weak

    def copied(self, name):
        """name has a pattern's copy number in it (or can't be read)."""
        try:
            return any(_COPY.match(";" + st[0]) for st in self._parse(name)[0])
        except Exception:
            return True

    def trail(self, name, owner=None):
        """(piece, group, weak, merged pieces) of a mapped element name, or None when it can't be read."""
        key = (name, owner)
        if key not in self.known:
            self.known[key] = self._trail(name, owner)
        return self.known[key]

    def _trail(self, name, owner):
        try:
            parsed = self._parse(name)
            steps = parsed[0]
            if any(x[3] is None for x in steps):
                self.drafted[name] = any(x[3] is None and y[0][0] == "D" for x, y in zip(steps, steps[1:]))
            piece, group, weak = self._text(parsed, owner)
            return piece, group, weak, tuple(self._text(m, owner)[0] for m in parsed[1])
        except _Unread:
            return None
        except RecursionError:
            return None
        except Exception as err:
            _fw_log("trail", err)
            return None


def _indexed(data, idx):
    """The table's text for "#174:9d" from the one it has for #174: 9d goes behind "Edge" as 157, behind "#1e3:" as it is.
    A saved file can also have it behind "#157" that needs none: FreeCAD took the digits of that id for a number. The
    same in a file of FreeCAD 1.1 for the end of a sketch line: "2" behind "g3v2"."""
    if idx is None:
        return data
    p = data.find(";")
    p = len(data) if p < 0 else p
    head, n = data[:p], str(int(idx, 16))
    if head.startswith("#"):
        n = idx if head.endswith(":") else "" if head[1:] == n else n if head == "#" else ":" + idx
    elif head[-1:].isdigit() and head.endswith(n):
        n = ""
    return head + n + data[p:]


def expand(hasher, name, depth=0):
    """name with every table id written out (for looking up FreeCAD's copy markers), or name when it can't be."""
    if hasher is None or "#" not in name or depth > 60:
        return name

    def one(m):
        data = hasher.getID(int(m.group(1), 16)).Data
        idx = m.group(2)
        return expand(hasher, _indexed(data, idx), depth + 1)
    try:
        return _ID.sub(one, name)
    except Exception as err:
        _fw_log("expand", err)
        return name


def _mapped(shape, sub):
    try:
        m = shape.getElementMappedName(sub)
    except Exception:
        return None
    if isinstance(m, (tuple, list)):
        m = m[0] if m else None
    return m if m and isinstance(m, str) and m != sub and ";" in m else None


def _owner_id(owner):
    try:
        return "%x" % owner.ID
    except Exception:
        return None


def _in_order(names):
    return sorted(names, key=lambda n: int(n.lstrip("EdgeFacVrtx")))


# "g3;SKT@35d.361" is the edge of line g3 where its extrusion starts, "g3;SKT@35d/GXTR@35d/UXTR@361" where it ends;
# "g1;SKT@35d/FAC@361" and "g1;SKT@35d/FAC@35d/GXTR0@361" are the two ends
_RIM = re.compile(r"([^/@]+;SKT)@([0-9a-f]+)(?:\.|(/GXTR@\2/UXTR@))([0-9a-f]+)$")
_NEAR = re.compile(r"[^/@]+;SKT@([0-9a-f]+)/FAC@([0-9a-f]+)$")
_FAR = re.compile(r"[^/@]+;SKT@([0-9a-f]+)/FAC@\1/GXTR0@([0-9a-f]+)$")


def _level(face):
    """face (a trail) was made one from several that lie level, and is named after its edges."""
    return re.search(r"/LRFI[0-9]*\(", _long.get(face, face)) is not None


class Trails(object):
    """The trails of one shape's elements, read when first asked for."""

    def __init__(self, owner, shape, readers=None, numbers=None, home=None):
        """readers: the readers of this pass, shared by its shapes (they have one name table and mostly the same names).
        numbers, home: see Reader."""
        self.shape = shape
        self.home = home
        self.numbers = numbers
        self.owner = _owner_id(owner)
        self.context = numbers.context(self.owner) if numbers is not None else ()
        try:
            hasher = shape.Hasher
        except Exception:
            hasher = None
        self._readers = [] if readers is None else readers
        self.reader = self._read_by(hasher, True)
        self.two_ways = None        # an extrusion with draft to both sides is in the shape (looked for when needed)
        self._one = {}
        self._all = {}
        self._near = {}
        self._rim = {}
        self._flat = None           # see turned

    def _read_by(self, hasher, straight, copies=True):
        r = next((r for r in self._readers if r.straight == straight and r.copies == copies
                  and r.numbers is self.numbers and r.context == self.context and r.home is self.home
                  and hasher is not None
                  and r.hasher is not None and r.hasher.isSame(hasher)), None)
        if r is None:
            r = Reader(hasher, straight, copies, self.numbers, self.context, self.home)
            self._readers.append(r)
        return r

    def name(self, sub):
        """The mapped name of sub, or the one it goes by when FreeCAD gave it none (cutnames)."""
        got = _mapped(self.shape, sub)
        if self.numbers is not None:
            got = self.numbers.cut_name(self.owner, sub, self.shape if got else None) or got
        return got

    def of(self, sub):
        if sub not in self._one:
            m = self.name(sub)
            self._one[sub] = self.reader.trail(m, self.owner) if m else None
            if self.two_ways is None and self.reader.drafted:
                self.two_ways = self._both_sides()
                if self.two_ways:
                    self.reader = self._read_by(self.reader.hasher, False)
                    self._one, self._all = {}, {}
                    return self.of(sub)
        return self._one[sub]

    def _both_sides(self):
        """An extrusion to both sides of its sketch is one block without draft and two with it: its names with draft
        do not say which side is which, so they are not read as the ones without."""
        seen = {}
        for i in range(1, self.shape.countElement("Face") + 1):
            m = self.name("Face%d" % i)
            t = self.reader.trail(m, self.owner) if m else None
            if t is None:
                continue
            how = self.reader.drafted.get(m)
            if how or seen.setdefault(t[0], how) != how:
                return True
        return False

    def _index(self, kind):
        got = self._all.get(kind)
        if got is None:
            pieces, groups, merged = {}, {}, {}
            reader = self.reader
            for i in range(1, self.shape.countElement(kind) + 1):
                sub = "%s%d" % (kind, i)
                t = self.of(sub)
                if t is None:
                    continue
                pieces.setdefault(t[0], []).append(sub)
                groups.setdefault(t[1], []).append(sub)
                for x in t[3]:
                    merged.setdefault(x, []).append(sub)
            if self.reader is not reader:
                return self._index(kind)        # read in the other way from here on (see of)
            got = self._all[kind] = (pieces, groups, merged)
        return got

    def read(self, kind):
        """All names of this kind are read (two_ways is known after it)."""
        self._index(kind)

    def readable(self, kind):
        """The shape's elements of this kind all have a history that was read (so one not found is gone)."""
        self._index(kind)
        n = self.shape.countElement(kind)
        return n > 0 and all(self._one.get("%s%d" % (kind, i)) is not None for i in range(1, n + 1))

    def pieces(self, kind, piece):
        """The elements that are piece, or what is left of it; else the ones it was merged into."""
        p, _g, m = self._index(kind)
        return list(p.get(piece) or m.get(piece) or [])

    def group(self, kind, group):
        return list(self._index(kind)[1].get(group) or [])

    def turned(self, turned):
        """A function that gives a trail as the same element is called in this shape, for one that a revolve's flat ends are
        in: they get other names when it goes all the way round, or no longer does. turned: Turned."""
        if self._flat is None:
            self._flat = {}
            for kind in ("Face", "Edge"):
                for texts in self._index(kind)[:2]:
                    self._flat.update((turned.text(x), x) for x in texts)

        def now(text):
            one = turned.text(text)
            return self._flat.get(one, text)
        return now

    def ends(self):
        """{an end of a feature: {the outline it was made from: (its name, its faces)}}. FreeCAD names the start and the
        end face of an extrusion, revolve, loft or sweep by one line of the outline (the first one)."""
        out = {}
        for piece, faces in self._index("Face")[0].items():
            m = _END.match(_long.get(piece, piece))
            if m:
                line, sketch, *which, feature = m.groups()
                out.setdefault((sketch, next(filter(None, which)), feature), {})[line] = piece, list(faces)
        return out

    def written_out(self, sub):
        """The names of sub and, for an edge, of the faces it lies between, with every table id written out."""
        subs = [sub] + (sorted(self._faces_at(sub)) if sub.startswith("Edge") else [])
        return [expand(self.reader.hasher, m) for m in (self.name(x) for x in subs) if m]

    def copied(self, sub):
        m = self.name(sub)
        return self.reader.copied(m) if m else True

    def in_copy(self, sub):
        """What sub is in its pattern copy, the same text in every copy (an edge: the two faces it lies between too),
        or None."""
        try:
            read = self._read_by(self.reader.hasher, self.reader.straight, False)
            out = []
            for n in [sub] + (sorted(self._faces_at(sub)) if sub.startswith("Edge") else []):
                m = self.name(n)
                t = read.trail(m, self.owner) if m else None
                if t is None:
                    return None
                out.append(t[1])
            return [out[0]] + sorted(set(out[1:]))
        except Exception as err:
            _fw_log("in_copy", err)
            return None

    def counted(self, kind, group):
        """FreeCAD tells the elements of this group apart by a running number only (1st, 2nd ... edge of a face)."""
        return len(set(self._one[n][0] for n in self.group(kind, group))) > 1

    def _faces_at(self, edge):
        """The faces edge lies between."""
        got = self._near.get(edge)
        if got is None:
            import Part
            sh = self.shape
            got = self._near[edge] = set(
                "Face%d" % sh.findSubShape(f)[1] for f in sh.ancestorsOfType(sh.getElement(edge), Part.Face))
        return got

    def _edges_of(self, face):
        got = self._rim.get(face)
        if got is None:
            sh = self.shape
            got = self._rim[face] = set("Edge%d" % sh.findSubShape(e)[1] for e in sh.getElement(face).Edges)
        return got

    def sides(self, edge):
        """The trails of the faces edge lies between, sorted, or None. FreeCAD's running numbers change places when a
        face gets or loses edges; the two faces an edge lies between say which one it is."""
        try:
            trails = [self.of(n) for n in self._faces_at(edge)]
            if not trails or any(t is None for t in trails):
                return None
            return sorted(set(t[0] for t in trails))
        except Exception as err:
            _fw_log("sides", err)
            return None

    def around(self, sub):
        """The trails of the faces at the ends of an edge, or beside a face, or None. They tell the pieces of one
        edge or face apart: the left one ends at the slot's left wall."""
        try:
            import Part
            sh = self.shape
            if sub.startswith("Face"):
                own = {sub}
                near = set().union(*[self._faces_at(e) for e in self._edges_of(sub)])
            else:
                own = self._faces_at(sub)
                near = set("Face%d" % sh.findSubShape(f)[1] for v in sh.getElement(sub).Vertexes
                           for f in sh.ancestorsOfType(v, Part.Face))
            trails = [self.of(n) for n in near - own]
            return None if any(t is None for t in trails) else set(t[0] for t in trails)
        except Exception as err:
            _fw_log("around", err)
            return None

    def beside(self, edge):
        """The edges between the same two faces as edge, itself with them."""
        return _in_order(set.intersection(*[self._edges_of(f) for f in self._faces_at(edge)]))

    def own_place(self, edge, piece, sides):
        """edge, which its own name says is piece (the edge a sketch line makes on an end of its boss or cut), lies between
        the two faces sides, when one of the two was, or is now, one face with others that lie level with it. FreeCAD
        names such a face after its edges, so its name says neither what it was made one from, nor what it is once
        they part. The other face is the same, and the edge has the face of its line and that end beside it before
        or now. An end goes by the first line of its outline: that line can be deleted."""
        m = _RIM.match(_long.get(piece, piece))
        now = self.sides(edge) if m else None
        if not now or len(now) != 2 or len(sides) != 2 or now == sides:
            return False
        line, sketch, far, feature = m.groups()
        wall = "%s@%s/GXTR@%s" % (line, sketch, feature)
        end = _FAR if far else _NEAR

        def natural(two):
            other = [x for x in two if x != wall]
            m = end.match(_long.get(other[0], other[0])) if len(other) == 1 else None
            return m is not None and m.groups() == (sketch, feature)

        same = set(now) & set(sides)
        was, is_now = [x for x in sides if x not in same], [x for x in now if x not in same]
        if len(same) != 1:
            return False
        if natural(now) and natural(sides):
            return True         # the first line of the outline was deleted: the same end goes by another line's name now
        return (natural(now) and _level(was[0])) or (natural(sides) and _level(is_now[0]))

    def there(self, sides):
        """Both faces (trails, as sides() gives them) are still in the shape, or a face they were merged into."""
        return len(sides) == 2 and all(self.pieces("Face", x) for x in sides)

    def lies_between(self, edge, sides):
        near = self._faces_at(edge)
        return len(near) == 2 and all(near & set(self.pieces("Face", x)) for x in sides)

    def between(self, sides):
        """The edges where the two faces meet. Not on a face made one with others: a boss that becomes flush with its
        plate has no edge there any more, and the plate's own edges beside it are other edges."""
        a, b = (set().union(*[self._edges_of(f) for f in self._index("Face")[0].get(x, []) if not self.of(f)[3]])
                for x in sides)
        return _in_order(x for x in a & b if len(self._faces_at(x)) == 2)

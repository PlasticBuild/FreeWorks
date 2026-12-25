# SPDX-License-Identifier: LGPL-2.1-or-later
"""Names of their own for the faces, edges and corners of every copy a pattern or Mirror makes.

FreeCAD gives the copies of a seed the seed's element names. In the part it then tells them apart by their order: the
first copy keeps the plain name, each other one gets a chance number that is new at every rebuild. So a Fillet on the
first copy of a Table Driven Pattern went to the second one, without a message, once the first row was deleted, and a
Fillet on any other copy was lost when the seed got another size, another place or another spacing.

Here each copy has a number that stays its own: (i, j) in a Linear, Circular or Curve Driven Pattern, the row in a table
(numbers), the point in a sketch, the place in a Fill Pattern. named() writes it into the names, the way FreeCAD's own
patterns do (";_2"). Hidden CopyRules 3 = names of their own.

A pattern from an older file gets them too (settling). Its first copy keeps the plain names then (hidden PlainCopy: its
number), because a mate in an assembly that is not open may be on them. No other copy gets them after that.
"""
import functools
import zlib

import FreeCAD as App

RULES = 3
FIRST = "first"     # PlainCopy until the first copy is made
KINDS = ("Vertexes", "Edges", "Faces")
NAMES = ("Vertex", "Edge", "Face")
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def fields(legacy=2):
    """The hidden settings. FullCopies: patterns._copies_full."""
    from .simplefeature import Field
    return [Field("CopyRules", "int", "", RULES, shown=lambda o: False, box="Options", legacy=legacy),
            Field("PlainCopy", "info", "", "", shown=lambda o: False, box="Options"),
            Field("FullCopies", "bool", "", True, shown=lambda o: False, box="Options", legacy=False)]


def on(obj):
    return int(getattr(obj, "CopyRules", 1)) >= RULES


def has_own(obj, key):
    """Whether obj's copy with the number key has names of its own. In a pattern from an older file one copy has not."""
    return on(obj) and getattr(obj, "PlainCopy", "") not in (FIRST, repr(key))


class Places(list):
    """The placements of the copies, each with its copy's number."""

    def __init__(self, placements, keys):
        super().__init__(placements)
        self.keys = list(keys)


def keyed(placements):
    """[(number, placement)]; without numbers of their own the copies are 2, 3, 4 (the seed is 1)."""
    keys = getattr(placements, "keys", None)
    return list(zip(keys if keys is not None else range(2, len(placements) + 2), placements))


def named(shape, obj, key, of=None):
    """shape, obj's copy with the number key, with that number in the names of its elements.
    of: what shape is the mirror image of (its elements stand in the same order). Its own names are used then: those
    that mirroring makes hold a number of FreeCAD's (#4a) that a saved file does not keep for the copy of a copy."""
    if not on(obj):
        return shape
    if getattr(obj, "PlainCopy", "") == FIRST:
        obj.PlainCopy = repr(key)
    if getattr(obj, "PlainCopy", "") == repr(key):
        return shape
    try:
        names = shape.ElementMap or {
            "%s%d" % (kind, i): "%s%d" % (kind, i) for kind, all_ in zip(NAMES, KINDS) for i in range(1, len(getattr(shape, all_)) + 1)}
        if of is not None and names and all(len(getattr(of, kind)) == len(getattr(shape, kind)) for kind in KINDS):
            names = of.ElementMap or names
        if names:
            mark = ";_%d" % zlib.crc32(repr(key).encode())
            own = {}
            for name, element in names.items():
                at = name.rfind(";:H")
                at = len(name) if at < 0 else at
                own[name[:at] + mark + name[at:]] = element
            shape.ElementMap = {}
            shape.ElementMap = own
    except Exception as _fw_err:
        _fw_log("copynames.py:named", _fw_err)
    return shape


def scaled(shape, factor):
    """shape scaled about its middle. Its elements keep their names (FreeCAD adds to them). With 1.0 too the names are
    written again: FreeCAD numbers names it is given in another way than its own, and all instances are to be alike."""
    names, shape = shape.ElementMap, shape.copy()
    if abs(factor - 1.0) > 1e-12:
        shape.scale(factor, shape.BoundBox.Center)      # keeps circles circles
    if names:
        shape.ElementMap = {}
        shape.ElementMap = names
    return shape


def _count(shape):
    return [len(getattr(shape, kind)) for kind in KINDS]


class SeedNames:
    """Instances to Vary builds the seed again with other dimensions. Such a copy gets the names that the seed has, as a
    plain copy does, so a pick on it stays when the dimensions change or stop to vary."""

    def __init__(self, plain, tool):
        """plain: tool, the seed's own shape, built again with nothing changed. Its elements are found there by place."""
        from .swaplinks import Twins
        self.count, self.own, self.names = _count(plain), {}, {}
        self.hasher, self.tag = tool.Hasher, tool.Tag       # FreeCAD writes both into the names of the part made with it
        twins, names = Twins(None, plain, tool), tool.ElementReverseMap
        elements = ["%s%d" % (kind, i) for kind, count in zip(NAMES, self.count) for i in range(1, count + 1)]
        found = {element: twins.find(element) for element in elements}
        there = {element: twin for element, twin in found.items() if twin}
        if there and self.count == _count(tool) and all(element == twin for element, twin in there.items()):
            found = {element: element for element in elements}      # a cut through all is not as long in both
        for element, twin in found.items():
            name = names.get(twin)
            if name:
                self.names[element] = [name] if isinstance(name, str) else list(name)
        self.own = {name: self.names[element] for name, element in plain.ElementMap.items() if element in self.names}

    def put(self, made):
        """made with the seed's names. The same steps made it as plain, so what has the same name in both, or without any
        names the same number, is the same face, edge or corner. (A full turn that becomes less has more faces.)"""
        try:
            own = made.ElementMap
            if self.names and (own or _count(made) == self.count):
                names = ({n: e for name, e in own.items() for n in self.own.get(name, [name])} if own else
                         {n: e for e, all_ in self.names.items() for n in all_})
                made.ElementMap = {}
                if self.hasher is not None:
                    made.Hasher = self.hasher
                made.Tag = self.tag
                made.ElementMap = names
        except Exception as _fw_err:
            _fw_log("copynames.py:SeedNames", _fw_err)
        return made


def numbers(obj, rows):
    """The numbers of a table's rows. A row keeps its number when other rows come, go or change places; a row whose
    values are typed over keeps it too (as many rows as before, the others as they were)."""
    if not on(obj) or "RowNumbers" not in obj.PropertiesList:
        return None
    rows = [" ".join("%.9g" % (v + 0.0) if v is not None else "*" for v in row) for row in rows]
    lines = [line.partition("\t") for line in obj.RowNumbers.split("\n") if "\t" in line]
    old = [(int(number), row) for number, _tab, row in lines if number.isdigit()]
    following = max([number for number, _row in old] + [int(row) for number, _tab, row in lines if number == "last"] + [0])
    left = {}
    for number, row in old:
        left.setdefault(row, []).append(number)
    out = [left[row].pop(0) if left.get(row) else None for row in rows]
    if len(rows) == len(old):
        free = {number for some in left.values() for number in some}
        out = [old[k][0] if number is None and old[k][0] in free else number for k, number in enumerate(out)]
    for k, number in enumerate(out):
        if number is None:
            following += 1
            out[k] = following
    text = "\n".join(["%d\t%s" % pair for pair in zip(out, rows)] + ["last\t%d" % following])
    if obj.RowNumbers != text:
        obj.RowNumbers = text
    return out


def _corners(shape):
    return {(round(v.X, 4) + 0.0, round(v.Y, 4) + 0.0, round(v.Z, 4) + 0.0) for v in shape.Vertexes}


def _first(obj, tool):
    """Where the first copy of the last rebuild is now: FIRST = still the first one, "" = it is gone and another one
    stands in its place in the order (with the plain names it would get its picks), None = not known."""
    was = obj.AddSubShape
    if tool is None or was.isNull() or not tool.Solids or not was.Solids:
        return None
    first, old = _corners(tool.Solids[0]), [_corners(solid) for solid in was.Solids]
    return FIRST if first == old[0] else "" if first in old[1:] else None


def settling(compute):
    """compute for a pattern or Mirror: one from an older file gets the names of its own as soon as it is known which
    copy has the plain ones. The picks on the other copies are found by their place then, as at every rebuild before."""
    @functools.wraps(compute)
    def computed(obj, base):
        result, tool = compute(obj, base)
        try:
            if isinstance(obj, App.DocumentObject) and getattr(obj, "CopyRules", 0) == RULES - 1:
                first = _first(obj, tool)
                if first is not None:
                    obj.PlainCopy, obj.CopyRules = first, RULES
                    result, tool = compute(obj, base)
        except Exception as _fw_err:
            _fw_log("copynames.py:settling", _fw_err)
        return result, tool
    return computed

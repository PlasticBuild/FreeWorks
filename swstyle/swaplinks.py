# SPDX-License-Identifier: LGPL-2.1-or-later
"""What is built on a feature stays on it when Edit turns it into a feature of another type.

FreeCAD's Linear Pattern cannot skip a copy, vary the copies or pattern the seed only, so Edit Feature with such an option
makes FreeWorks' own pattern in its place (patterns.replace_feature). The old feature is deleted, and FreeCAD then takes
it out of every link: a Mirror of the pattern had nothing to mirror, a sketch on a copy's face lost its plane and its
outside edges, a Fillet its edges, an Up To Surface its face, an equation its value.

Here each of these is handed to the new feature first. The new one is made with the old one's values, so the same copies
stand in the same places and each picked face, edge or corner is found there exactly. What the page changes comes after
that, and is a change like any other: a pick on a copy that is skipped is lost and marked.

The Fillet, Chamfer, Shell and Draft pages do the same with take_place(): two distances, a second wall thickness, a
parting line, a Chamfer for a Fillet. The shape is another one then, so each pick goes to the element in the same place,
else to the one that was made from the same face or edge of the part before.
"""
import io
import re
import zipfile
from xml.sax.saxutils import escape, unescape

import FreeCAD as App

OUTSIDE = "ExternalGeometry"
OWN_PROPS = ("Group", "Tip", "Origin", "BaseFeature", "_Body", "ExpressionEngine", OUTSIDE)
KINDS = ("Face", "Edge", "Vertex")
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _middle(kind, element):
    return element.Point if kind == "Vertex" else element.CenterOfMass


def _size(kind, element):
    return 0.0 if kind == "Vertex" else element.Area if kind == "Face" else element.Length


class Twins:
    """Finds the element of one shape in another one with the same geometry. changed: in one that is a little different."""

    def __init__(self, owner, old, new, changed=False):
        self.owner, self.old, self.new, self.places = owner, old, new, {}
        self.changed, self.boxes, self.signs = changed, {}, {}
        self.near = 1.0 if old.isNull() else max(old.BoundBox.DiagonalLength, 1.0) * 1e-7

    def _table(self, kind):
        if kind not in self.places:
            elements = {"Face": self.new.Faces, "Edge": self.new.Edges, "Vertex": self.new.Vertexes}[kind]
            self.places[kind] = [(_middle(kind, e), _size(kind, e), e) for e in elements]
        return self.places[kind]

    def find(self, name):
        """The name in new of the element that old calls name, or None."""
        kind = name.rstrip("0123456789")
        if kind not in KINDS or kind == name:
            return None
        try:
            element = self.old.getElement(name)
        except Exception:
            return None
        middle, size = _middle(kind, element), _size(kind, element)
        hits = [k for k, (m, s, _e) in enumerate(self._table(kind), 1)
                if (m - middle).Length < self.near and abs(s - size) <= 1e-6 * max(size, 1.0)]
        if len(hits) > 1:       # two halves of a round face have one middle, two seams one length
            box = element.BoundBox
            hits = [k for k in hits if _same_box(box, self.places[kind][k - 1][2].BoundBox, self.near)]
        if len(hits) == 1:
            return "%s%d" % (kind, hits[0])
        return self._close(name) if self.changed else None

    def _close(self, name):
        """The one in the same place, else the one made from the same face or edge of the part before, else the only one near
        it that was not there before; these two face about the same way."""
        from . import deletekeep, picksgeo
        there = deletekeep._found(self.old, name, self.new, self.boxes)
        sig = None if there or name.startswith("Vertex") else picksgeo.signature(self.old, name)
        if sig is None:
            return there
        root = _root(self.old, name)
        kin = [n for n in self._alike(self.new, sig) if _root(self.new, n) == root] if root is not None and \
            [n for n in self._alike(self.old, sig) if _root(self.old, n) == root] == [name] else []
        if len(kin) == 1:
            return kin[0]
        import Part
        point, reach = Part.Vertex(sig[1]), 0.1 * self.old.BoundBox.DiagonalLength
        near = [n for n, s in self._alike(self.new, sig).items() if abs(s[3] - sig[3]) < 0.6 * sig[3]
                and self.new.getElement(n).distToShape(point)[0] < reach
                and deletekeep._found(self.new, n, self.old, self.boxes) is None]
        return near[0] if len(near) == 1 else None

    def _alike(self, shape, sig):
        """{name: signature} of shape's faces or edges that face about the way of sig."""
        from . import picksgeo
        key = shape is self.old, sig[0]
        if key not in self.signs:
            names = ["%s%d" % (sig[0], k) for k in range(1, len(shape.Faces if sig[0] == "Face" else shape.Edges) + 1)]
            self.signs[key] = {n: picksgeo.signature(shape, n) for n in names}
        return {n: s for n, s in self.signs[key].items()
                if s is not None and (abs(s[2].dot(sig[2])) if sig[0] == "Edge" else s[2].dot(sig[2])) > 0.9}

    def renamed(self, name):
        """Whether the element that old calls name has another name inside new: FreeCAD would then not find it again."""
        found = self.find(name)
        return found is not None and self.old.getElementMappedName(name) != self.new.getElementMappedName(found)


def _root(shape, name):
    """(feature, element) of the part before that shape's element was made from, by its name; None when it has none."""
    try:
        tag, source = shape.getElementHistory(shape.getElementMappedName(name))[:2]
        return tag, source
    except Exception:
        return None


def _same_box(a, b, near):
    return all(abs(getattr(a, k) - getattr(b, k)) < 10 * near for k in ("XMin", "XMax", "YMin", "YMax", "ZMin", "ZMax"))


def _short(sub):
    """'Edge12' from 'Edge12', '?Edge12' or a mapped name ending in it."""
    return sub.rsplit(".", 1)[-1].lstrip("?") if isinstance(sub, str) else ""


def _element(sub):
    short = _short(sub)
    return short if short[-1:].isdigit() and short.rstrip("0123456789") in KINDS else ""


def _pairs(value):
    """(object, [elements]) of every pick in a link property's value; an object alone has no elements."""
    if isinstance(value, list):
        return [pair for v in value for pair in _pairs(v)]
    if isinstance(value, tuple) and len(value) == 2 and hasattr(value[0], "Name") and not hasattr(value[1], "Name"):
        return [(value[0], [value[1]] if isinstance(value[1], str) else list(value[1]))]
    return [(value, [])] if hasattr(value, "Name") else []


def _through(sub, old):
    """old is on the way that sub names from a body or a part, 'Body.LinearPattern.Face3'."""
    return isinstance(sub, str) and old.Name in sub.split(".")[:-1]


def _holder(owner, sub):
    """The object whose element sub names: owner, or the feature at the end of the way 'Pad.Face3' from a body or a part."""
    if not isinstance(sub, str) or "." not in sub or sub.startswith(";"):
        return owner
    try:
        return owner.getSubObjectList(sub)[-1].getLinkedObject(True)
    except Exception as _fw_err:
        _fw_log("swaplinks.py:_holder", _fw_err)
        return owner


def _twins(owner, sub, moves):
    """Where the element that sub names is looked up, or None when nothing is known about its feature."""
    return moves.get(_holder(owner, sub).Name) if _element(sub) else None


def _sub(sub, twins):
    """Its name in the new feature; the way to the feature stays. One that is not there, and one that was lost before,
    is written as a lost pick: its old number may be another element now."""
    if twins is None or not _element(sub):
        return sub
    way, dot, last = ("", "", _short(sub)) if sub.startswith(";") else sub.rpartition(".")
    return way + dot + ((None if last.startswith("?") else twins.find(_element(sub))) or "?" + _element(sub))


def _path(sub, old, moves):
    if not _through(sub, old):
        return sub
    steps = sub.split(".")
    return ".".join([moves[old.Name].owner.Name if s == old.Name else s for s in steps[:-1]] + [_sub(steps[-1], moves[old.Name])])


def _handed(value, old, moves):
    """A link property's value with the new features and names."""
    if isinstance(value, list):
        return [_handed(v, old, moves) for v in value]
    if isinstance(value, tuple) and len(value) == 2 and hasattr(value[0], "Name") and not hasattr(value[1], "Name"):
        owner, subs = value
        one = (lambda s: _path(s, old, moves) if _through(s, old) else _sub(s, _twins(owner, s, moves)))
        return (moves[old.Name].owner if owner == old else owner), (one(subs) if isinstance(subs, str) else [one(s) for s in subs])
    return moves[old.Name].owner if value == old else value


def _touched(value, old, moves):
    """The value names old, or an element that has another name now."""
    def renamed(owner, sub):
        twins = _twins(owner, sub, moves)
        return twins is not None and twins.renamed(_element(sub))
    return any(owner == old or any(_through(s, old) or renamed(owner, s) for s in subs) for owner, subs in _pairs(value))


# --------------------------------------------------------------------------- a sketch's outside edges
def _content(obj, prop):
    with zipfile.ZipFile(io.BytesIO(bytes(obj.dumpPropertyContent(prop)))) as z:
        return z.read("Persistence.xml").decode("utf-8")


def _put(obj, prop, xml):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Persistence.xml", xml)
    obj.restorePropertyContent(prop, bytearray(out.getvalue()))


def _quoted(text):
    return escape(text, {'"': "&quot;"})


def _outside(sketch, links, geometry, moves):
    """ExternalGeometry is read-only in Python, and adding an edge again would lose the relations on it. So its saved form
    is written over, with the key that the edge's geometry is kept under (object.name)."""

    def moved(match):
        nonlocal geometry
        tag = match.group(0)
        owner, sub = re.search(r'\bobj="([^"]*)"', tag), re.search(r'\bsub="([^"]*)"', tag)
        shadow = re.search(r'\bshadow="([^"]*)"', tag)
        twins = moves.get(unescape(owner.group(1))) if owner is not None and sub is not None else None
        if twins is None or "." in sub.group(1):
            return tag
        was = unescape((shadow or sub).group(1), {"&quot;": '"'})
        name = twins.find(_short(was))
        if name is None:
            return tag
        mapped = twins.new.getElementMappedName(name)
        mapped = mapped[0] if isinstance(mapped, (tuple, list)) else mapped
        key = was.rsplit(".", 1)[0] if "." in was else was
        if mapped and mapped != name:
            mapped = mapped if mapped.startswith(";") else ";" + mapped
            here, tail = mapped, ' sub="%s" shadow="%s.%s"' % (name, _quoted(mapped), name)
        else:
            here, tail = name, ' sub="%s"' % name
        geometry = geometry.replace('"%s.%s"' % (owner.group(1), _quoted(key)), '"%s.%s"' % (escape(twins.owner.Name), _quoted(here)))
        return '<Link obj="%s"%s/>' % (escape(twins.owner.Name), tail)

    links = re.sub(r"<Link\b[^>]*/>", moved, links)
    _put(sketch, "ExternalGeo", geometry)
    _put(sketch, OUTSIDE, links)


# --------------------------------------------------------------------------- equations
def _first_size(obj):
    """The property that holds the radius or the first distance of a Fillet or Chamfer, whatever its type calls it."""
    names = obj.PropertiesList
    if "Radius" in names and getattr(obj, "Symmetric", True):
        return "Radius"
    return next((n for n in ("Distance1", "Size") if n in names), None)


def _values(old, new):
    """{value of old: (value of new, how new's follows from it, how it is read from new)}; {} is the text or new's name.
    A FreeCAD pattern has a length or a spacing, FreeWorks' own the spacing only."""
    out = {"Suppressed": ("Suppressed", "{}", "{}.Suppressed")}
    if "Base" in old.PropertiesList and "Base" in new.PropertiesList:       # Fillet, Chamfer, Shell, Draft
        first = {_first_size(old): _first_size(new)}
        for name in old.PropertiesList:
            to = first.get(name) or (name if name in new.PropertiesList else None)
            unit = getattr(getattr(old, name, None), "Unit", None)
            if to in new.PropertiesList and unit is not None and unit == getattr(getattr(new, to), "Unit", None):
                out[name] = (to, "{}", "{}.%s" % to)
    if new.TypeId == old.TypeId or not hasattr(new, "SWStyleKind"):
        return out
    if old.TypeId == "PartDesign::LinearPattern":
        for n, two in (("1", ""), ("2", "2")):
            by_length = str(getattr(old, "Mode" + two, "Extent")) != "Spacing"
            out["Occurrences" + two] = ("Count" + n, "{}", "{}.Count" + n)
            out["Offset" + two] = ("Spacing" + n, None if by_length else "{}", "{}.Spacing" + n)
            out["Length" + two] = ("Spacing" + n, "({}) / max(Count%s - 1; 1)" % n if by_length else None,
                                   "({0}.Spacing%s * ({0}.Count%s - 1))" % (n, n))
    elif old.TypeId == "PartDesign::PolarPattern":
        out["Occurrences"] = ("Count1", "{}", "{}.Count1")
        out["Offset" if str(old.Mode) == "Spacing" else "Angle"] = ("Angle", "{}", "{}.Angle")
    return {a: row for a, row in out.items() if a in old.PropertiesList and row[0] in new.PropertiesList}


def _equations(old, new):
    """Equations that read a value of old read it from new, and those on old's own values go over to new."""
    values = _values(old, new)
    if not values:
        return
    read = re.compile(r"(?<![\w.>])(%s|<<%s>>)\.(%s)(?!\w)" % (re.escape(old.Name), re.escape(old.Label), "|".join(values)))

    def moved(text):     # the label comes over to new later, and FreeCAD then writes it into these texts itself
        return read.sub(lambda m: values[m.group(2)][2].format("<<%s>>" % new.Label if m.group(1).startswith("<<") else new.Name), text)

    texts, cells = [], []
    for obj in old.Document.Objects:
        texts += [(obj, path, moved(text)) for path, text in list(getattr(obj, "ExpressionEngine", None) or [])
                  if obj != old and moved(text) != text]
        if obj.TypeId == "Spreadsheet::Sheet":
            cells += [(obj, cell, moved(obj.getContents(cell))) for cell in obj.getUsedCells()
                      if obj.getContents(cell).startswith("=") and moved(obj.getContents(cell)) != obj.getContents(cell)]
    def put(write, *what):      # one that FreeCAD refuses must not cost the others
        try:
            write(*what)
        except Exception as _fw_err:
            _fw_log("swaplinks.py:%s" % (what,), _fw_err)

    # old stands on new: while something reads old, FreeCAD calls it a loop when new reads that same thing
    for obj, path, _text in texts:
        put(obj.setExpression, path, None)
    for sheet, cell, _text in cells:
        put(sheet.set, cell, "0")
    for path, text in old.ExpressionEngine:
        if path in values and values[path][1]:
            put(new.setExpression, values[path][0], values[path][1].format(moved(text)))
    for obj, path, text in texts:
        put(obj.setExpression, path, text)
    for sheet, cell, text in cells:
        put(sheet.set, cell, text)
    _columns(old, new, {a: row[0] for a, row in values.items() if row[1] == "{}"})


def _columns(old, new, names):
    """The columns of the configuration table are named after the feature and its value."""
    from . import configmanager, configs
    table = configmanager.table(old.Document)
    if table is None:
        return
    for was, now in names.items():
        a, b = ((configs.alias_of(old, configs.SUPPRESS), configs.alias_of(new, configs.SUPPRESS))
                if was == "Suppressed" else (configs._alias_for(old, was), configs._alias_for(new, now)))
        column = configs.column_of(table, a)
        if column is None or a == b:
            continue
        table.sheet.setAlias("%s1" % column, b)
        for obj in old.Document.Objects:
            for path, text in list(getattr(obj, "ExpressionEngine", None) or []):
                other = re.sub(r"(?<=\.)%s(?!\w)" % re.escape(a), b, text)
                if obj != old and other != text:
                    obj.setExpression(path, other)


# --------------------------------------------------------------------------- what is kept under the feature's name
def _records(old, new):
    """Its comment and description, the date it was made, its folder in the tree and its color."""
    for name in ("Comment", "CommentHtml", "CommentStatus"):
        if name in old.PropertiesList and name not in new.PropertiesList:
            new.addProperty(old.getTypeIdOfProperty(name), name, old.getGroupOfProperty(name), old.getDocumentationOfProperty(name))
            setattr(new, name, getattr(old, name))
    new.Label2 = old.Label2
    from . import appearance, featuredates, treefolders
    doc = old.Document
    meta = doc.Meta
    if featuredates.PREFIX + old.Name in meta:
        meta[featuredates.PREFIX + new.Name] = meta[featuredates.PREFIX + old.Name]
        doc.Meta = meta
    for obj in doc.Objects:
        if treefolders.is_folder(obj):
            if old.Name in obj.Items:
                obj.Items = [new.Name if n == old.Name else n for n in obj.Items]
            if obj.Before == old.Name:
                obj.Before = new.Name
        elif appearance.PROP in obj.PropertiesList:
            colors = dict(getattr(obj, appearance.PROP) or {})
            kept = {_color_key(k, old, new): v for k, v in colors.items()}
            if kept != colors:
                setattr(obj, appearance.PROP, kept)


def _color_key(key, old, new):
    steps = key.split(":")
    return ":".join(steps[:1] + [new.Name] + steps[2:]) if len(steps) > 1 and steps[1] == old.Name else key


class _Picks:
    """The links of one object that name old or an element of a feature after it, as they are before the change."""

    def __init__(self, obj, old, later):
        from . import dressheld
        self.obj, self.values, self.owners, self.outside = obj, {}, set(), None
        self.held = list(getattr(obj, dressheld.PROP, []) or [])    # the lost picks a Fillet is built without
        for prop in obj.PropertiesList:
            if (prop in OWN_PROPS and prop != OUTSIDE) or "Link" not in obj.getTypeIdOfProperty(prop):
                continue
            value = getattr(obj, prop, None)
            owners = {_holder(o, s).Name for o, subs in _pairs(value) for s in subs if _element(s)} & set(later)
            if owners or any(o == old or any(_through(s, old) for s in subs) for o, subs in _pairs(value)):
                self.values[prop] = value
                self.owners |= owners
        if self.values.pop(OUTSIDE, None) is not None:
            self.outside = _content(obj, OUTSIDE), _content(obj, "ExternalGeo"), obj.ExternalGeometry

    def hand_over(self, old, moves):
        from . import persistrefs
        if self.outside is not None and _touched(self.outside[2], old, moves):
            _outside(self.obj, self.outside[0], self.outside[1], moves)
        for prop, value in self.values.items():
            if _touched(value, old, moves):
                try:
                    self._write(prop, _handed(value, old, moves))
                    if not any("?" in s for _o, subs in _pairs(getattr(self.obj, prop)) for s in subs):
                        persistrefs.forget(self.obj, prop)      # it can be the same name with another history
                    if prop == "Base" and self.held:
                        self._keep_held(moves)
                except Exception as _fw_err:
                    _fw_log("swaplinks.py:%s" % prop, _fw_err)

    def _write(self, prop, value):
        from . import lostbind, persistrefs
        if any(s.rsplit(".", 1)[-1].startswith("?") for _o, subs in _pairs(value) for s in subs) and persistrefs._is_binder(self.obj):
            persistrefs._write(self.obj, prop, _pairs(value))   # FreeCAD would make it a binder of the whole part
        else:
            lost = lostbind.lost(self.obj)
            setattr(self.obj, prop, value)
            if lost:
                lostbind._set(self.obj, lost)       # a binder that had lost its face before stays marked

    def _keep_held(self, moves):
        """What a Fillet is built without stays marked: dressheld drops it when Base is on another feature."""
        from . import dressheld
        was = self.held[0].partition("\t")[2]
        if was in moves:
            setattr(self.obj, dressheld.PROP, ["#target\t" + moves[was].owner.Name] + self.held[1:])


def _in_order(objects):
    """objects, each after the ones it is built on."""
    names, out, seen = {o.Name for o in objects}, [], set()
    for first in objects:
        stack = [(first, False)]
        while stack:
            obj, ready = stack.pop()
            if ready:
                out.append(obj)
            elif obj.Name not in seen:
                seen.add(obj.Name)
                stack.append((obj, True))
                stack.extend((o, False) for o in obj.OutList if o.Name in names and o.Name not in seen)
    return out


def built_on(old):
    """The links of the features after old, and its shape. Read it while old is in the body: FreeCAD moves the ones of a Fillet
    or Draft by itself when old leaves, to an edge that the new feature does not have yet, and old without the feature
    before it goes back to the origin."""
    after = [o for o in old.InListRecursive if o.Document == old.Document]
    later = {o.Name: o for o in after if o.isDerivedFrom("Part::Feature")}
    picks = {o.Name: _Picks(o, old, later) for o in after}
    return after, later, {name: p for name, p in picks.items() if p.values or p.outside}, old.Shape


def _links(old, new, built, changed):
    """The features after the pattern take their names from it, so a pick on one of them (a Fillet after a Mirror of the
    pattern) would be lost as well. Those that others have picks on are rebuilt one by one, still with the same geometry,
    and the picks go to the same places."""
    after, later, picks, shape = built
    if not picks:
        return
    rebuild = {name for p in picks.values() for name in p.owners}
    for name in list(rebuild):
        rebuild.update(o.Name for o in later[name].OutListRecursive if o.Name in later)
    order, before = _in_order(after), {name: later[name].Shape for name in rebuild}
    new.recompute()
    moves = {old.Name: Twins(new, shape, new.Shape, changed)}
    for obj in order:
        if obj.Name in picks:
            picks[obj.Name].hand_over(old, moves)
        if obj.Name in rebuild:
            obj.recompute()
            moves[obj.Name] = Twins(obj, before[obj.Name], obj.Shape, changed)
    from . import persistrefs
    persistrefs.learn(old.Document)     # what each pick is, before the page changes the copies: one that then goes is marked


def _keeps_equations(old, new):
    """ValueError when new has no value for an equation of old, or for one that reads old."""
    values = _values(old, new)
    many = getattr(old, "ItemRadii", None) or getattr(new, "ItemRadii", None)       # each edge has its own: no equation there
    if any(path not in values or many and path == _first_size(old) for path, _text in old.ExpressionEngine):
        raise ValueError("Changing the feature type would remove an equation. Keep this type or cancel the edit.")
    read = re.compile(r"(?<![\w.>])(?:%s|<<%s>>)\.(\w+)" % (re.escape(old.Name), re.escape(old.Label)))
    texts = [text for obj in old.Document.Objects if obj != old for _path, text in getattr(obj, "ExpressionEngine", None) or []]
    for sheet in old.Document.findObjects("Spreadsheet::Sheet"):
        texts += [sheet.getContents(cell) for cell in sheet.getUsedCells() if sheet.getContents(cell).startswith("=")]
    if any(name not in values for text in texts for name in read.findall(text)):
        raise ValueError("An equation reads a value of this feature that the new type does not have. Keep this type or cancel the edit.")


def take_place(old, new, fill, ready=None):
    """new, a Fillet, Chamfer, Shell or Draft just made, stands where old stood in its body, and all that is built on old
    stands on new; old is deleted. fill(new) gives it what the page has now, ready() is called before the tree changes.
    ValueError, and old stays: new cannot be built, so nothing could stand on it, or an equation would be lost."""
    doc, body, label = old.Document, old.getParentGeoFeatureGroup(), old.Label
    was_tip = body.Tip is old
    built = built_on(old)
    try:
        new.BaseFeature = old.BaseFeature
        fill(new)
        _keeps_equations(old, new)
        if built[2]:
            if new.ViewObject is not None:
                new.ViewObject.Visibility = False
            doc.recompute([new])
            if not new.isValid() or new.Shape.isNull():
                raise ValueError("The new type cannot be built here. Adjust the size or cancel the edit.")
        if ready is not None:
            ready()
    except Exception:
        doc.removeObject(new.Name)
        raise
    body.insertObject(new, old, False)
    body.removeObject(old)      # the feature after it now stands on new
    hand_over(old, new, built, changed=True)
    doc.removeObject(old.Name)
    new.Label = label
    if was_tip:
        body.Tip = new


def hand_over(old, new, built, changed=False):
    """What is built on old goes to new, which stands before it in the body with old's values. built = built_on(old).
    changed: its shape can be another one."""
    for step in (lambda a, b: _links(a, b, built, changed), _equations, _records):
        try:
            step(old, new)
        except Exception as _fw_err:
            _fw_log("swaplinks.py:hand_over", _fw_err)

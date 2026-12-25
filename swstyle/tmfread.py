# SPDX-License-Identifier: LGPL-2.1-or-later
"""Opens and imports 3MF and AMF files: every body at its size and in its place.

FreeCAD's own 3MF reader takes the numbers for millimeters whatever unit the file says (a part in inches came in
25.4 times too small), keeps one copy of an object that stands on the plate several times, leaves out the parts of an
object made of components, and joins all bodies into one mesh with the name of the first. It has no reader for AMF.

read() gives the bodies, or None when a file is not understood: then FreeCAD's reader opens it as before."""
import math
import os
import zipfile
from array import array
from xml.parsers import expat

import FreeCAD as App

EXTS = (".3mf", ".amf")
UNITS = {"micron": 0.001, "millimeter": 1.0, "centimeter": 10.0, "inch": 25.4, "foot": 304.8, "feet": 304.8, "meter": 1000.0}
DEPTH = 32              # components in components, for a file that refers to itself


def _parse(data, start, end=None, text=None):
    """Runs the XML through the callbacks: start(tag without its namespace, attributes), end(tag), text(characters)."""
    parser = expat.ParserCreate()
    parser.buffer_text = True
    parser.StartElementHandler = lambda tag, at: start(tag.rpartition(":")[2], at)
    if end is not None:
        parser.EndElementHandler = lambda tag: end(tag.rpartition(":")[2])
    if text is not None:
        parser.CharacterDataHandler = text
    parser.Parse(data, True)


def _path_of(at):
    """The production extension's path attribute, whatever its prefix (Bambu Studio and Orca Slicer keep each object
    in a model file of its own)."""
    return next((v.lstrip("/") for k, v in at.items() if k.endswith(":path")), None)


def _matrix(text):
    """A 3MF transform (m00 m01 m02 m10 ... m32, for row vectors) as App.Matrix."""
    if not text:
        return App.Matrix()
    v = [float(x) for x in text.split()]
    if len(v) != 12:
        raise ValueError("a transform of %d numbers" % len(v))
    return App.Matrix(v[0], v[3], v[6], v[9], v[1], v[4], v[7], v[10], v[2], v[5], v[8], v[11], 0, 0, 0, 1)


class _Object:
    def __init__(self, name="", colour=None):
        self.name, self.colour = name, colour
        self.points, self.facets, self.parts = array("d"), array("q"), []       # parts: (path, id, matrix)


class _Model:
    """One .model file of a 3MF."""

    def __init__(self, data):
        self.unit, self.objects, self.items, self.colours, self._at = 1.0, {}, [], {}, None
        self._group = None
        _parse(data, self._start)

    def _start(self, tag, at):
        if tag == "vertex":
            self._at.points.extend((float(at["x"]), float(at["y"]), float(at["z"])))
        elif tag == "triangle":
            self._at.facets.extend((int(at["v1"]), int(at["v2"]), int(at["v3"])))
        elif tag == "object":
            self._at = self.objects[at["id"]] = _Object(at.get("name", ""), (at.get("pid"), int(at.get("pindex") or 0)))
        elif tag == "component":
            self._at.parts.append((_path_of(at), at["objectid"], _matrix(at.get("transform"))))
        elif tag == "item":
            self.items.append((_path_of(at), at["objectid"], _matrix(at.get("transform"))))
        elif tag in ("basematerials", "colorgroup"):
            self._group = self.colours.setdefault(at.get("id"), [])
        elif tag == "base":
            self._group.append(at.get("displaycolor"))
        elif tag == "color" and self._group is not None:
            self._group.append(at.get("color"))
        elif tag == "model":
            self.unit = UNITS[at.get("unit", "millimeter").strip().lower()]


def _rgb(text):
    text = (text or "").lstrip("#")
    return tuple(int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4)) if len(text) in (6, 8) else None


def _read_3mf(path):
    with zipfile.ZipFile(path) as z:
        names = {n.lower(): n for n in z.namelist()}
        first = "3D/3dmodel.model"
        found = []
        if "_rels/.rels" in names:
            _parse(z.read(names["_rels/.rels"]), lambda tag, at: found.append(at.get("Target", ""))
                   if tag == "Relationship" and at.get("Type", "").endswith("/3dmodel") else None)
        first = found[0].lstrip("/") if found else first
        models, given = {}, {}

        def model(name):
            if name not in models:
                models[name] = _Model(z.read(names[name.lower()]))
            return models[name]

        config = names.get("metadata/model_settings.config")
        if config:                      # the names of Bambu Studio and Orca Slicer
            here = [None]

            def named(tag, at):
                if tag == "object":
                    here[0] = at.get("id")
                elif tag in ("part", "plate"):
                    here[0] = None
                elif tag == "metadata" and at.get("key") == "name" and here[0]:
                    given.setdefault(here[0], at.get("value", ""))
            try:
                _parse(z.read(config), named)
            except expat.ExpatError as error:
                App.Console.PrintLog("FreeCAD 3MF: names not read: %s\n" % error)
        root = model(first)
        out = []

        def collect(where, ident, place, name, depth):
            source = model(where)
            obj = source.objects[ident]
            name = obj.name or name
            if obj.facets:
                group, index = obj.colour
                colours = source.colours.get(group) or ()
                out.append((name, obj.points, obj.facets, place, _rgb(colours[index]) if index < len(colours) else None))
            if obj.parts and depth >= DEPTH:
                raise ValueError("components go round in a circle")
            for sub, sub_id, at in obj.parts:
                collect(sub or where, sub_id, place.multiply(at), name, depth + 1)

        items = root.items
        if not items:                   # nothing on the plate: every object that is not a part of another
            used = {(p, i) for o in root.objects.values() for p, i, _m in o.parts}
            items = [(None, i, App.Matrix()) for i in root.objects if (None, i) not in used]
        size = App.Matrix()
        size.scale(root.unit, root.unit, root.unit)
        for where, ident, at in items:
            collect(where or first, ident, size.multiply(at), given.get(ident, ""), 0)
        return out


def _read_amf(path):
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            data = z.read(z.namelist()[0])
    else:
        with open(path, "rb") as f:
            data = f.read()
    state = {"unit": 1.0, "obj": None, "volume": None, "said": [], "tag": []}
    objects, placed = {}, []

    def start(tag, at):
        state["tag"].append(tag)
        state["said"] = []
        if tag == "amf":
            state["unit"] = UNITS[at.get("unit", "millimeter").strip().lower()]
        elif tag == "object":
            state["obj"] = objects[at["id"]] = {"name": "", "points": array("d"), "volumes": []}
        elif tag == "volume":
            state["obj"]["volumes"].append(array("q"))
        elif tag == "metadata" and at.get("type") == "name" and len(state["tag"]) > 1 and state["tag"][-2] == "object":
            state["volume"] = "name"
        elif tag == "instance":
            placed.append({"id": at["objectid"]})

    def end(tag):
        value = "".join(state["said"]).strip()
        state["tag"].pop()
        if tag in ("x", "y", "z") and state["tag"][-1:] == ["coordinates"]:
            state["obj"]["points"].append(float(value))
        elif tag in ("v1", "v2", "v3") and state["tag"][-1:] == ["triangle"]:
            state["obj"]["volumes"][-1].append(int(value))
        elif tag == "metadata" and state["volume"] == "name":
            state["obj"]["name"], state["volume"] = value, None
        elif tag in ("deltax", "deltay", "deltaz", "rx", "ry", "rz") and state["tag"][-1:] == ["instance"]:
            placed[-1][tag] = float(value)

    _parse(data, start, end, lambda text: state["said"].append(text))
    size = App.Matrix()
    size.scale(state["unit"], state["unit"], state["unit"])
    out = []
    wanted = [(p["id"], p) for p in placed if p["id"] in objects] or [(i, {}) for i in objects]
    for ident, at in wanted:
        turn = App.Matrix()
        for axis, key in (("rotateX", "rx"), ("rotateY", "ry"), ("rotateZ", "rz")):
            getattr(turn, axis)(math.radians(at.get(key, 0.0)))
        turn.move(App.Vector(at.get("deltax", 0.0), at.get("deltay", 0.0), at.get("deltaz", 0.0)))
        obj = objects[ident]
        for facets in obj["volumes"]:
            if facets:
                out.append((obj["name"], obj["points"], facets, size.multiply(turn), None))
    return out


def _mesh(points, facets, place):
    import Mesh
    corners = [App.Vector(*points[i:i + 3]) for i in range(0, len(points), 3)]
    count = len(corners)
    rows = [t for t in zip(facets[0::3], facets[1::3], facets[2::3]) if 0 <= min(t) and max(t) < count and len(set(t)) == 3]
    mesh = Mesh.Mesh((corners, rows))
    mesh.transform(place)
    if place.determinant() < 0:
        mesh.flipNormals()              # a mirrored copy: its inside would be out
    return mesh


def read(path):
    """[(name, Mesh in mm where it stands, colour or None)], or None when the file is not understood."""
    try:
        rows = _read_amf(path) if path.lower().endswith(".amf") else _read_3mf(path)
        return [(name, _mesh(points, facets, place), colour) for name, points, facets, place, colour in rows] or None
    except Exception as error:
        App.Console.PrintLog("FreeCAD 3MF: %s is left to FreeCAD's reader (%s: %s)\n" % (
            os.path.basename(path), type(error).__name__, error))
        return None


def insert(doc, path, bodies):
    """The bodies as mesh objects of the document."""
    stem = os.path.splitext(os.path.basename(path))[0]
    for name, mesh, colour in bodies:
        obj = doc.addObject("Mesh::Feature", stem)
        obj.Mesh = mesh
        obj.Label = name or stem
        if colour is not None and obj.ViewObject is not None:
            obj.ViewObject.ShapeColor = colour

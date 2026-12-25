# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save an assembly as a part (File > Save As, type FreeCAD Part).

SolidWorks shows Geometry to save in Save As when the type is Part: All components (each shown component as solid
bodies), Exterior faces (the faces that can be seen from outside, as surface bodies) and Include specified components.
The last one leaves out what System Options > Export > Part from assembly says (components inside the assembly, small
ones, fasteners); with Override defaults the Save Assembly as Part page opens after Save, to pick them.

The part holds a copy of the bodies where the assembly shows them, named, colored and with the material of their
component. The assembly stays open as it was. The names of the bodies in the file come from the component's place in
the tree, so what refers to them (a mate, a dimension) still finds them after the part is saved again.

User parameter:BaseApp/Preferences/Mod/FreeWorks/SaveAssemblyAsPart (bool, on): the type is listed. No restart.
Hooks: saveas.save_types lists the type, saveas.save_dialog and _NativeBox show the rows, saveas.save_as writes."""

import collections
import os
import re
import time
import zlib

import FreeCAD as App

PARAM = "SaveAssemblyAsPart"
WRITER = "asmpart"
TYPE = ("FreeCAD Part (*.FCStd)", ("FCStd",), WRITER)
ALL, FACES, CHOSEN = "All components", "Exterior faces", "Include specified components"
MODES = (ALL, FACES, CHOSEN)
MODE_PARAM = "SaveAsPartGeometry"
OVERRIDE_PARAM = "SaveAsPartOverride"
# System Options > Export > Part from assembly: which components Include specified components leaves out
FORMAT = "Part from assembly"
INTERNAL, SMALL, SMALL_VOLUME, FASTENERS = ("AsPartNoInternal", "AsPartNoSmall", "AsPartSmallVolume",
                                            "AsPartNoFasteners")
SMALL_DEFAULT = 125000.0            # mm^3, SolidWorks' own
PATIENCE = 60.0                     # seconds: a very large assembly is looked at from fewer sides
PRESERVE_PROP = "FwAssemblyComponent"

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _params():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")


def enabled():
    return _params().GetBool(PARAM, True)


# ============================================================================= what goes in the part
class Component:
    """One component of the assembly, or of a sub-assembly in it, and its shown bodies."""

    def __init__(self, key, obj, name, parents):
        self.key, self.obj, self.name, self.parents = key, obj, name, parents
        self.path = key[1]          # key: (name of the assembly, path from it)
        self.pieces = []            # [(name of the body, shape where the assembly shows it, body, look)]
        self.places = []            # [the path from the assembly to the body] of the pieces
        self.inside = None          # nothing of it can be seen from outside (find_inside)

    def paths(self):
        """What a pick in the view can call it: a copy in a link array has a name of its own with Show Elements on."""
        copies = getattr(self.obj, "ElementList", None) or []
        steps = self.path.split(".")
        if steps[-2].isdigit() and int(steps[-2]) < len(copies):
            return [self.path, ".".join(steps[:-2] + [copies[int(steps[-2])].Name, ""])]
        return [self.path]

    def volume(self):
        """The volume of the box around it (mm^3), in its own directions."""
        import Part
        back = self.pieces[0][1].Placement.inverse()
        shapes = []
        for _name, shape, _body, _look in self.pieces:
            shape = shape.copy(False)
            shape.Placement = back.multiply(shape.Placement)
            shapes.append(shape)
        box = (shapes[0] if len(shapes) == 1 else Part.makeCompound(shapes)).BoundBox
        return box.XLength * box.YLength * box.ZLength

    def fastener(self):
        from . import asmtools, toolbox
        try:
            return toolbox.is_fastener(self.obj) or asmtools.is_fastener(self.obj)
        except Exception as _fw_err:
            _fw_log("asmaspart:fastener", _fw_err)
            return False


def _numbered(name):
    """Pin A<1> is Pin A-1 in the names of bodies and files, as SolidWorks writes it."""
    # FreeCAD puts 001 after a label that is there twice (a component of a sub-assembly)
    return re.sub(r"\s*(?:<(\d+)>\d*|\((\d+)\))$", lambda m: "-" + (m[1] or m[2]), name)


def _step_name(path, obj, holder):
    return "%s-%d" % (_numbered(obj.Label), int(path.split(".")[-2]) + 1) if holder is obj else _numbered(obj.Label)


def _component_step(trail):
    """The step of trail that is the component: the innermost link, or what an assembly holds directly."""
    for k in range(len(trail) - 1, 0, -1):
        _path, obj, holder = trail[k]
        if obj.isDerivedFrom("App::Link") or holder.TypeId.startswith("Assembly::"):
            return k
    return min(1, len(trail) - 1)


def components(doc):
    """[Component] of the assembly of doc: what it shows, rebuilt when it was waiting for that. Raises RuntimeError
    with what to repair when a part failed to rebuild."""
    from . import exportguard, saveas
    tops = saveas._top_assemblies(doc)
    exportguard.fresh(tops)
    placed = saveas._shown_bodies(tops)
    exportguard.require([body for _name, _shape, body, *_rest in placed], rebuild=False)
    placed = [p for p in placed if p[1].Faces]
    steps = [_component_step(trail) for *_rest, trail in placed]
    above = {(trail[0][1].Name, path) for (*_rest, trail), k in zip(placed, steps) for path, _obj, _holder in trail[:k]}
    out = collections.OrderedDict()
    for (name, shape, body, look, trail), k in zip(placed, steps):
        if (trail[0][1].Name, trail[k][0]) in above:
            k = len(trail) - 1          # a body beside the components of a container stands for itself
        path, obj, holder = trail[k]
        key = (trail[0][1].Name, path)
        if key not in out:
            # a copy in a link array stands for the array itself
            up = [trail[n] for n in range(1, k) if trail[n + 1][1] is not trail[n + 1][2]]
            out[key] = Component(key, obj, _step_name(path, obj, holder), [(p, _step_name(p, o, h)) for p, o, h in up])
        out[key].pieces.append((name, shape, body, look))
        out[key].places.append(trail[-1][0])
    return list(out.values())


def criteria():
    """{key: value} of System Options > Export > Part from assembly."""
    p = _params()
    return {INTERNAL: p.GetBool(INTERNAL, False), SMALL: p.GetBool(SMALL, False),
            SMALL_VOLUME: p.GetFloat(SMALL_VOLUME, SMALL_DEFAULT), FASTENERS: p.GetBool(FASTENERS, False)}


def left_out(comps, rules):
    """The Components of comps that rules (criteria()) leave out."""
    if rules[INTERNAL] and any(c.inside is None for c in comps):
        find_inside(comps)
    return [c for c in comps if rules[INTERNAL] and c.inside or rules[FASTENERS] and c.fastener()
            or rules[SMALL] and c.volume() < rules[SMALL_VOLUME]]


def find_inside(comps):
    seen = exterior([shape for c in comps for _name, shape, _body, _look in c.pieces])
    for c in comps:
        c.inside = not any([seen.pop(0) for _piece in c.pieces])


# ----------------------------------------------------------------------------- seen from outside
_AXES = [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)]


def _directions():
    """The axes, the corners and edges of a cube, then 64 more spread evenly."""
    import numpy as np
    cube = [(x, y, z) for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1) if abs(x) + abs(y) + abs(z) > 1]
    k = np.arange(64) + 0.5
    lean, turn = np.arccos(1 - 2 * k / 64), np.pi * (1 + 5 ** 0.5) * k
    even = np.stack([np.cos(turn) * np.sin(lean), np.sin(turn) * np.sin(lean), np.cos(lean)], 1)
    out = np.concatenate([np.array(_AXES + cube, float), even])
    return out / np.linalg.norm(out, axis=1)[:, None]


class _Scene:
    """The triangles of the shapes, and sample points on each face."""

    def __init__(self, shapes):
        import MeshPart
        import numpy as np

        def mesh(shape):
            # Shape.tessellate cuts a ball into thousands of triangles whatever the tolerance is
            return MeshPart.meshFromShape(Shape=shape, LinearDeflection=self.size / 1000.0, AngularDeflection=0.5,
                                          Relative=False).Topology
        box = App.BoundBox()
        for s in shapes:
            box.add(s.BoundBox)
        self.size = max(box.DiagonalLength, 1e-6)
        points, triangles, owner, self.solid, self.first, faces, at = [], [], [], [], [], 0, 0
        for s in shapes:
            self.first.append(faces)
            s = s.copy(False)               # the triangles are not kept on the shape that is written
            mesh(s)
            closed = {f.hashCode() for solid in s.Solids for f in solid.Faces}
            for f in s.Faces:
                pts, tris = mesh(f)
                if tris:
                    points.append(np.array([(p.x, p.y, p.z) for p in pts]))
                    triangles.append(np.array(tris, dtype=np.int64) + at)
                    owner.append(np.full(len(tris), faces))
                    at += len(pts)
                self.solid.append(f.hashCode() in closed)
                faces += 1
        self.faces = faces
        self.solid = np.array(self.solid, dtype=bool)
        corners = np.concatenate(points)[np.concatenate(triangles)] if points else np.zeros((0, 3, 3))
        owner = np.concatenate(owner) if owner else np.zeros(0, dtype=np.int64)
        normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        length = np.linalg.norm(normal, axis=1)
        good = length > 0
        self.corners, self.owner = corners[good], owner[good]
        self.normal, self.area = normal[good] / length[good][:, None], length[good] / 2.0
        self.large = np.argsort(-self.area)[:48]
        self._samples()

    def _samples(self):
        """Points on the triangles: 12 on a small face, more on a large one, spread by area, and the middles."""
        import numpy as np
        random = np.random.default_rng(1)
        total = np.bincount(self.owner, self.area, self.faces)
        want = np.clip(total / (self.size / 100.0) ** 2, 12, 400)
        share = self.area / np.maximum(total[self.owner], 1e-300) * want[self.owner]
        count = np.floor(share + random.random(len(share))).astype(np.int64)
        which = np.repeat(np.arange(len(share)), count)
        a, b = random.random(len(which)), random.random(len(which))
        flip = a + b > 1
        a[flip], b[flip] = 1 - a[flip], 1 - b[flip]
        # the middle of the largest triangles of each face, so that no face is without a point
        order = np.lexsort((-self.area, self.owner))
        rank = np.arange(len(order)) - np.searchsorted(self.owner[order], self.owner[order])
        middle = order[rank < 16]
        self.of = np.concatenate([which, middle])               # the triangle each point is on
        third = np.full(len(middle), 1 / 3.0)
        a, b = np.concatenate([a, third])[:, None], np.concatenate([b, third])[:, None]
        p, q, r = (self.corners[self.of, k] for k in range(3))
        self.points = p + a * (q - p) + b * (r - p)

    def seen(self):
        """bool per face: some point of it can be seen from outside."""
        import numpy as np
        out = np.bincount(self.owner, minlength=self.faces) == 0        # a face without triangles is kept
        start = time.time()
        for n, d in enumerate(_directions()):
            if out.all() or n >= 26 and time.time() - start > PATIENCE:
                return out
            self._look(d, out)
        # the bottom of a hole in any direction: along the face's own normal
        tried = []
        for f in np.argsort(-np.bincount(self.owner, self.area, self.faces)):
            mine = self.normal[self.owner == f]
            if out[f] or not len(mine) or len(tried) > 60 or (mine @ mine[0]).min() < 0.999:
                continue
            if not any(np.dot(mine[0], d) > 0.99999 for d in tried):
                tried.append(mine[0])
                self._look(mine[0], out, 0.99)
        return out

    def _look(self, d, out, least=0.02):
        """Marks in out the faces with a point from which nothing is in the way along d. least: how much the face has
        to look that way (0 not at all, 1 straight)."""
        import numpy as np
        side = np.cross(d, _AXES[int(np.argmin(np.abs(d))) * 2])
        side /= np.linalg.norm(side)
        view = np.stack([side, np.cross(d, side), d], 1)
        owner = self.owner[self.of]
        facing = self.normal[self.of] @ d
        ask = np.nonzero(~out[owner] & (np.where(self.solid[owner], facing, np.abs(facing)) > least))[0]
        flat = self.corners @ view
        # most points inside a housing end at one of its few large triangles
        large = self.large
        rays = self.points[ask] @ view
        some, big = np.repeat(np.arange(len(ask)), len(large)), np.tile(large, len(ask))
        free = np.ones(len(ask), dtype=bool)
        free[some[self._hit(flat[big], rays[some])]] = False
        ask, rays = ask[free], rays[free]
        if not len(ask):
            return
        low, high = flat[:, :, :2].min(1), flat[:, :, :2].max(1)
        origin, gap = low.min(0), 1e-7 * self.size
        cells = int(np.clip(np.sqrt(len(flat)), 16, 512))
        while True:
            step = max((high.max(0) - origin).max() / cells, 1e-9)
            a, b = (np.clip(((v - origin) / step).astype(np.int64), 0, cells) for v in (low - gap, high + gap))
            span = b - a + 1
            number = span[:, 0] * span[:, 1]
            if number.sum() < 2e7 or cells <= 16:
                break
            cells //= 2
        # each triangle in every cell its box touches, sorted by cell
        tri = np.repeat(np.arange(len(flat)), number)
        nth = np.arange(len(tri)) - np.repeat(np.cumsum(number) - number, number)
        cell = (a[tri, 0] + nth % span[tri, 0]) * (cells + 1) + a[tri, 1] + nth // span[tri, 0]
        order = np.argsort(cell, kind="stable")
        tri, start = tri[order], np.searchsorted(cell[order], np.arange((cells + 1) ** 2 + 1))
        at = np.clip(((rays[:, :2] - origin) / step).astype(np.int64), 0, cells)
        at = at[:, 0] * (cells + 1) + at[:, 1]
        begin, number = start[at], start[at + 1] - start[at]
        free = np.ones(len(rays), dtype=bool)
        done, total = 0, np.cumsum(number)
        while done < len(rays):             # a few million pairs of a point and a triangle at a time
            stop = max(done + 1, int(np.searchsorted(total, (total[done - 1] if done else 0) + 4000000)))
            some = np.arange(done, min(stop, len(rays)))
            done = stop
            ray = np.repeat(some, number[some])
            nth = np.arange(len(ray)) - np.repeat(np.cumsum(number[some]) - number[some], number[some])
            free[ray[self._hit(flat[tri[begin[ray] + nth]], rays[ray])]] = False
        out[self.owner[self.of[ask[free]]]] = True

    def _hit(self, triangles, points):
        """Which of the points have their triangle in the way: across it, and farther along the third direction."""
        import numpy as np
        far = points[:, 2] + 1e-5 * self.size
        ahead = np.nonzero(triangles[:, :, 2].max(1) > far)[0]
        p, q, r = (triangles[ahead, k] for k in range(3))
        u, v, w = q - p, r - p, points[ahead] - p
        det = u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]
        edge_on = np.abs(det) < 1e-14 * self.size ** 2
        det[edge_on] = 1.0
        s = (w[:, 0] * v[:, 1] - w[:, 1] * v[:, 0]) / det
        t = (u[:, 0] * w[:, 1] - u[:, 1] * w[:, 0]) / det
        inside = ~edge_on & (s >= -1e-7) & (t >= -1e-7) & (s + t <= 1 + 1e-7)
        return ahead[inside & (p[:, 2] + s * u[:, 2] + t * v[:, 2] > far[ahead])]


def exterior(shapes):
    """[[number of a face, ...]] for each shape: its faces that can be seen from outside past all the shapes."""
    scene = _Scene(shapes)
    seen = scene.seen()
    return [[n for n in range(len(s.Faces)) if seen[first + n]] for s, first in zip(shapes, scene.first)]


# ============================================================================= the part
def _names(comps):
    """[name] of comps for the bodies: the component's; with its sub-assemblies when another one has it too."""
    names = [c.name for c in comps]
    short = collections.Counter(names)
    names = [n if short[n] == 1 else "-".join([p for _path, p in c.parents] + [n]) for c, n in zip(comps, names)]
    used, out = collections.Counter(), []
    for n in names:
        used[n] += 1
        out.append(n if used[n] == 1 else "%s-%d" % (n, used[n]))
    return out


def _looks(body, look, count, picked):
    """The appearance of the faces picked (numbers) of a body with count of them: one, or one for each face."""
    if look is not None:
        return (look,)
    looks = tuple(getattr(body.ViewObject, "ShapeAppearance", ()) or ())
    return tuple(looks[n] for n in picked) if len(looks) == count and count > 1 else looks[:1]


def _connected(faces):
    """The faces as one surface body: a shell for each set of them that hangs together."""
    import Part
    left, shells, order = list(range(len(faces))), [], []
    edges = [{e.hashCode() for e in f.Edges} for f in faces]
    while left:
        group = [left.pop(0)]
        reach, more = set(edges[group[0]]), True
        while more:
            more = [n for n in left if edges[n] & reach]
            for n in more:
                left.remove(n)
                reach |= edges[n]
            group += more
        group.sort()
        order += group
        shells.append(Part.makeShell([faces[n] for n in group]))
    return (shells[0] if len(shells) == 1 else Part.makeCompound(shells)), order


def _bodies(comp, faces=None):
    """[(what follows the component's name, shape, body, appearance, which one)] that comp gives to the part.
    which one: the same text each time, also when another body of the component is hidden or added.
    faces: [[number, ...]] for each of its pieces: only these, as surfaces."""
    out = []
    for n, (name, shape, body, look) in enumerate(comp.pieces):
        extra = " - " + _numbered(name) if len(comp.pieces) > 1 else ""
        every = shape.Faces

        def add(extra, part, numbers, which):
            out.append((extra, part, body, _looks(body, look, len(every), numbers), "%s %s" % (comp.places[n], which)))
        if faces is not None:
            if faces[n]:
                surface, order = _connected([every[k] for k in faces[n]])
                add(extra, surface, [faces[n][k] for k in order], 0)
            continue
        number = {}
        for k, f in enumerate(every):
            number.setdefault(f.hashCode(), k)
        solids = shape.Solids
        for k, solid in enumerate(solids):
            add(extra + ("-%d" % (k + 1) if len(solids) > 1 else ""), solid,
                [number.get(f.hashCode(), 0) for f in solid.Faces], k)
        inside = {f.hashCode() for s in solids for f in s.Faces}
        loose = [k for k, f in enumerate(every) if f.hashCode() not in inside]
        if loose:
            surface, order = _connected([every[k] for k in loose])
            add(extra + (" - Surface" if solids else ""), surface, [loose[k] for k in order], "surface")
    return out


def _material(body):
    """(name, kg/m^3, FreeCAD's material) of a body in its own file: its own, else its part's; None for none."""
    from . import massprops, material
    real = body.getLinkedObject(True)
    card = getattr(real, "ShapeMaterial", None)
    name, density = massprops.body_material(real)
    if name is None:
        density, name = material.of(real)
    return name, density, card


def save(doc, path, mode=ALL, keep=None):
    """Writes the assembly of doc as a part file at path, and returns how many bodies it has. The file there before is
    replaced only when the new one is complete. keep(components): the ones to save, for CHOSEN."""
    from . import filecmds, saveas, scratchdoc
    saveas._require_native_target(path)
    saveas._require_other_file(doc, path, WRITER)
    with saveas._NoEdit():
        ticket = filecmds._pack_ticket(path, set())
        comps = components(doc)
        if not comps:
            raise RuntimeError("Cannot export %s. It has no shown component with a body." % doc.Label)
        faces = None
        if mode == FACES:
            seen = exterior([shape for c in comps for _name, shape, _body, _look in c.pieces])
            faces = {id(c): [seen.pop(0) for _piece in c.pieces] for c in comps}
        elif mode == CHOSEN:
            comps = keep(comps) if keep else [c for c in comps if c not in left_out(comps, criteria())]
            if not comps:
                raise RuntimeError("Cannot export %s. Every component is left out. Change what is left out in Options "
                                   "> Export > %s, or pick All components." % (doc.Label, FORMAT))
        before = App.ActiveDocument
        part = App.newDocument("AssemblyPart", hidden=True)
        pending = None
        try:
            part.Label = os.path.splitext(os.path.basename(path))[0]
            count = _fill(doc, part, comps, faces)
            part.Comment = doc.Comment
            pending = filecmds._pack_pending(path)
            saveas.save_copy(part, pending, os.path.basename(path))
            filecmds._pack_commit(pending, path, ticket, set())
        finally:
            if pending is not None:
                filecmds._pack_discard(pending)
            App.closeDocument(part.Name)
            if scratchdoc.is_open(before) and App.ActiveDocument is not before:
                App.setActiveDocument(before.Name)
    return count


def _fill(doc, part, comps, faces):
    """Makes the bodies in the new document part. Returns how many."""
    from . import massprops
    if hasattr(doc, "UnitSystem") and part.UnitSystem != doc.UnitSystem:
        part.UnitSystem = doc.UnitSystem
    made = []
    for comp, name in zip(comps, _names(comps)):
        for extra, shape, body, looks, which in _bodies(comp, faces and faces[id(comp)]):
            # the same name each time this component is saved, so what refers to the body or a face of it finds it
            key = "%08x" % zlib.crc32(which.encode())
            o = part.addObject("Part::Feature", ("Surface_" if faces else "Body_") + key)
            o.Shape = shape
            o.Label = name + extra
            if o.ViewObject is not None and looks:
                try:
                    o.ViewObject.ShapeAppearance = looks
                except Exception as _fw_err:
                    _fw_log("asmaspart:look", _fw_err)
            try:
                material, density, card = _material(body)
                if card is not None and hasattr(o, "ShapeMaterial"):
                    o.ShapeMaterial = card
                if material and shape.Solids:
                    massprops.set_body_material(o, material, density)
            except Exception as _fw_err:
                _fw_log("asmaspart:material", _fw_err)
            made.append(o)
    if len(made) > 1:
        # an assembly takes a part in whole only when one container holds its bodies
        holder = part.addObject("App::Part", "Part")
        holder.Label = part.Label
        holder.addObjects(made)
        for plane in holder.Origin.OutList:         # else the part asks to be saved as soon as it is opened
            if plane.TypeId == "App::Plane":
                plane.Visibility = False
    part.recompute()
    return len(made)


# ============================================================================= Save As: the rows, and the file name
def add_rows(box, parent):
    """SolidWorks' Geometry to save in the Save As box (box.geometry, box.override), shown while the type is Part."""
    from PySide import QtWidgets

    from .i18n import tr
    rows = box.geometry_rows = QtWidgets.QWidget(parent)
    lay = QtWidgets.QGridLayout(rows)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(QtWidgets.QLabel(tr("Geometry to save:"), rows), 0, 0)
    box.geometry = QtWidgets.QButtonGroup(rows)
    now = _params().GetString(MODE_PARAM, ALL)
    for n, mode in enumerate(MODES):
        b = QtWidgets.QRadioButton(tr(mode), rows)
        b.setObjectName("FW_SaveAsPart_" + mode.replace(" ", ""))
        b.setChecked(mode == now or n == 0 and now not in MODES)
        box.geometry.addButton(b, n)
        lay.addWidget(b, n, 1)
    box.override = QtWidgets.QCheckBox(tr("Override defaults"), rows)
    box.override.setObjectName("FW_SaveAsPartOverride")
    box.override.setToolTip(tr("Pick the components after Save. Off: what Options > Export > Part from assembly says"))
    box.override.setChecked(_params().GetBool(OVERRIDE_PARAM, True))
    lay.addWidget(box.override, 2, 2)
    lay.setColumnStretch(3, 1)
    last = box.geometry.button(2)
    last.toggled.connect(box.override.setVisible)
    box.override.setVisible(last.isChecked())
    rows.setVisible(False)
    return rows


def write(doc, path, box=None):
    """saveas' writer. box: the Save As box, for what is picked in it. Returns the path, or None when the page that
    writes the part on OK has opened."""
    mode = MODES[max(0, box.geometry.checkedId())] if box is not None else ALL
    if box is not None:
        _params().SetString(MODE_PARAM, mode)
        _params().SetBool(OVERRIDE_PARAM, box.override.isChecked())
        if mode == CHOSEN and box.override.isChecked():
            open_page(doc, path)
            return None
    _said(path, save(doc, path, mode))
    return path


def _said(path, count):
    App.Console.PrintMessage("FreeCAD: %s saved with %d bod%s\n" % (path, count, "y" if count == 1 else "ies"))


def option_rows():
    """[(box title, rows)] of System Options > Export > Part from assembly."""
    from . import optionspages as pages
    p = _params()
    return [(FORMAT, [
        pages.Note("Include specified components leaves out:"),
        pages.BoolFn(INTERNAL, "Components inside the assembly", lambda: p.GetBool(INTERNAL, False),
                     lambda v: p.SetBool(INTERNAL, bool(v)), "The components that cannot be seen from outside"),
        pages.BoolFn(SMALL, "Small components", lambda: p.GetBool(SMALL, False), lambda v: p.SetBool(SMALL, bool(v)),
                     "The components with a smaller box around them than the volume below"),
        pages.NumberFn(SMALL_VOLUME, "Bounding box volume less than", "mm\u00b3", 0.001, 1e12,
                       lambda: p.GetFloat(SMALL_VOLUME, SMALL_DEFAULT), lambda v: p.SetFloat(SMALL_VOLUME, v), 3,
                       "The box around the component, in its own directions"),
        pages.BoolFn(FASTENERS, "Fasteners", lambda: p.GetBool(FASTENERS, False),
                     lambda v: p.SetBool(FASTENERS, bool(v)), "Bolts, screws, nuts, washers and the other fasteners"),
    ])]


# ============================================================================= the page
OPEN = []          # the page shown (kept alive while it is open)


def _page_class():
    import FreeCADGui as Gui
    from PySide import QtCore, QtWidgets
    from PySide.QtCore import Qt

    from . import asmevalpm, asmpm, unitspage
    KEY = Qt.UserRole

    class SaveAsPartPage(asmevalpm._Picks):
        """SolidWorks' Save Assembly as Part: what is left out, and the components with a tick on each that is saved.
        A click on a component in the view changes its tick. OK writes the part."""

        def __init__(self, doc, path):
            self.doc, self.path = doc, path
            self.comps = components(doc)
            if not self.comps:
                raise RuntimeError("Cannot export %s. It has no shown component with a body." % doc.Label)
            self.by_hand = {}               # {key of a component: ticked} for the ones changed by hand
            self.quiet = False
            rules = criteria()
            out, lay = asmpm._box("Components to Leave Out", "Save Assembly as Part", "ASSEMBLIES_NEW_PART")
            self.internal = self._rule(lay, INTERNAL, "Components inside the assembly", rules)
            self.fasteners = self._rule(lay, FASTENERS, "Fasteners", rules)
            self.small = self._rule(lay, SMALL, "Bounding box volume less than:", rules)
            self.volume = QtWidgets.QDoubleSpinBox()
            self.volume.setObjectName("FW_SaveAsPartVolume")
            unit, size = unitspage.length_unit(doc)
            self.per = size ** 3
            self.volume.setDecimals(3)
            self.volume.setRange(0.001, 1e12)
            self.volume.setSuffix(" %s\u00b3" % unit)
            self.volume.setValue(rules[SMALL_VOLUME] / self.per)
            self.volume.setKeyboardTracking(False)
            self.volume.valueChanged.connect(lambda _v: self.apply_rules())
            self.volume.setVisible(self.small.isChecked())
            self.small.toggled.connect(self.volume.setVisible)
            lay.addWidget(self.volume)
            some, lay = asmpm._box("Components to Save")
            self.tree = QtWidgets.QTreeWidget()
            self.tree.setObjectName("FW_SaveAsPartComponents")
            self.tree.setHeaderHidden(True)
            self.tree.setMinimumHeight(asmpm._rows(self.tree, 14))
            lay.addWidget(self.tree)
            self.summary = QtWidgets.QLabel("")
            self.summary.setObjectName("FW_SaveAsPartSummary")
            self.summary.setWordWrap(True)
            lay.addWidget(self.summary)
            self.form = [out, some]
            self._fill_tree()
            self.apply_rules()
            self.tree.itemChanged.connect(self._ticked)
            self.tree.itemSelectionChanged.connect(self._highlight)
            self.tree.destroyed.connect(self._gone)         # the assembly was closed with the page open
            Gui.Selection.addObserver(self, 0)              # 0: the pick as the assembly sees it, not the part's body

        def _rule(self, lay, name, text, rules):
            b = QtWidgets.QCheckBox(text)
            b.setObjectName("FW_" + name)
            b.setChecked(rules[name])
            b.toggled.connect(lambda _on: self.apply_rules())
            lay.addWidget(b)
            return b

        def _fill_tree(self):
            self.rows, groups = {}, {}
            for c in self.comps:
                under, at = self.tree, c.key[0]
                for path, name in c.parents:
                    at = c.key[0], path
                    if at not in groups:
                        groups[at] = QtWidgets.QTreeWidgetItem(under, [name])
                        groups[at].setFlags(groups[at].flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
                    under = groups[at]
                row = self.rows[c.key] = QtWidgets.QTreeWidgetItem(under, [c.name])
                row.setFlags(row.flags() | Qt.ItemIsUserCheckable)
                row.setData(0, KEY, self.comps.index(c))
                try:
                    row.setIcon(0, c.obj.ViewObject.Icon)
                except Exception as _fw_err:
                    _fw_log("asmaspart:icon", _fw_err)
            self.tree.expandAll()

        def rules(self):
            return {INTERNAL: self.internal.isChecked(), SMALL: self.small.isChecked(),
                    SMALL_VOLUME: self.volume.value() * self.per, FASTENERS: self.fasteners.isChecked()}

        def apply_rules(self):
            """Ticks what the boxes above do not leave out. A tick changed by hand stays."""
            QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                gone = {c.key for c in left_out(self.comps, self.rules())}
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            self.quiet = True
            for c in self.comps:
                on = self.by_hand.get(c.key, c.key not in gone)
                self.rows[c.key].setCheckState(0, Qt.Checked if on else Qt.Unchecked)
            self.quiet = False
            self._count()

        def _ticked(self, row, _column):
            n = row.data(0, KEY)
            if n is None or self.quiet:
                return                      # a sub-assembly: its components say it themselves
            self.by_hand[self.comps[n].key] = row.checkState(0) == Qt.Checked
            self._count()

        def saved(self):
            return [c for c in self.comps if self.rows[c.key].checkState(0) == Qt.Checked]

        def _count(self):
            self.summary.setText("%d of %d components are saved" % (len(self.saved()), len(self.comps)))

        def _highlight(self):
            """The row picked shows its component in the view."""
            rows = [r for r in self.tree.selectedItems() if r.data(0, KEY) is not None]
            self.quiet = True
            try:
                Gui.Selection.clearSelection(self.doc.Name)
                for r in rows:
                    top, path = self.comps[r.data(0, KEY)].key
                    Gui.Selection.addSelection(self.doc.Name, top, path)
            except Exception as _fw_err:
                _fw_log("asmaspart:highlight", _fw_err)
            finally:
                self.quiet = False

        def addSelection(self, doc, name, sub, pnt):
            if self.quiet or doc != self.doc.Name:
                return
            comp = self._picked(name, sub or "")
            if comp is not None:
                QtCore.QTimer.singleShot(0, lambda: self.pick(comp))

        def _picked(self, name, sub):
            best = None
            for c in self.comps:
                for path in c.paths():
                    if (sub if name == c.key[0] else "%s.%s" % (name, sub)).startswith(path) and \
                            (best is None or len(path) > len(best.path)):
                        best = c
            return best

        def pick(self, comp):
            """A component clicked in the view: its tick changes."""
            if self not in OPEN:
                return
            row = self.rows[comp.key]
            row.setCheckState(0, Qt.Unchecked if row.checkState(0) == Qt.Checked else Qt.Checked)
            self.tree.scrollToItem(row)
            self.quiet = True
            self.tree.setCurrentItem(row)
            Gui.Selection.clearSelection(self.doc.Name)
            self.quiet = False

        # ------------------------------------------------------------ OK and Cancel
        def _gone(self, *_a):
            if self in OPEN:
                OPEN.remove(self)
                self._unobserve()

        def _close(self):
            self._gone()
            Gui.Control.closeDialog()

        def accept(self):
            from . import saveas, scratchdoc
            if not scratchdoc.is_open(self.doc):
                self._close()
                return True
            if not self.saved():
                return self._say("Tick at least one component.")
            off = {c.key for c in self.comps} - {c.key for c in self.saved()}
            try:
                count = save(self.doc, self.path, CHOSEN, lambda comps: [c for c in comps if c.key not in off])
            except Exception as error:
                return self._say(str(error))
            saveas.remember_folder(self.path)
            _said(self.path, count)
            self._close()
            return True

        def _say(self, text):
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save Assembly as Part", "%s was not saved.\n\n%s"
                                          % (os.path.basename(self.path), text))
            return False

        def reject(self):
            self._close()
            return True

        def getStandardButtons(self):
            return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    return SaveAsPartPage


def _leave_edit(doc):
    """A sketch (the assembly's Layout) or feature still being edited is left first and keeps its changes, as Rebuild
    and Close do. Otherwise the OK in the corner of the view is the sketch's, and writes no part. An assembly in edit
    is only the active one: it stays."""
    import FreeCADGui as Gui
    gdoc = Gui.getDocument(doc.Name)
    obj = getattr(gdoc.getInEdit(), "Object", None)
    if obj is None or obj.TypeId == "Assembly::AssemblyObject":
        return
    gdoc.resetEdit()
    if getattr(doc, "HasPendingTransaction", False):
        doc.commitTransaction()


def open_page(doc, path):
    import FreeCADGui as Gui

    from . import asmpm
    _leave_edit(doc)
    if not asmpm.close_open():
        Gui.Control.closeDialog()
    page = _page_class()(doc, path)         # raises with what to repair
    OPEN[:] = [page]
    Gui.Control.showDialog(page)
    return page


# ============================================================================= parts saved before
class AssemblyBody:
    """A body that follows its component in the assembly (Preserve geometry references of the earlier page). New
    parts do not get it; the ones saved with it still open and follow."""

    def __init__(self, obj):
        obj.addProperty("App::PropertyXLink", PRESERVE_PROP, "Assembly", "The assembly component this body follows")
        obj.Proxy = self

    def execute(self, obj):
        comp = getattr(obj, PRESERVE_PROP, None)
        if comp is None:
            return
        from . import asmevaluate as ae
        shape = ae._shape(comp)
        if shape is not None and not shape.isNull():
            plc = shape.Placement
            obj.Shape = shape
            obj.Placement = plc         # a recompute puts the object's own Placement back on the shape

    def dumps(self):
        return None

    def loads(self, state):
        return None

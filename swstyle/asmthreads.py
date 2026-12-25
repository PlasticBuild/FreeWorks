# SPDX-License-Identifier: LGPL-2.1-or-later
"""The cosmetic threads an assembly shows: those of the tapped holes made in it, and those of its parts.

A tapped hole made in the assembly (Hole Wizard, the last part of a Hole Series, their copies in a pattern or mirror) is
cut in the assembly only, so no part has its thread. The hole keeps them itself, as an Advanced Hole does: HoleThreads,
one line for each part a thread goes through (holethreads has the lines). A line is in the part's own coordinates, so a
thread stays in its hole when the part is moved or the view is exploded. Hole Series and Propagate feature to parts put
the hole into the part file as well: the cut in the part gets the lines of that part.

The threads of the parts themselves were drawn in the part's own window only. SolidWorks shows them in the assembly too:
Overlay draws each part's threads once and shows them wherever the part stands, so a moved part costs one placement.

A hole saved before this has no list: it is worked out when nothing else is going on, and not written to the file.
Switch Mod/FreeWorks AssemblyThreads (default on). Tools > Options, Display filter, Cosmetic threads hides them all.
"""
import json
import math
from collections import namedtuple

import FreeCAD as App

from . import asmcore as ac
from . import holethreads

V = App.Vector
PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
PARAM = "AssemblyThreads"
PROP = holethreads.PROP
TOL = holethreads.TOL
KINDS = ("Wizard", "Series")
Tap = namedtuple("Tap", "radius other pitch amount end standard size name callout last taper")
# (radius: of the drilled hole; other: of the thread; amount: how deep it goes, None: all through; last: only in the last
# part the hole goes through, and as deep from where it enters that one; taper: what the radius changes per mm)
_old = {}                       # (document, feature, its ID) -> (what it was worked out for, lines): holes without the list
_waiting = []                   # such holes that wait until nothing else is going on
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def enabled():
    return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)


# --------------------------------------------------------------------------- the taps of an assembly's holes
def _wizard_tap(spec):
    """The thread the Hole Wizard's choices give, or None: no tap, or its Cosmetic thread option is off."""
    from . import asmfeature as af, asmholekinds, holespec
    pipe = spec.get("kind") == "Tapered Tap" and asmholekinds.tapered(spec)
    if not (pipe or spec.get("kind") == "Straight Tap") or holespec.thread_option(spec) != "cosmetic":
        return None
    amount = None
    if not holespec.thread_through(spec):
        amount = float(spec.get("tdepth") or 0.0) or holespec.tap_depths(spec)[1]
        if spec.get("end") == "Blind":
            amount = min(amount, af.hole_dims(spec)["depth"])
    return _tap(holespec, spec, spec, amount, bool(spec.get("thread_callout", True)), False)


def _series_tap(feat, spec):
    """The thread in the last part of a Hole Series, or None: that part gets a plain hole."""
    from . import asmfeature as af, holespec
    last = af.series_parts(feat)[1]
    if last.get("kind") != "Straight Tap":
        return None
    spec = {k: v for k, v in spec.items() if k not in ("existing", "subs")}
    tap = dict(spec, kind="Straight Tap", type="Tapped hole") if last.get("auto") else dict(spec, **last)
    tap = dict(tap, kind="Straight Tap", end="Through All")      # as series_tools has it: the same drill
    amount = float(last.get("depth") or 10.0) if last.get("end") == "Blind" else None
    return _tap(holespec, tap, tap, amount, True, True)


def _tap(holespec, spec, dims, amount, callout, last):
    from . import asmfeature as af, holedata
    major, pitch, _name = holedata.thread(spec["kind"], spec["standard"], spec["type"], spec["size"])
    name, standard, size = holespec.thread_name(spec)
    dims = af.hole_dims(dims)
    radius, taper = dims["diameter"] / 2.0, math.tan(math.radians(-dims.get("taper", 0.0)))
    if major / 2.0 <= radius + TOL:
        return None                              # the drill typed for it takes the whole thread away
    return Tap(radius, major / 2.0, pitch, amount, "Through" if amount is None else "Blind", standard, size, name, callout,
               last, taper)


def taps(feat, asm):
    """[(key, point, way out, Tap)] of the tapped holes a feature makes, in the assembly's coordinates."""
    from . import asmfeature as af, asmfpattern
    kind = getattr(feat, af.FEATURE_PROP, "")
    if kind in KINDS:
        spec = af.json_spec(feat)
        tap = (_wizard_tap(spec) if kind == "Wizard" else _series_tap(feat, spec)) if spec else None
        points = [V(p) for p in feat.Points] if tap is not None else []
        normals = [V(*n) for n in (spec.get("normals") or [])] if kind == "Wizard" else []
        if len(normals) != len(points):
            normals = [V(feat.Normal)] * len(points)
        turn = -1.0 if kind == "Wizard" and feat.Reversed else 1.0
        return [(str(i + 1), p, V(n).normalize() * turn, tap) for i, (p, n) in enumerate(zip(points, normals))
                if n.Length > 1e-9]
    if not asmfpattern.is_pattern(feat):
        return []
    seeds = [("%s:%s" % (f.Name, key), p, n, tap) for f in feat.Sources if f is not feat for key, p, n, tap in taps(f, asm)]
    return [("%d/%s" % (i + 1, key), *copied(move, p, n), tap)
            for i, move in enumerate(moves(feat, asm) if seeds else ()) for key, p, n, tap in seeds]


def moves(feat, asm):
    """Where a pattern puts its copies: ("shift", vector), ("turn", point, axis, degrees) or ("mirror", point, normal)."""
    from . import asmfpattern
    return asmfpattern._moves(feat, asmfpattern._reference(feat, asm) or V())


def copied(move, p, n):
    """(point, direction) of the copy of a hole at p along n."""
    how, *at = move
    if how == "shift":
        return p + at[0], n
    if how == "turn":
        turn = App.Rotation(at[1], at[2])
        return at[0] + turn.multVec(p - at[0]), turn.multVec(n)
    m = V(at[1]).normalize()
    return p - m * (2 * (p - at[0]).dot(m)), n - m * (2 * n.dot(m))


# --------------------------------------------------------------------------- the walls they leave in the parts
class Walls:
    """The round walls of a part as the assembly cuts it, in the part's coordinates: cylinders, and the cones of tapered
    taps. Found by their axis all at once: a plate can have hundreds of holes, and each has a thread."""

    def __init__(self, shape):
        import numpy
        self.faces, self.spans, rows = shape.Faces, {}, []
        for i, face in enumerate(self.faces):
            surface = face.Surface
            if surface.TypeId == "Part::GeomCylinder":
                rows.append((i, surface.Radius, *surface.Center, *V(surface.Axis).normalize()))
            elif surface.TypeId == "Part::GeomCone":
                rows.append((i, math.nan, *surface.Apex, *V(surface.Axis).normalize()))
        self.rows = numpy.array(rows, dtype=float).reshape(-1, 8)

    def around(self, starts, ways, radii, tapers):
        """[[wall]] for each line: the walls of its radius around it, for one with a taper the cone that closes where it
        does."""
        import numpy
        r, out = self.rows, []
        apexes = [holethreads.apex_of(radius, taper) or math.nan for radius, taper in zip(radii, tapers)]
        radii = [math.nan if taper else radius for radius, taper in zip(radii, tapers)]
        for i in range(0, len(starts), 256):
            p, d, wide, apex = (numpy.array(v[i:i + 256], dtype=float) for v in (starts, ways, radii, apexes))
            off = r[None, :, 2:5] - p[:, None, :]
            along = (off * d[:, None, :]).sum(axis=2)
            on = numpy.where(numpy.isnan(r[None, :, 1]), holethreads.same_apex(along, apex[:, None]),
                             abs(r[None, :, 1] - wide[:, None]) < TOL)
            on &= abs(abs(d @ r[:, 5:8].T) - 1.0) < 1e-9
            on &= numpy.linalg.norm(off - along[:, :, None] * d[:, None, :], axis=2) < TOL
            out += [r[row, 0].astype(int).tolist() for row in on]
        return out

    def runs(self, walls, start, direction, length=None):
        """[(from, to)] of these walls along the line, within length of start (None: to its end); walls that carry on from
        each other as one."""
        spans = []
        for i in walls:
            low, high = self._span(i, start, direction)
            low, high = max(low, 0.0), high if length is None else min(high, length)
            if high - low > TOL:
                spans.append((low, high))
        out = []
        for low, high in sorted(spans):
            if out and low <= out[-1][1] + TOL:
                out[-1][1] = max(out[-1][1], high)
            else:
                out.append([low, high])
        return out

    def _span(self, i, start, direction):
        if i not in self.spans:
            surface = self.faces[i].Surface
            axis = V(surface.Axis).normalize()
            centre = V(getattr(surface, "Apex", surface.Center))
            self.spans[i] = centre, axis, holethreads._span(self.faces[i], centre, axis)
        centre, axis, ends = self.spans[i]
        return sorted((centre + axis * t - start).dot(direction) for t in ends)


_walls = {}                     # (document, cut body) -> (its shape, Walls)


def walls_of(body):
    key, shape = (body.Document.Name, body.Name), body.Shape
    if key not in _walls or not _walls[key][0].isSame(shape):
        local = shape.copy()
        local.Placement = App.Placement()
        _walls[key] = shape, Walls(local)
    return _walls[key][1]


def _cut(asm):
    """{component name: (its cut body, assembly coordinates -> the part's)} of the components with a cut."""
    from . import asmexplode, asmfeature as af, asmsubcut
    homes = asmexplode.homes(asm)                # an exploded component has not moved
    out = {}
    for comp in af._shown(asm):
        body, top = af.cut_body(comp), asmsubcut.top(comp)
        if body is not None:
            at = homes.get(top.Name, top.Placement)
            out[comp.Name] = body, (at.multiply(comp.within()) if isinstance(comp, asmsubcut.Inner) else at).inverse()
    return out


def work_out(feat, asm, cut=None):
    """The lines of a hole or a pattern of holes."""
    found = taps(feat, asm)
    here = [[] for _tap in found]                # for each: [(how far in, part, line in the part, runs)]
    for name, (body, back) in (_cut(asm) if cut is None else cut).items() if found else ():
        walls = walls_of(body)
        ways = [(back.multVec(p), back.Rotation.multVec(n * -1)) for _key, p, n, _tap in found]
        near = walls.around([tuple(p) for p, _d in ways], [tuple(d) for _p, d in ways], [t[3].radius for t in found],
                            [t[3].taper for t in found])
        for i, on in enumerate(near):
            tap = found[i][3]
            runs = walls.runs(on, *ways[i], None if tap.last else tap.amount) if on else ()
            if runs:
                here[i].append((runs[0][0], name, ways[i], runs))
    out, taken = [], set()
    for (key, _p, _n, tap), parts in zip(found, here):
        parts.sort(key=lambda part: part[0])
        if tap.last and parts:
            first, name, way, runs = parts[-1]
            end = first + tap.amount if tap.amount is not None else runs[-1][1]
            parts = [(first, name, way, [(low, min(high, end)) for low, high in runs if low < end - TOL])]
        for _first, name, (start, direction), runs in parts:
            for low, high in runs:
                centre = start + direction * low
                ends = name, frozenset(tuple(round(x, 3) for x in p) for p in (centre, start + direction * high))
                if ends not in taken:            # (a hole placed twice, or from the other side as well)
                    taken.add(ends)
                    out.append((key, name, tap, centre, direction, low, high - low))
    lines, count, called = [], {}, set()
    for key, name, tap, centre, direction, deep, length in out:
        n = count[key, name] = count.get((key, name), 0) + 1
        text = ""
        if tap.callout and key not in called:    # one callout for a thread that goes through several parts
            text = holethreads.callout(tap.standard, tap.size, tap.name, tap.amount)
            called.add(key)
        info = {"key": "%s.%s%s" % (key, name, "" if n == 1 else ".%d" % n), "part": name,
                "centre": holethreads._round(centre), "direction": holethreads._round(direction),
                "radius": round(tap.radius + tap.taper * deep, 9), "other": round(tap.other + tap.taper * deep, 9),
                "length": round(length, 9), "pitch": round(tap.pitch, 9), "internal": True,
                "taper": round(tap.taper, 12), "standard": tap.standard,
                "size": tap.size, "end": tap.end, "callout": text}
        if text and tap.amount is not None:
            info["depth"] = round(tap.amount, 9)
        lines.append(json.dumps(info))
    return lines


# --------------------------------------------------------------------------- keeping them
def _write(obj, lines):
    if PROP not in obj.PropertiesList:
        if not lines:
            return False
        # (8 | 16: neither makes the hole to be rebuilt nor the assembly)
        obj.addProperty("App::PropertyStringList", PROP, "Hole Wizard", "The cosmetic threads of its taps", 8 | 16)
        obj.setEditorMode(PROP, 2)
    if list(getattr(obj, PROP)) == lines:
        return False
    setattr(obj, PROP, lines)
    return True


def keep(asm):
    """After the assembly's cuts were made: the lists on its holes, and on the cuts they made in the parts' files."""
    if not enabled():
        return
    from . import asmfeature as af, asmfpattern
    holes = [f for f in af.features(asm) if (getattr(f, af.FEATURE_PROP) in KINDS or asmfpattern.is_pattern(f)) and
             not af.is_suppressed(f)]
    if not holes:
        return
    cut = _cut(asm)
    for feat in holes:
        try:
            lines = work_out(feat, asm, cut)
            _write(feat, lines)
            _into_parts(feat, cut, lines)
        except Exception as error:
            _fw_log("asmthreads.py:keep", error)


def _into_parts(feat, cut, lines):
    from . import asmfeature as af
    if not (getattr(feat, "Propagate", False) or getattr(feat, af.FEATURE_PROP) == "Series"):
        return
    parts = {}
    for name, (body, _back) in cut.items():
        part = af.in_file(body)
        parts.setdefault((part.Document.Name, part.Name), (part, set()))[1].add(name)
    for part, names in parts.values():
        own = af.propagated(part.Document).get(af._cut_key(feat, write=False))
        if own is None or (PROP not in own.PropertiesList and not _changed(part.Document)):
            continue                             # a part that was cut before this is not changed for it
        found, seen = [], set()
        for line in lines:
            info = json.loads(line)
            place = tuple(round(x, 3) for x in info["centre"] + info["direction"])
            if info.pop("part") in names and place not in seen:
                seen.add(place)
                found.append(json.dumps(info))
        _write(own, found)


def _changed(doc):
    if not App.GuiUp:
        return True
    import FreeCADGui as Gui
    return bool(Gui.getDocument(doc.Name).Modified)


def forget(doc):
    """A document was closed: another one may get its name."""
    for kept in (_old, _walls, Overlay.shown):
        for key in [k for k in kept if (k if isinstance(k, str) else k[0]) == doc.Name]:
            del kept[key]


# --------------------------------------------------------------------------- reading them
def _quiet():
    """Nothing is going on that working out a size could get into (asmfeature.hole_dims makes a hole to measure it)."""
    if App.GuiUp:
        import FreeCADGui as Gui
        if Gui.Control.activeDialog():
            return False
    return not App.getActiveTransaction()


def lines(feat, asm):
    """The lines of a hole; those of one saved without them are worked out when nothing else is going on."""
    from . import asmfeature as af
    if not enabled() or af.is_suppressed(feat):
        return []
    if PROP in feat.PropertiesList:
        return list(getattr(feat, PROP))
    key = (feat.Document.Name, feat.Name, feat.ID)
    cut = _cut(asm)
    now = tuple((name, body.Shape.hashCode()) for name, (body, _back) in cut.items())
    if _old.get(key, (None,))[0] != now:
        if not _quiet():
            _waiting.append(key)
            return []
        found = []
        try:
            found = work_out(feat, asm, cut)
        except Exception as error:
            _fw_log("asmthreads.py:old file", error)
        _old[key] = now, found
    return list(_old[key][1])


class AsmThread(holethreads.HoleThread):
    """One thread of an assembly's hole. Its coordinates are those of the part it is in (part: the component)."""

    @property
    def part(self):
        return self._of("part")


def of(asm):
    """{component name: [AsmThread]} of the assembly's holes."""
    from . import asmfeature as af, asmfpattern
    out = {}
    for feat in af.features(asm):
        if getattr(feat, af.FEATURE_PROP) in KINDS or asmfpattern.is_pattern(feat):
            for line in lines(feat, asm):
                thread = AsmThread(feat, line)
                out.setdefault(thread.part, []).append(thread)
    return out


def find(feat, key):
    """The thread of that key of a hole made in an assembly, or None."""
    from . import asmfeature as af
    asm = ac.assembly_of(feat.Document) if af.is_feature(feat) else None
    return next((t for t in (AsmThread(feat, line) for line in lines(feat, asm)) if t.key == key), None) if asm else None


def _part_threads(part):
    """[(name, line, Thread)] of a part's own threads as it is built now."""
    from . import cosmeticthread
    out = []
    for thread in holethreads.every(part.Group):
        obj = holethreads.feature_of(thread)
        if cosmeticthread._Overlay.stands(obj, part):
            out.append((thread.Name, thread.ThreadInfo, thread))
    return out


def _of_cuts(asm, looked):
    """{cut body: [AsmThread]} of the parts the assembly cuts. looked: what this look at the model found already."""
    key = asm.Document.Name
    if key not in looked:
        made = of(asm)
        looked[key] = {body.Name: made[name] for name, (body, _back) in _cut(asm).items() if name in made}
    return looked[key]


def in_component(comp, target=None, looked=None):
    """[(name, line, thread)] of the threads in a component: those of its part, and those of the holes made in the
    assembly that has it. A line that has no wall any more (a later cut took it) is left out."""
    from . import asmfeature as af
    target = comp.getLinkedObject(True) if target is None else target
    if not af.is_body(target):
        return _part_threads(target) if target is not None and target.TypeId == "PartDesign::Body" else []
    found = in_component(comp, af.source(target), looked)       # (that can be cut as well, in the subassembly's file)
    asm = ac.assembly_of(target.Document)
    own = {_place(text) for _name, text, _t in found}
    for thread in _of_cuts(asm, {} if looked is None else looked).get(target.Name, ()) if asm is not None else ():
        if _place(thread.ThreadInfo) not in own:             # (a Hole Series: the part has it too)
            found.append((thread.Name, thread.ThreadInfo, thread))
    return _with_walls(target, found) if found else found


def made_in(comp):
    """[(name of the hole, its line read)] of the threads the assembly's own holes have in a component."""
    from . import asmfeature as af
    target = comp.getLinkedObject(True)
    if not af.is_body(target):
        return []
    return [(thread.hole.Label, json.loads(line)) for _name, line, thread in in_component(comp, target)
            if isinstance(thread, AsmThread)]


def _place(line):
    info = json.loads(line)
    return tuple(round(x, 3) for x in info["centre"])


def _with_walls(body, found):
    """Those of the threads whose wall is there."""
    walls, infos = walls_of(body), [json.loads(line) for _name, line, _thread in found]
    near = walls.around([i["centre"] for i in infos], [i["direction"] for i in infos], [i["radius"] for i in infos],
                        [i.get("taper", 0.0) for i in infos])
    return [f for f, info, on in zip(found, infos, near)
            if walls.runs(on, V(*info["centre"]), V(*info["direction"]), info["length"])]


# --------------------------------------------------------------------------- drawing them
def _placement(way):
    """Where the last object of a way through the assembly stands. way: components, and the number of a copy in an array."""
    at = App.Placement()
    for obj, copy in way:
        at = at.multiply(obj.Placement)
        if copy is not None:
            at = at.multiply(obj.PlacementList[copy])
    return at


def _leaves(asm):
    """[(way, component, what it shows)] of the components that are shown, down through the subassemblies."""
    out = []

    def walk(comps, way):
        for comp in comps:
            if not comp.Visibility:
                continue
            if ac.is_subassembly(comp):
                walk(ac.sub_components(comp), way + [(comp, None)])
            elif comp.TypeId == "App::Link":
                target = comp.getLinkedObject(True)
                copies = range(len(comp.PlacementList)) if comp.ElementCount else (None,)
                if target is not None and target is not comp:
                    out.extend((way + [(comp, copy)], comp, target) for copy in copies)
    walk(ac.components(asm), [(asm, None)])
    return out


def _look(asm, before):
    """([(way, component, its threads)], what each part was looked up for, {name: document}) of the assembly now. before:
    the second of these from the last look; a part that did not change since is not looked at again."""
    from . import asmfeature as af, asmgen
    out, kept, documents, looked = [], {}, {asm.Document.Name: asm.Document}, {}
    with holethreads.one_look():
        for way, comp, target in _leaves(asm):
            key, cuts, part = (target.Document.Name, target.Name), [], target
            while af.is_body(part):                  # an assembly's cut copy of the part
                cuts.append(part)
                part = af.source(part)
            for obj in cuts + [part]:
                documents[obj.Document.Name] = obj.Document
            if key not in kept:
                stamp = [asmgen.gen(part.Document)]
                for body in cuts:
                    made = _of_cuts(ac.assembly_of(body.Document), looked).get(body.Name, ())
                    stamp += [body.Shape.hashCode()] + [t.ThreadInfo for t in made]
                old = before.get(key, (None, ()))
                same = old[0] == stamp and stamp[0] >= 0
                kept[key] = stamp, old[1] if same else in_component(comp, target, looked)
            if kept[key][1]:
                out.append((way, comp, kept[key][1]))
    return out, kept, documents


def shown_in(doc):
    """[(thread, where its part stands)] of every thread the components of the document's assembly show."""
    asm = ac.assembly_of(doc) if enabled() else None
    if asm is None:
        return []
    return [(thread, _placement(way)) for way, _comp, found in _look(asm, {})[0] for _name, _line, thread in found]


class Overlay:
    """The threads in the components of an assembly, drawn over its view. One picture for each part (and each cut copy of
    it), under the placement of each component that shows it."""
    shown = {}                  # document -> the Overlay of its view

    def __init__(self, view):
        from pivy import coin
        self.view, self.root = view, coin.SoSeparator()
        self.root.setName("SWStyle_AssemblyThreads")
        pick, style, colour = coin.SoPickStyle(), coin.SoDrawStyle(), coin.SoBaseColor()
        pick.style = coin.SoPickStyle.UNPICKABLE
        style.lineWidth = 1.5
        colour.rgb = (0.25, 0.25, 0.25)
        for node in (pick, style, colour):
            self.root.addChild(node)
        view.getSceneGraph().addChild(self.root)
        self.fixed = self.root.getNumChildren()
        self.state = self.places = self.picture = None
        self.parts = []         # [(way, component, its threads)]
        self.kept = {}          # (document, what a component shows) -> (what it was looked up for, its threads)
        self.moves = []         # the placement of each, in the picture
        self.drawn = {}         # component -> [what is drawn in it]

    @classmethod
    def tick(cls, view, doc, show, shaded):
        """The picture as the document is now. Costs next to nothing while nothing changed."""
        own = cls.shown.get(doc.Name)
        asm = ac.assembly_of(doc) if show and enabled() else None
        if own is not None and (asm is None or own.view is not view):
            own.remove()
            del cls.shown[doc.Name]
            own = None
        if asm is None:
            return
        if own is None:
            own = cls.shown[doc.Name] = cls(view)
        own.update(asm, shaded)

    def remove(self):
        from . import cosmeticthread
        if cosmeticthread._alive(self.view):
            self.view.getSceneGraph().removeChild(self.root)

    def update(self, asm, shaded):
        from . import asmfeature as af, asmgen
        if self.state is not None:
            shaded0, docs, feats, kept = self.state
            if shaded0 != shaded or any(asmgen.gen(App.getDocument(n)) != g if n in App.listDocuments() else True
                                        for n, g in docs) or \
                    [getattr(f, PROP, None) for f in feats] != kept:
                self.state = None
        if self.state is None:
            del _waiting[:]
            self.parts, self.kept, documents = _look(asm, self.kept)
            docs = [(name, asmgen.gen(doc)) for name, doc in documents.items()]
            feats = af.features(asm)
            if not _waiting and all(g >= 0 for _n, g in docs):
                self.state = shaded, docs, feats, [getattr(f, PROP, None) for f in feats]
            self.draw(shaded)
            self.places = None
        try:
            places = [_placement(way) for way, _comp, _threads in self.parts]
        except IndexError:                       # an array with fewer copies than before
            self.state = None
            return
        now = [(tuple(p.Base), p.Rotation.Q) for p in places]
        if now != self.places:
            self.places = now
            for move, (base, turn) in zip(self.moves, now):
                move.translation.setValue(*base)
                move.rotation.setValue(*turn)

    def draw(self, shaded):
        """The pictures, unless they are the same as before (a rebuild that changed no thread)."""
        from pivy import coin
        from . import cosmeticthread

        def native(thread):                      # FreeCAD draws that thread's own picture itself
            return bool(shaded and not isinstance(thread, AsmThread) and cosmeticthread.native_texture(thread))
        want = [(comp.Name, [(line, native(thread)) for _name, line, thread in found]) for _way, comp, found in self.parts]
        if (shaded, want) == self.picture:
            return
        self.picture = shaded, want
        nodes, self.moves, self.drawn = {}, [], {}
        while self.root.getNumChildren() > self.fixed:
            self.root.removeChild(self.fixed)
        for (_way, comp, found), (_comp, rows) in zip(self.parts, want):
            key = tuple(rows)
            if key not in nodes:
                node, what = coin.SoSeparator(), []
                for (name, line, _thread), (_line, own) in zip(found, rows):
                    one, info = cosmeticthread._Overlay.node(coin, name, json.loads(line), App.Placement(), shaded, own)
                    node.addChild(one)
                    what.append(dict(info, name=name))
                nodes[key] = node, what
            node, what = nodes[key]
            move, sep = coin.SoTransform(), coin.SoSeparator()
            sep.addChild(move)
            sep.addChild(node)
            self.root.addChild(sep)
            self.moves.append(move)
            self.drawn.setdefault(comp.Name, []).extend(what)

# SPDX-License-Identifier: LGPL-2.1-or-later
"""Open any native drawing as FreeCAD TechDraw pages with the referenced models open and editable.

One page per sheet (sheet order kept, paper size and sheet scale kept), one DrawViewPart per view at its
position, scale and view axes, notes as annotations, center marks as cosmetic crosses, dimensions as TechDraw dimensions when the
dimension reader is installed. Each referenced model is opened once through the normal FreeWorks part
or assembly reader (editable feature tree when it can be read), and every view of that model uses it,
so editing the part updates every view. The layout read from the file is kept in the document so
Save As can write only what changed.
"""

import json
import math
import os
import re
from pathlib import Path

from . import reader
from .. import review053

META_KIND = "slddrw-general"
META_LAYOUT = "FreeWorksDrawingLayout"

TEMPLATES = {  # (w, h) mm rounded -> TechDraw template file (stock FreeCAD 1.1)
    (297, 210): "ISO/A4_Landscape_blank.svg", (210, 297): "ISO/A4_Portrait_blank.svg",
    (420, 297): "ISO/A3_Landscape_blank.svg", (594, 420): "ISO/A2_Landscape_blank.svg",
    (841, 594): "ISO/A1_Landscape_blank.svg", (1189, 841): "ISO/A0_Landscape_blank.svg",
    (279, 216): "ANSI/ANSIA_Landscape_blank.svg", (216, 279): "ANSI/ANSIA_Portrait_blank.svg",
    (432, 279): "ANSI/ANSIB_Landscape_blank.svg", (559, 432): "ANSI/ANSIC_Landscape_blank.svg",
    (864, 559): "ANSI/ANSID_Landscape_blank.svg", (1118, 864): "ANSI/ANSIE_Landscape_blank.svg",
}


def _template_path(App, size_m):
    key = (round(size_m[0] * 1000), round(size_m[1] * 1000))
    base = Path(App.getResourceDir()) / "Mod" / "TechDraw" / "Templates"
    name = TEMPLATES.get(key)
    if name and (base / name).is_file():
        return str(base / name), True
    # nearest stock template by area; the page keeps the true size in its label
    best = min(TEMPLATES.items(), key=lambda kv: abs(kv[0][0] * kv[0][1] - key[0] * key[1]))
    path = base / best[1]
    return (str(path) if path.is_file() else ""), False


def _open_once(doc, path, bridge):
    """Open one model into doc with the SOLIDWORKS bridge on or off; return (sources, how, new objects)."""
    from .. import part, assembly, swapp
    before = set(o.Name for o in doc.Objects)
    ext = path.suffix.lower()
    saved = swapp.use_solidworks
    if not bridge:
        swapp.use_solidworks = lambda: False
    try:
        if ext == ".sldasm":
            assembly.open_assembly(str(path), doc)
            how = "assembly"
        elif not bridge and ext == ".sldprt":
            how = _cached_model_part(doc, path)
        else:
            _, how = part.open_part(str(path), doc, read_tree=True)
    finally:
        swapp.use_solidworks = saved
    new = [o for o in doc.Objects if o.Name not in before]
    bodies = [o for o in new if o.TypeId == "PartDesign::Body"]
    if ext == ".sldasm":
        tops = [o for o in new if not o.InList and hasattr(o, "Shape")]
        return (_placed_components(tops) or tops or bodies or new), how, new
    tops = bodies or [o for o in new if hasattr(o, "Shape") and not o.InList]
    return tops, how, new


def _placed_components(tops):
    """An assembly's components as TechDraw sources, each at its place: the links in each top assembly's group.
    TechDraw given the Assembly object itself draws every component at its part's own origin (the links'
    placements are dropped: RT1 L00/L35/A10, all parts piled on the origin, center marks off by the placement)."""
    out = []
    for top in tops:
        if top.TypeId != "Assembly::AssemblyObject":
            return []
        out += [o for o in top.Group if o.TypeId == "App::Link" and getattr(o, "LinkedObject", None) is not None]
    return out


def _model_context(doc):
    """drawpcache r2 (second review F1): the cache key of a drawing's model also names what the drawing document
    already holds when the model opens. A fresh open's object names and origin labels depend on it (a second model's
    Origin is Origin002 / XY_Plane001, and FreeCAD's naming sees the other model's planes), so an entry made in one
    drawing gave another drawing names and labels a fresh open there does not give. Same drawing, same models in the
    same order: same key, so reopening a drawing still hits."""
    import hashlib
    import json
    held = sorted((o.Name, o.TypeId, o.Label) for o in doc.Objects)
    return "drawing:" + hashlib.sha256(json.dumps(held).encode("utf-8")).hexdigest()[:24]


def _cached_model_part(doc, path):
    """drawpcache r1 (post-release): a drawing's part model is merged from the part cache when the same bytes were
    rebuilt before by the same code and FreeCAD (partcache r1c key rules, plus context "drawing"); otherwise it is
    rebuilt as before and offered to the cache, which stores it only when any fresh open would give the same."""
    import time
    import FreeCAD as App
    from .. import part, partcache, assembly
    k = parts = None
    if partcache.drawings_enabled():
        try:
            k, parts = partcache.key(str(path), None, True, context=_model_context(doc))
            partcache._trace("key %s %s (drawing)" % (k[:12], path))
            hit = partcache.load(doc, k)
            if hit is not None:
                partcache.replay(doc, str(path), k, hit[0])
                doc.recompute()
                assembly._merged_bodies(doc, hit[0])
                return hit[1]
        except Exception as exc:
            App.Console.PrintLog("Drawing import: part cache not used for %s (%s)\n" % (path.name, exc))
            partcache._trace("not used %s: %r" % (path.name, exc))
            k = None
    if k is None:
        _, how = part.open_part(str(path), doc, read_tree=True)
        return how
    before = set(o.Name for o in doc.Objects)
    t0 = time.monotonic()
    with partcache.watch_budget() as budget, partcache.watch_side_effects(doc) as effects:
        _, how = part.open_part(str(path), doc, read_tree=True)
    new = [o for o in doc.Objects if o.Name not in before]
    partcache.store(new, k, parts, how, budget, effects, seconds=time.monotonic() - t0)
    return how


def _remove(doc, objects):
    for o in reversed(objects):
        try:
            doc.removeObject(o.Name)
        except Exception:
            pass


_OPEN_NOTES = {}   # model path -> why SOLIDWORKS could not open it (fidelity D1), read once by open_drawing


def _open_model(doc, path):
    """Open a referenced model into doc. The native reader goes first (a drawing must open without
    SOLIDWORKS, and a failing COM session must not cost the editable tree); SOLIDWORKS is asked only when
    the native reader could not rebuild the tree, and its failure keeps the native result."""
    import FreeCAD as App
    from .. import swapp
    sources, how, new = _open_once(doc, path, bridge=False)
    if how in ("tree", "assembly") or not swapp.use_solidworks():
        return sources, how, new
    _remove(doc, new)
    try:
        sources, how, new = _open_once(doc, path, bridge=True)
        if how == "tree":
            return sources, how, new
        _remove(doc, new)
    except Exception as exc:
        App.Console.PrintLog("Drawing import: SOLIDWORKS could not open %s (%s); native result kept\n"
                             % (path.name, exc))
        _OPEN_NOTES[str(path)] = "SOLIDWORKS could not open it either: %s" % exc
    return _open_once(doc, path, bridge=False)


def open_drawing(path, layout=None):
    from .mfc import renumber
    with renumber.walk_once():   # drawingopen r1: the Definition stream is walked once for the whole open
        return _open_drawing(path, layout)


def _open_drawing(path, layout=None):
    import FreeCAD as App
    import TechDraw  # noqa: F401  (registers the TechDraw types)
    from .. import doc_name

    from . import install_gemini_dims
    install_gemini_dims()
    path = Path(path)
    layout = layout or reader.read(path)
    try:   # each turned view's angle, for the center marks' sheet points (drwcensus r5: W70 / W71)
        from . import viewrot
        from ..sldasm import container
        if viewrot.ENABLED:
            definition = container.read(str(path)).get("Contents/Definition")
            layout["_turns"] = {v["name"]: a for v in layout["views"] if v.get("position")
                                for a in [_view_turn(definition, v)] if a}
    except Exception as exc:
        layout["_turns"] = {}
        layout["_turns_error"] = str(exc)
    doc = App.newDocument(doc_name(path.stem))
    try:
        models = {}
        warnings = list(layout["warnings"])
        for v in layout["views"]:
            model = reader.find_model(path, v)
            v["model_found"] = str(model) if model else ""
            if model is None:
                warnings.append("View %r: model %r not found beside the drawing" % (v["name"], v["model_file"]))
                continue
            key = str(model).casefold()
            if key not in models:
                sources, how, new = _open_model(doc, model)
                models[key] = {"path": str(model), "sources": sources, "how": how,
                               "objects": [o.Name for o in new]}
                why = _OPEN_NOTES.pop(str(model), None)
                if how not in ("tree", "assembly"):
                    warnings.append("Model %s opened without its feature tree (%s%s)"
                                    % (model.name, how, "; " + why if why else ""))
                for o in new:
                    if hasattr(o, "Visibility"):
                        o.Visibility = False
        pages = {}
        for i, s in enumerate(layout["sheets"]):
            page = doc.addObject("TechDraw::DrawPage", "Sheet%d" % (i + 1))
            page.Label = s["name"]
            template = doc.addObject("TechDraw::DrawSVGTemplate", "Template%d" % (i + 1))
            tpath, exact = _template_path(App, s["size"])
            if tpath:
                template.Template = tpath
            if not exact:
                warnings.append("Sheet %r: no stock template for %.0f x %.0f mm; nearest used"
                                % (s["name"], s["size"][0] * 1000, s["size"][1] * 1000))
            page.Template = template
            page.Scale = s["scale"]
            page.ProjectionType = "Third angle"
            _mark_standard(page)
            pages[s["name"]] = page
        _mark_units(pages, layout)
        made = {}
        # plain views first: detail and section views are built on their parent view
        order = sorted(layout["views"], key=lambda v: v.get("kind") in ("detail", "section", "alternate"))
        for v in order:
            page = pages.get(v["sheet"])
            m = models.get((v.get("model_found") or "").casefold())
            if page is None:
                continue
            if not v.get("direction") or not v.get("x_direction") or not v.get("position") or not v.get("scale"):
                warnings.append("View %r (%s) is not shown: its layout could not be read"
                                % (v["name"], v.get("kind") or "unknown kind"))
                continue
            parent = made.get(v.get("parent"))
            view = _special_view(doc, v, parent, m, warnings) if parent is not None else None
            if view is None:
                view = doc.addObject("TechDraw::DrawViewPart", "View")
                if m:
                    view.Source = m["sources"]
                view.Direction = App.Vector(*v["direction"])
                view.XDirection = App.Vector(*v["x_direction"])
            view.Label = v["name"]
            view.ScaleType = "Custom"
            view.Scale = v["scale"]
            page.addView(view)
            view.X = v["position"][0] * 1000
            view.Y = v["position"][1] * 1000
            made[v["name"]] = view
            v["object"] = view.Name
            if v.get("kind") == "alternate":
                _alternate_view(view, v, parent, warnings, m)
        from . import annshow
        balloon_notes = annshow.place(doc, layout, pages, warnings)
        from . import notefmt
        try:   # a note whose leader SOLIDWORKS turned off keeps the leader's points: not drawn (drw-noteleader-02 N01)
            with open(path, "rb") as fh:
                leaders_off = notefmt.leaders_off(fh.read())
        except Exception:
            leaders_off = set()
        for n in layout["notes"]:
            if n.get("record") in balloon_notes:
                n["balloon"] = True   # drawn with its circle and leader by annshow
                continue
            page = pages.get(n["sheet"]) or next(iter(pages.values()), None)
            if page is None or n["position"] is None:
                continue
            note = doc.addObject("TechDraw::DrawViewAnnotation", "Note")
            note.Label = "Note " + n["text"][:20]
            note.Text = n["text"].split("\n")
            page.addView(note)
            note.X = n["position"][0] * 1000
            note.Y = n["position"][1] * 1000
            n["object"] = note.Name
            if n.get("attach") is not None and n["text"] not in leaders_off:
                try:
                    annshow.note_leader(doc, layout, page, note, n)
                except Exception as exc:  # the note itself is what matters
                    n.pop("leader", None)
                    warnings.append("Note %r: its leader is not shown (%s)" % (n["text"][:20], exc))
        doc.recompute()
        _wait_for_views(made, layout)   # drwwait r1: in the GUI the views' lines come from a background thread
        _center_marks(doc, layout, made, warnings)
        _center_lines(layout, made, warnings)
        _dimensions(doc, layout, made, warnings)
        try:   # each dimension's text as opened, for a Save As of text edits (dimtextsave, off until measured)
            from . import dimtextsave
            dimtextsave.record(doc, layout)
        except Exception:
            pass
        from . import dimhide
        for d in layout["dimensions"]:   # hidden as opened: Save As compares against this (dimhide)
            obj = doc.getObject(d.get("object") or "")
            if obj is not None and not getattr(obj, "Visibility", True):
                d["hidden"] = True
        if dimhide.ENABLED:   # dimensions SOLIDWORKS keeps hidden open hidden (drw-dimdel-02 X05 / X06)
            try:
                from ..sldasm import container
                gone = dimhide.hidden(container.read(str(path)).get("Contents/Definition"))
                for d in layout["dimensions"]:
                    obj = doc.getObject(d.get("object") or "")
                    if obj is not None and (d.get("view"), d.get("name")) in gone:
                        obj.Visibility = False
                        d["hidden"] = True
            except Exception as exc:
                warnings.append("Hidden dimensions may be shown (%s)" % exc)
        from . import viewhide
        if viewhide.ENABLED:   # views SOLIDWORKS keeps hidden open hidden (drwprops-w02-c W67)
            try:
                from ..sldasm import container
                definition = container.read(str(path)).get("Contents/Definition")
                for v in layout["views"]:
                    obj = doc.getObject(v.get("object") or "")
                    if obj is not None and v.get("position") and viewhide.is_hidden(definition, v):
                        obj.Visibility = False
            except Exception as exc:
                warnings.append("Hidden views may be shown (%s)" % exc)
        from . import viewrot
        if viewrot.ENABLED:    # views SOLIDWORKS keeps rotated open rotated (drwprops-w02-c W69)
            # the turns read once above (_view_turn: viewrot.angle, or the front-view layout's turn, drwcensus r6:
            # W70 / W71); one view that does not turn leaves the others turned (r6 review N1, N2)
            if layout.get("_turns_error"):
                warnings.append("Rotated views may open unrotated (%s)" % layout["_turns_error"])
            for v in layout["views"]:
                a = (layout.get("_turns") or {}).get(v["name"])
                obj = doc.getObject(v.get("object") or "") if a else None
                if obj is None:
                    continue
                try:
                    obj.Rotation = math.degrees(a)
                except Exception as exc:
                    warnings.append("View %s may open unrotated (%s)" % (v["name"], exc))
        try:   # what each view, note, sheet and balloon had when opened, and each view's display style (saveguard)
            from . import saveguard
            source_bytes = path.read_bytes()
            saveguard.record(doc, layout, source_bytes)
        except Exception as exc:
            source_bytes = None
            warnings.append("Some edits may not be checked on Save As (%s)" % exc)
        layout["warnings"] = warnings
        layout["models"] = list(models.values())
        doc.Meta = {**doc.Meta, "FreeWorksSource": str(path.resolve()), "FreeWorksSourceKind": META_KIND,
                    META_SHA: _sha256(path), META_LAYOUT: json.dumps(_storable(layout))}
        remember_models(doc)
        if source_bytes is not None:
            _settle_later(doc, layout, source_bytes)
        try:
            from . import sympm         # double-click a symbol: its PropertyManager (off unless SymbolTextEdit)
            sympm.hook()
        except Exception as exc:
            App.Console.PrintLog("FreeCAD: symbol PropertyManager: %s\n" % exc)
        if warnings:
            text = "%s opened. Notes:\n\n%s" % (path.name, "\n".join(warnings))
            try:
                from .. import tell
            except ImportError:
                App.Console.PrintWarning(text + "\n")
            else:
                tell(text, icon="warning")
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


SETTLE_MS = (300, 1000, 2500, 5000)   # the GUI's restyle timers of new views (labels retry for about 3 s)


def _undo_mark(doc):
    return int(getattr(doc, "UndoCount", 0) or 0), bool(getattr(doc, "HasPendingTransaction", False))


DRAWING_STANDARD = "ISO"


def _mark_standard(page):
    """isodims r1: the drafting standard an opened SOLIDWORKS drawing is taken to have. The file's standard is not read
    yet (its detailing record moISO_c is the same in all 39 test drawings), and every SOLIDWORKS drawing checked
    (SW read drwlook055) is ISO; until now the sheet's Third angle projection made FreeCAD take it as ANSI, so its
    dimensions broke the dimension line and diameters got a shoulder. Marked as already applied, so Document
    Properties OK does not flip the views. Switch Mod/FreeWorks/SolidWorksFiles DrawingAssumeISO (on;
    off = as before: the standard follows the projection). drwunits r1: the sheet is First angle, as every
    SOLIDWORKS ISO drawing read (switch DrawingFirstAngle, on)."""
    try:
        from .. import params
        if not params().GetBool("DrawingAssumeISO", True):
            return
        if "SWDraftStandard" not in page.PropertiesList:
            page.addProperty("App::PropertyString", "SWDraftStandard", "FreeCAD", "drafting standard last applied")
        page.SWDraftStandard = DRAWING_STANDARD
        if params().GetBool("DrawingFirstAngle", True):
            # drwunits r1: SOLIDWORKS ISO sheets are First angle (SW read drwstd055: all 6 drawings); the views
            # keep their places (opened projected views are plain views), only the sheet's projection changes
            page.ProjectionType = "First angle"
    except Exception as exc:
        import FreeCAD as App
        App.Console.PrintLog("FreeCAD: drawing standard: %s\n" % exc)


# drwunits r1: the length unit the drawing shows, from its own dimensions: the number SOLIDWORKS drew ("4.72") over
# the dimension's value in metres (0.12). SW read drwstd055: every test drawing is IPS (.12 in), and FreeCAD showed
# them in mm (120 where SOLIDWORKS shows 4.72).
UNIT_RATIOS = (("in", 1000.0 / 25.4), ("mm", 1000.0), ("cm", 100.0), ("m", 1.0))
_NUMBER = re.compile(r"[-+]?\d+(?:[.,]\d+)?")


def shown_unit(layout):
    """"in", "mm", "cm" or "m": the unit most of the drawing's length dimensions are shown in, None when none tells."""
    votes = {}
    for d in layout.get("dimensions", []):
        if d.get("kind") not in ("linear", "diameter", "radius", "distance"):
            continue
        try:
            value = float(d.get("value") or 0.0)
        except (TypeError, ValueError):
            continue
        text = re.sub(r"<[^>]*>", " ", str(d.get("text") or ""))
        text = text.split("STACK")[0]
        m = _NUMBER.search(text)
        if value <= 1e-9 or m is None:
            continue
        shown = float(m.group(0).replace(",", "."))
        if shown <= 0:
            continue
        ratio = shown / value
        for unit, k in UNIT_RATIOS:
            places = len(m.group(0).split(".")[1]) if "." in m.group(0) else 0
            if abs(shown - value * k) <= 0.51 * 10.0 ** -places + 1e-9:     # within the shown rounding
                votes[unit] = votes.get(unit, 0) + 1
                break
    return max(votes, key=votes.get) if votes else None


IMPERIAL_DECIMAL = "Imperial decimal (in, lb)"


_REDRAW = []


def _redraw_dims(doc):
    for o in doc.Objects:
        if o.TypeId == "TechDraw::DrawViewDimension":
            try:
                o.recompute()           # drawn again in the unit system now in force (no touch, no undo step)
            except Exception as exc:
                import FreeCAD as App
                App.Console.PrintLog("FreeCAD: dimension redraw %s: %s\n" % (o.Name, exc))


def _on_window(_window):
    """drwunits r2: FreeCAD formats a dimension in the ACTIVE document's unit system when it is drawn, so a drawing
    redrawn while an mm part is in front (a model change) keeps mm text after you go back to it (seen on 26.3:
    120.00 instead of 4.72). Going back to a window of a drawing with its own unit system draws its dimensions
    again, once FreeCAD has switched to that unit system. Switch Mod/FreeWorks/SolidWorksFiles DrawingUnitsRedraw."""
    try:
        import FreeCAD as App
        import FreeCADGui as Gui
        from .. import params
        from PySide import QtCore
        if not params().GetBool("DrawingUnitsRedraw", True):
            return
        gdoc = Gui.activeDocument()
        doc = gdoc.Document if gdoc is not None else None
        if doc is None or getattr(doc, "UnitSystem", IMPERIAL_DECIMAL) != IMPERIAL_DECIMAL:
            return
        if not any(o.TypeId == "TechDraw::DrawViewDimension" for o in doc.Objects):
            return
        name = doc.Name
        QtCore.QTimer.singleShot(0, lambda: name in App.listDocuments() and _redraw_dims(App.getDocument(name)))
    except Exception as exc:
        import FreeCAD as App
        App.Console.PrintLog("FreeCAD: drawing units redraw: %s\n" % exc)


def _install_units_redraw():
    import FreeCAD as App
    if _REDRAW or not getattr(App, "GuiUp", False):
        return
    try:
        import FreeCADGui as Gui
        area = Gui.getMainWindow().centralWidget()
        area.subWindowActivated.connect(_on_window)
        _REDRAW.append(area)
    except Exception as exc:
        App.Console.PrintLog("FreeCAD: drawing units redraw hook: %s\n" % exc)


def _mark_units(pages, layout):
    """drwunits r1: an opened drawing whose dimensions are shown in inches gets FreeCAD's Imperial decimal unit system
    (the document's own: Document Properties > Units then reads IPS), so TechDraw draws its dimensions in inches as
    SOLIDWORKS does (4.72, not 120). Only "in" is marked (mm is FreeCAD's default).
    Switch Mod/FreeWorks/SolidWorksFiles DrawingShownUnits (on)."""
    try:
        from .. import params
        if not params().GetBool("DrawingShownUnits", True) or not pages:
            return
        if shown_unit(layout) != "in":
            return
        doc = list(pages.values())[0].Document
        if "UnitSystem" in doc.PropertiesList and IMPERIAL_DECIMAL in doc.getEnumerationsOfProperty("UnitSystem"):
            doc.UnitSystem = IMPERIAL_DECIMAL
            _install_units_redraw()
    except Exception as exc:
        import FreeCAD as App
        App.Console.PrintLog("FreeCAD: drawing units: %s\n" % exc)


def _settle_later(doc, layout, source_bytes):
    """In the GUI, Document Properties and System Options restyle new views a moment after they are made (a section
    or detail view's label, a section's hatch, the edge display of System Options), and the drawing reader's views
    are new to them. Save As compares against what each item had when opened, so an unchanged drawing was refused
    (RtPlate-W00-resave, RC1). What was recorded at open is recorded again once those timers have run, as long as
    the user has not edited the drawing yet (no undo step since it opened) and it was not saved meanwhile. The
    file's own view display styles are shown again by the re-record (saveguard.record)."""
    import FreeCAD as App
    if not getattr(App, "GuiUp", False):
        return
    try:
        from PySide import QtCore
    except ImportError:
        return
    dname, mark, sha = doc.Name, _undo_mark(doc), doc.Meta.get(META_SHA)
    for ms in SETTLE_MS:
        QtCore.QTimer.singleShot(ms, lambda: _settle(dname, layout, source_bytes, mark, sha))


def _settle(dname, layout, source_bytes, mark, sha):
    import FreeCAD as App
    try:
        doc = App.listDocuments().get(dname)
        if doc is None or doc.Meta.get(META_SHA) != sha or META_LAYOUT not in doc.Meta:
            return                         # closed, or saved / reopened since
        if _undo_mark(doc) != mark:
            return                         # the user has edited: what they changed must stay a change
        from . import saveguard
        saveguard.record(doc, layout, source_bytes)
        try:   # each dimension's text as it shows now (the stored layout: it carries the models' shape keys)
            from . import dimtextsave
            stored = json.loads(doc.Meta[META_LAYOUT])
            dimtextsave.record(doc, stored, settle=True)   # dimsettle r1: an edit made meanwhile stays an edit
            doc.Meta = {**doc.Meta, META_LAYOUT: json.dumps(stored)}
        except Exception:
            pass
    except Exception as exc:
        App.Console.PrintLog("FreeCAD: drawing re-record after the GUI restyle: %s\n" % exc)


def _alternate_view(view, v, parent, warnings, model=None):
    """A SOLIDWORKS Alternate Position view: the same assembly in another configuration, drawn over its parent
    view. Each component is copied (Part::Feature "AltPos_<component>", hidden) and moved from its default
    placement to the configuration's (altpos.deltas); the view shows the copies. When the placements cannot be
    read or a component cannot be matched, the view is kept hidden (it would sit exactly on its parent)."""
    import FreeCAD as App
    for prop, value, doc_ in (("SWAlternateOf", parent.Name if parent is not None else "", "Alternate Position of"),
                              ("SWAltConfiguration", v.get("configuration") or "", "Assembly configuration")):
        if prop not in view.PropertiesList:
            view.addProperty("App::PropertyString", prop, "FreeCAD", doc_)
        setattr(view, prop, value)
    why = None
    path = (model or {}).get("path") or ""
    if not path.lower().endswith(".sldasm"):
        why = "its model is not an assembly"
    else:
        from . import altpos
        try:
            moves, why = altpos.deltas(path, v.get("configuration") or "")
        except Exception as exc:
            moves, why = None, "the configuration placements could not be read (%s)" % exc
        if moves is not None:
            sources = list(parent.Source) if parent is not None else []
            plan = []
            for src in sources:
                comp = altpos.match_component(src.Label, list(moves))
                if comp is None or not hasattr(src, "Shape"):
                    why = "component %r was not matched in the assembly" % src.Label
                    break
                plan.append((src, comp))
            if why is None and not plan:
                why = "its parent view shows no model"
            if why is None:
                copies = []
                for src, comp in plan:
                    shape = src.Shape.copy()
                    shape.transformShape(App.Matrix(*[x for row in moves[comp] for x in row]))
                    c = view.Document.addObject("Part::Feature", "AltPos")
                    c.Label = "AltPos_%s" % comp
                    c.Shape = shape
                    c.Visibility = False
                    copies.append(c)
                view.Source = copies
                return
    view.Visibility = False
    warnings.append("Alternate Position view %r (configuration %r) is kept but hidden: %s"
                    % (v["name"], v.get("configuration"), why))


def _special_view(doc, v, parent, model, warnings):
    """TechDraw detail / section view for a SOLIDWORKS detail / section view, or None for a plain view."""
    import FreeCAD as App
    kind = v.get("kind")
    if kind == "detail" and v.get("detail"):
        d = v["detail"]
        view = doc.addObject("TechDraw::DrawViewDetail", "Detail")
        view.BaseView = parent
        view.Source = parent.Source
        view.Direction = parent.Direction
        view.XDirection = parent.XDirection
        # anchor: parent view frame, model mm from the parent view centre (TechDraw centres views the same way)
        view.AnchorPoint = App.Vector(d["anchor"][0] * 1000, d["anchor"][1] * 1000, 0)
        view.Radius = d["radius"] * 1000
        if d.get("letter"):
            view.Reference = d["letter"]
        return view
    if kind == "section" and v.get("section"):
        s = v["section"]
        x = App.Vector(parent.XDirection)
        look = App.Vector(parent.Direction)
        up = look.cross(x)
        (ax, ay), (bx, by) = s["points"]
        along = x * (bx - ax) + up * (by - ay)
        if along.Length < 1e-12:
            return None
        along.normalize()
        normal = along.cross(look)
        normal.normalize()
        direction = App.Vector(*v["direction"])
        if normal.dot(direction) < 0:
            normal = normal * -1
        centre = App.Vector()
        shapes = [o.Shape for o in (model or {}).get("sources", []) if hasattr(o, "Shape") and not o.Shape.isNull()]
        if shapes:
            box = shapes[0].BoundBox
            for sh in shapes[1:]:
                box.add(sh.BoundBox)
            centre = box.Center
        # a point of the cut line: parent view frame offsets from the model's box centre (TechDraw and
        # SOLIDWORKS both centre a view on it)
        origin = centre + x * (ax * 1000) + up * (ay * 1000)
        view = doc.addObject("TechDraw::DrawViewSection", "Section")
        view.BaseView = parent
        view.Source = parent.Source
        view.SectionNormal = normal
        view.SectionOrigin = origin
        view.Direction = direction
        view.XDirection = App.Vector(*v["x_direction"])
        if s.get("letter"):
            view.SectionSymbol = s["letter"]
        return view
    return None


def _storable(layout):
    keep = {k: layout[k] for k in ("source", "name", "active_sheet", "references", "warnings")}
    keep["sheets"] = [{k: s[k] for k in ("name", "size", "scale", "scale_ratio", "paper_code", "record")}
                      for s in layout["sheets"]]
    keep["views"] = [{k: v.get(k) for k in ("name", "sheet", "kind", "orientation", "position", "scale",
                                            "direction", "x_direction", "record", "exact", "object",
                                            "model_found", "model_file", "parent")} for v in layout["views"]]
    keep["notes"] = [{k: n.get(k) for k in ("text", "position", "record", "sheet", "exact", "object", "balloon",
                                            "leader", "view_label")}
                     for n in layout["notes"]]
    keep["symbols"] = [{k: a.get(k) for k in ("name", "kind", "record", "sheet", "position", "view", "object", "xy",
                                              "leader", "attach", "texts", "label", "symbol", "tolerance", "datums",
                                              "text", "origin_xy")}
                       for a in layout.get("symbols", [])]
    keep["tables"] = [{k: t.get(k) for k in ("name", "kind", "record", "sheet", "anchor", "object", "xy", "spreadsheet",
                                             "cell_texts")}
                      for t in layout.get("tables", [])]
    keep["dimensions"] = [{k: d.get(k) for k in ("name", "kind", "value", "text_xy", "view", "driven", "object",
                                                   "format_spec", "arbitrary", "hidden")}
                          for d in layout["dimensions"]]
    keep["center_marks"] = [{k: c.get(k) for k in ("name", "model", "position", "record", "sheet", "view", "object",
                                                    "snapped", "ends")} for c in layout.get("center_marks", [])]
    keep["center_lines"] = [{k: c.get(k) for k in ("name", "view", "record", "object", "tag", "edges_shown")}
                            for c in layout.get("center_lines", [])]
    # what open_drawing showed as each view's label letter (detail / section), for annsave.refusals
    for v, k in zip(layout["views"], keep["views"]):
        k["letter"] = (v.get("detail") or v.get("section") or {}).get("letter")
    keep["models"] = [{"path": m["path"], "how": m["how"], "objects": m["objects"],
                       "sources": [o.Name for o in m["sources"]]} for m in layout.get("models", [])]
    return keep


# SOLIDWORKS center mark display, as its API reports it on the ladder drawings (annladder050 read of drw-ladder-02:
# all 98 marks): Size 2.5 mm, Gap 2.5 mm, ShowLines (extended lines) on, centerline font. Drawn here as a cross
# of 2 x 1.25 mm arms on the page plus extended lines from 1.25 + 2.5 mm out to 2.5 mm past the circle.
CENTER_MARK_MM = 2.5
CENTER_GAP_MM = 2.5
CENTER_SNAP_MM = 0.5  # page distance between the stored edge point and a circle of the view
THIN, CENTERLINE = (1, 0.18), (4, 0.13)  # TechDraw cosmetic line (style, weight): continuous, dash-dot


def _view_circles(view):
    out = []
    for i in range(100000):
        try:
            e = view.getEdgeByIndex(i)
        except Exception:
            break
        c = getattr(e, "Curve", None)
        if c is not None and hasattr(c, "Radius") and hasattr(c, "Center"):
            out.append((c.Center.x, c.Center.y, c.Radius))
    return out


def _mark_lines(cx, cy, r, s):
    """Cosmetic lines of one center mark, view units: the small cross and the four extended lines."""
    h, g, ext = CENTER_MARK_MM / 2 / s, CENTER_GAP_MM / s, CENTER_GAP_MM / s
    lines = [((cx - h, cy), (cx + h, cy), THIN), ((cx, cy - h), (cx, cy + h), THIN)]
    if r + ext > h + g:
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            lines.append(((cx + dx * (h + g), cy + dy * (h + g)), (cx + dx * (r + ext), cy + dy * (r + ext)), CENTERLINE))
    return lines


def _axes(view):
    import FreeCAD as App
    z = App.Vector(view.Direction)
    x = App.Vector(view.XDirection)
    return x, z.cross(x)


def _view_turn(definition, view):
    """The view's turn on the sheet (radians, counter-clockwise), 0.0 unturned, None when it does not read. As
    dimadd's reader (drwrot-w01: first moUnitComponent_c byte +99 is 1 in a turned view; the angle is the second
    one's double at +1009, viewrot.angle, or at +865 on SOLIDWORKS's front-view layout)."""
    try:
        return _view_turn_read(definition, view)
    except Exception:   # one view that does not read leaves the others (r6 review N1)
        return None


def _view_turn_read(definition, view):
    import struct
    from . import viewrot
    try:
        _drp, (ua, ub), _arp = viewrot._objects(definition, view)
    except viewrot.RotateRefused:
        return None
    if definition[ua + 99] == 0:
        return 0.0
    if definition[ua + 99] != 1:
        return None
    a = viewrot.angle(definition, view)
    if a:
        return a
    cands = [struct.unpack_from("<d", definition, ub + k)[0] for k in (865, 1009) if ub + k + 8 <= len(definition)]
    cands = [c for c in cands if c == c and 1e-9 < abs(c) <= 2 * math.pi + 1e-9]
    return cands[0] if len(cands) == 1 else None


def _snap(view, lx, ly, s):
    import math
    near = sorted((abs(math.hypot(cx - lx, cy - ly) - r), cx, cy, r) for cx, cy, r in _view_circles(view))
    return near[0][1:] if near and near[0][0] * s <= CENTER_SNAP_MM else None


CENTER_FOLLOW_DEG = 1.0   # cmfollow r1: the stored edge point must sit at its stored edge angle about the new circle


def _follow(view, lx, ly, t):
    """cmfollow r1. A SOLIDWORKS center mark is tied to its circle edge, so when the model changed after the drawing
    was saved (a bigger or smaller hole or cylinder) SOLIDWORKS shows the mark on the changed circle. The file keeps
    only a point on the old circle and its edge parameter t (the angle of that point about the old centre), so the
    old centre lies on the line from the point back along that angle. A view circle is taken when the point sits at
    angle t about its centre (within CENTER_FOLLOW_DEG) and between half and twice its radius from it; the nearest
    such circle (radius closest to the point's distance) wins. None when no circle fits (a turned or mirrored view
    never fits: the mark stays out, as before). Switch Mod/FreeWorks/SolidWorksFiles CenterMarkFollowCircle (on)."""
    try:
        from .. import params
        if t is None or not params().GetBool("CenterMarkFollowCircle", True):
            return None
    except Exception:
        return None
    best = None
    for cx, cy, r in _view_circles(view):
        d = math.hypot(lx - cx, ly - cy)
        if r <= 0 or not (0.5 * r <= d <= 2.0 * r):
            continue
        a = math.atan2(ly - cy, lx - cx)
        off = abs((a - t + math.pi) % (2 * math.pi) - math.pi)
        if math.degrees(off) > CENTER_FOLLOW_DEG:
            continue
        key = abs(d - r)
        if best is None or key < best[0]:
            best = (key, cx, cy, r)
    return best[1:] if best else None


CENTER_LINE_EXT_MM = 2.0   # SOLIDWORKS's drawn center line runs 2 mm past its edges (ann-ladder A03, 4 lines)


def _straight_edges(view):
    out = []
    for i in range(100000):
        try:
            e = view.getEdgeByIndex(i)
        except Exception:
            break
        c = getattr(e, "Curve", None)
        if c is not None and "Line" in getattr(c, "TypeId", "") and len(e.Vertexes) == 2:
            p, q = e.Vertexes[0].Point, e.Vertexes[1].Point
            out.append((i, (p.x, p.y), (q.x, q.y)))
    return out


def _edge_pair(edges, wanted, tol):
    """Indices (i, j) of the two view edges that are the two wanted segments (view units) moved by one common
    shift of at most tol, either way round and with y either way up; None if there is no such pair. When no pair
    matches end to end, a view edge may be part of its wanted segment (on it, at least half its length): TechDraw
    splits an edge where another body's edge lies along it (RT1 L00/L35/A10 View2: the block's bottom edge on the
    plate's top edge), SOLIDWORKS keeps it whole."""
    for part in (False, True):
        hit = _edge_pair_once(edges, wanted, tol, part)
        if hit is not None:
            return hit
    return None


def _edge_pair_once(edges, wanted, tol, part):
    def same(e, w, flip, t):
        (_i, p, q), (a, b) = e, w
        a = (a[0] + t[0], a[1] * flip + t[1]); b = (b[0] + t[0], b[1] * flip + t[1])
        near = lambda u, v: abs(u[0] - v[0]) <= 1e-3 and abs(u[1] - v[1]) <= 1e-3  # noqa: E731  (mm)
        if (near(p, a) and near(q, b)) or (near(p, b) and near(q, a)):
            return True
        if not part:
            return False
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        if L < 1e-9 or math.hypot(q[0] - p[0], q[1] - p[1]) < L / 2:
            return False
        ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
        for u in (p, q):
            along = (u[0] - a[0]) * ux + (u[1] - a[1]) * uy
            off = abs((u[0] - a[0]) * uy - (u[1] - a[1]) * ux)
            if off > 1e-3 or along < -1e-3 or along > L + 1e-3:
                return False
        return True
    best = None
    for flip in (1, -1):
        w1, w2 = wanted
        for order in ((w1, w2), (w2, w1)) if part else ((w1, w2),):
            u1, u2 = order
            m1 = ((u1[0][0] + u1[1][0]) / 2, (u1[0][1] + u1[1][1]) / 2 * flip)
            for e1 in edges:
                # the shift: from the edge that matches end to end (its midpoint)
                t = ((e1[1][0] + e1[2][0]) / 2 - m1[0], (e1[1][1] + e1[2][1]) / 2 - m1[1])
                if math.hypot(*t) > tol or not _whole(e1, u1, flip, t):
                    continue
                for e2 in edges:
                    if e2[0] != e1[0] and same(e2, u2, flip, t):
                        if best is None or math.hypot(*t) < best[0]:
                            best = (math.hypot(*t), e1[0], e2[0]) if order[0] is w1 else (math.hypot(*t), e2[0], e1[0])
    return best[1:] if best else None


def _whole(e, w, flip, t):
    (_i, p, q), (a, b) = e, w
    a = (a[0] + t[0], a[1] * flip + t[1]); b = (b[0] + t[0], b[1] * flip + t[1])
    near = lambda u, v: abs(u[0] - v[0]) <= 1e-3 and abs(u[1] - v[1]) <= 1e-3  # noqa: E731  (mm)
    return (near(p, a) and near(q, b)) or (near(p, b) and near(q, a))


def _center_lines(layout, views, warnings):
    """SOLIDWORKS center lines between two edges -> TechDraw center lines between the same two view edges
    (a real CenterLine of the view, edge mode, that follows the edges like SOLIDWORKS's does)."""
    missed = []
    for cl in layout.get("center_lines", []):
        view = views.get(cl.get("view"))
        if view is None or not hasattr(view, "makeCenterLine"):
            missed.append(cl["name"])
            continue
        s = float(view.Scale) or 1.0
        wanted = [tuple((x * 1000, y * 1000) for x, y in e) for e in cl["edges"]]
        pair = _edge_pair(_straight_edges(view), wanted, CENTER_SNAP_MM / s)
        if pair is None:
            missed.append(cl["name"])
            continue
        try:
            tag = view.makeCenterLine(["Edge%d" % pair[0], "Edge%d" % pair[1]], 2)
            try:
                line = view.getCenterLine(tag)
                line.Extension = CENTER_LINE_EXT_MM / s
                if hasattr(view, "replaceCenterLine"):
                    view.replaceCenterLine(line)
            except Exception:  # the default extension is close; the line itself is what matters
                pass
        except Exception as exc:
            missed.append("%s (%s)" % (cl["name"], exc))
            continue
        # the tag is the Save As baseline (annsave.refusals): a deleted or added center line is seen
        cl.update(object=view.Name, tag=tag, edges_shown=sorted(["Edge%d" % pair[0], "Edge%d" % pair[1]]))
    if missed:
        warnings.append("Center lines not shown (their edges were not found in the view): %s" % ", ".join(missed))


WAIT_FOR_VIEWS_S = 20.0   # drwwait r1: the longest one drawing's opening waits for its views' lines, in all
WAIT_PER_VIEW_S = 10.0    # ... and for any one view (a view that never shows a line is given up on)
WAIT_SAME_CHECKS, WAIT_STEP_MS = 3, 60   # a view's edges must read the same 3 times, 60 ms apart
# drwempty r1: sources TechDraw does not draw (origin axes/planes/points), left out when asking whether a view can draw
_ORIGIN_TYPES = ("App::Origin", "App::Line", "App::Plane", "App::Point")


def _wait_for_views(views, layout):
    """drwwait r1. In the FreeCAD window TechDraw works out a new (or just changed) view's lines in a background
    thread, so right after doc.recompute() a view has no edges yet (a box view: 0 edges, then 4 after 0.7 s on
    26.3, 2 s on 1.1.4). Center marks, center lines and dimensions are matched to those edges, so without this
    every one of them was "not found" and dimensions were shown as text in the GUI (headless runs compute in
    line and never saw it). Waits, letting Qt run but not user input, until every view with a model shows edges:
    at most WAIT_PER_VIEW_S for one view in one call and WAIT_FOR_VIEWS_S for all calls of one opening together.
    Not used headless. Switch: Mod/FreeWorks/SolidWorksFiles DrawingWaitForViews (default on; off = as before)."""
    import FreeCAD as App
    if not getattr(App, "GuiUp", False) or not views:
        return
    try:
        from .. import params
        if not params().GetBool("DrawingWaitForViews", True):
            return
        from PySide import QtCore
    except Exception:
        return
    import time
    try:   # the GUI's new-view timers run during this wait, before open_drawing sets the document's source at its
        # end; Document Properties' auto insert asks for it to leave a SOLIDWORKS drawing's views alone (without
        # this it added its own center marks, and an unchanged Save As saw 24 added cosmetic lines)
        doc = next(iter(views.values())).Document
        if not str((doc.Meta or {}).get("FreeWorksSourceKind", "")).startswith("slddrw"):
            doc.Meta = {**doc.Meta, "FreeWorksSourceKind": META_KIND}
    except Exception:
        pass

    skip_empty = params().GetBool("DrawingWaitSkipEmpty", True)
    drawable = {}

    def has_geometry(v):
        """drwempty r1: False when none of the view's sources has a shape TechDraw could draw (an assembly whose
        parts were not found, only origin axes/planes): such a view never shows a line, and waiting on it cost the
        full WAIT_PER_VIEW_S (about 11 s to open a drawing of an assembly with missing parts). Any doubt: True."""
        if not skip_empty:
            return True
        key = id(v)
        if key not in drawable:
            try:
                import Part
                found = False
                for src in list(getattr(v, "Source", None) or []) + list(getattr(v, "XSource", None) or []):
                    if getattr(src, "TypeId", "") in _ORIGIN_TYPES:
                        continue
                    sh = Part.getShape(src)
                    if not sh.isNull() and (sh.Edges or sh.Vertexes):
                        found = True
                        break
                drawable[key] = found
            except Exception:
                drawable[key] = True
        return drawable[key]

    def shown(v):
        """What the view shows now: None when there is nothing to wait for, else (edge count, rounded box)."""
        try:
            if not (list(getattr(v, "Source", None) or []) or list(getattr(v, "XSource", None) or [])):
                return None             # nothing to draw (no model): nothing to wait for
            edges = v.getVisibleEdges()
            if not edges and not has_geometry(v):
                return None             # drwempty r1: its model has no shape (parts not found): never draws
            if not edges:
                return ()
            xs = [p for e in edges for p in (e.BoundBox.XMin, e.BoundBox.XMax)]
            ys = [p for e in edges for p in (e.BoundBox.YMin, e.BoundBox.YMax)]
            return (len(edges), round(min(xs), 4), round(max(xs), 4), round(min(ys), 4), round(max(ys), 4))
        except Exception:
            return None                 # deleted or not a part view: never wait on it
    now = time.monotonic()
    until = min(layout.setdefault("_wait_until", now + WAIT_FOR_VIEWS_S), now + WAIT_PER_VIEW_S)
    flags = QtCore.QEventLoop.ExcludeUserInputEvents
    # a view is ready once it shows edges and the same edges WAIT_SAME_CHECKS times in a row (a first background pass
    # can be replaced by a second one, e.g. after its cosmetics are added: matching against the first gave marks
    # recorded off their holes on 1.1.4, so an unchanged Save As saw them as moved)
    last, same = {}, {}
    waiting = list(views.values())
    while waiting and time.monotonic() < until:
        still = []
        for v in waiting:
            now_shown = shown(v)
            if now_shown is None:
                continue
            key = id(v)
            if now_shown and now_shown == last.get(key):
                same[key] = same.get(key, 0) + 1
                if same[key] >= WAIT_SAME_CHECKS:
                    continue
            else:
                same[key] = 0
            last[key] = now_shown
            still.append(v)
        waiting = still
        if waiting:
            QtCore.QCoreApplication.processEvents(flags, 50)
            QtCore.QThread.msleep(WAIT_STEP_MS)


def _center_marks(doc, layout, views, warnings):
    """SOLIDWORKS center marks -> cosmetic center marks in their TechDraw view (view coordinates, unscaled, Y up).

    Plain views: the stored sheet point (a point on the marked circle) in view coordinates, snapped to the view
    circle through it. Detail views: SOLIDWORKS keeps their own copies with a sheet point in another frame, so
    the model point is used: projected on the parent view's axes, shifted by the parent's model-to-view offset
    (learnt from the parent's own marks), minus the detail anchor. A detail copy whose circle is outside the
    detail circle is not drawn, as in SOLIDWORKS."""
    import FreeCAD as App
    missed, follows = [], []
    offsets = {}  # view name -> (dx, dy): view coordinates minus model coordinates on the view axes (mm)
    marks = sorted(layout.get("center_marks", []),
                   key=lambda c: getattr(views.get(c.get("view")), "TypeId", "") == "TechDraw::DrawViewDetail")
    for cm in marks:
        view = views.get(cm.get("view"))
        if view is None or not hasattr(view, "makeCosmeticLine"):
            missed.append(cm["name"])
            continue
        s = float(view.Scale) or 1.0
        m = App.Vector(*cm["model"]) * 1000
        detail = view.TypeId == "TechDraw::DrawViewDetail"
        if detail:
            parent = view.BaseView
            off = offsets.get(parent.Name) if parent is not None else None
            if off is None:
                missed.append(cm["name"])
                continue
            x, y = _axes(parent)
            lx = m.dot(x) + off[0] - view.AnchorPoint.x
            ly = m.dot(y) + off[1] - view.AnchorPoint.y
        else:
            lx = (cm["position"][0] * 1000 - float(getattr(view.X, "Value", view.X))) / s
            ly = (cm["position"][1] * 1000 - float(getattr(view.Y, "Value", view.Y))) / s
            turn = (layout.get("_turns") or {}).get(cm.get("view"))
            if turn:   # a turned view: the sheet point turned back into the view's own frame
                c, t = math.cos(-turn), math.sin(-turn)
                lx, ly = lx * c - ly * t, lx * t + ly * c
        hit = _snap(view, lx, ly, s)
        followed = False
        if hit is None and not detail and not turn:
            hit = _follow(view, lx, ly, cm.get("parameter"))
            followed = hit is not None
        if hit is None:
            if not detail:
                missed.append(cm["name"])
            continue
        if followed:
            follows.append(cm["name"])
        cx, cy, r = hit
        if not detail and not followed and view.Name not in offsets:
            x, y = _axes(view)
            offsets[view.Name] = (lx - m.dot(x), ly - m.dot(y))
        ends = []
        try:
            for p, q, (style, weight) in _mark_lines(cx, cy, r, s):
                view.makeCosmeticLine(App.Vector(p[0], p[1], 0), App.Vector(q[0], q[1], 0), style, weight)
                ends.append([list(p), list(q)])
        except Exception as exc:
            missed.append("%s (%s)" % (cm["name"], exc))
            continue
        # end points are the Save As baseline (annsave.refusals): a moved, deleted or added line is seen
        cm.update(object=view.Name, view=view.Label, snapped=True, centre=(cx, cy), ends=ends)
    if missed:
        warnings.append("Center marks not shown (their circle was not found in the view): %s" % ", ".join(missed))
    if follows:   # cmfollow r1
        warnings.append("Center marks moved to their circle, which changed size in the model since the drawing was "
                        "saved: %s" % ", ".join(follows))
    if layout.get("center_marks"):
        doc.recompute()


def _dimensions(doc, layout, views, warnings):
    """TechDraw dimensions for decoded dimensions: matched to a projected edge of the owning view by
    kind and value (diameter / radius: circle of that size; linear: edge of that length)."""
    if not layout["dimensions"]:
        return
    try:
        from slddrw_dims import techdraw
    except ImportError:
        techdraw = None
    if techdraw is not None:  # attaches by value next to the label: radius, diameter, length, angle
        doc.recompute()
        _wait_for_views(views, layout)   # drwwait r1: center marks / lines just touched the views
        techdraw.place(doc, layout, views, warnings)
        return
    for d in layout["dimensions"]:
        view = views.get(d.get("view"))
        if view is None:
            warnings.append("Dimension %r: owning view not open" % d.get("name"))
            continue
        # fidelity R3: every edge with the value is a candidate; the one nearest the label wins (as in
        # slddrw_dims.techdraw), a straight edge gives a horizontal / vertical / aligned distance by its direction
        want = d.get("value")
        scale = view.Scale
        label = ((d["text_xy"][0] * 1000 - view.X.Value, d["text_xy"][1] * 1000 - view.Y.Value)
                 if d.get("text_xy") else (0.0, 0.0))
        # EdgeN numbers getEdgeByIndex's geometry (all edges, model size about the view centre, Y up), not
        # getVisibleEdges' list: compare in model mm, with the label taken back to model size
        edges, k = [], 0
        while True:
            try:
                e = view.getEdgeByIndex(k)
            except Exception:
                break
            if e is None:
                break
            edges.append(e)
            k += 1
        lab = (label[0] / scale, label[1] / scale)
        cands = []
        for i, e in enumerate(edges):
            c = e.Curve
            if d.get("kind") in ("diameter", "radius") and hasattr(c, "Radius"):
                r = c.Radius / 1000
                if want and abs((2 * r if d["kind"] == "diameter" else r) - want) < 1e-6:
                    gap = abs(math.hypot(c.Center.x - lab[0], c.Center.y - lab[1]) - c.Radius)
                    cands.append((gap, i, {"diameter": "Diameter", "radius": "Radius"}[d["kind"]]))
            elif d.get("kind") == "linear" and e.Length and want and type(c).__name__ in ("Line", "LineSegment"):
                if abs(e.Length / 1000 - want) < 1e-6:
                    m = e.valueAt(e.FirstParameter + 0.5 * (e.LastParameter - e.FirstParameter))
                    a, b2 = e.Vertexes[0].Point, e.Vertexes[-1].Point
                    typ = "DistanceX" if abs(a.y - b2.y) < 1e-9 else "DistanceY" if abs(a.x - b2.x) < 1e-9 else "Distance"
                    cands.append((math.hypot(m.x - lab[0], m.y - lab[1]), i, typ))
        cands.sort()
        target = cands[0][1] if cands else None
        if len(cands) > 1 and abs(cands[1][0] - cands[0][0]) < 1e-6:
            warnings.append("Dimension %r: %d edges fit equally well; attached to the first, check it"
                            % (d.get("name"), len(cands)))
        if target is None:
            warnings.append("Dimension %r (%s %.4g) has no matching edge; shown as a note"
                            % (d.get("name"), d.get("kind"), (want or 0) * 1000))
            continue
        dim = doc.addObject("TechDraw::DrawViewDimension", "Dimension")
        dim.Type = cands[0][2]
        dim.References2D = [(view, "Edge%d" % target)]
        view.findParentPage().addView(dim)
        if d.get("text_xy"):
            dim.X = d["text_xy"][0] * 1000 - view.X.Value
            dim.Y = d["text_xy"][1] * 1000 - view.Y.Value
        d["object"] = dim.Name
    doc.recompute()


def open_any(path):
    """File > Open for .slddrw: the general reader first (its Save As stores view moves, scales and added
    views), then the measured readers for drawings it cannot read."""
    import FreeCAD as App
    from .. import native_drawing

    before = set(App.listDocuments())
    try:
        return open_drawing(path)
    except Exception as exc:
        for name in set(App.listDocuments()) - before:
            App.closeDocument(name)
        App.Console.PrintLog("Drawing import: general reader declined (%s); measured readers used\n" % exc)
    return native_drawing.open_drawing(path)


def _shape_key(objs):
    keys = []
    for o in objs:
        shape = getattr(o, "Shape", None)
        if shape is None or shape.isNull():
            keys.append(None)
            continue
        bb = shape.BoundBox
        keys.append([round(shape.Volume, 6), round(shape.Area, 6),
                     [round(v, 6) for v in (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)]])
    return keys


def remember_models(doc):
    """Store each model's shape fingerprint right after open, to tell an edited part at Save As."""
    layout = json.loads(doc.Meta[META_LAYOUT])
    for m in layout["models"]:
        m["shape_key"] = _shape_key([doc.getObject(n) for n in m["sources"]])
    doc.Meta = {**doc.Meta, META_LAYOUT: json.dumps(layout)}


def _half(view):
    """Half extent (m) of the view on paper plus room for its label."""
    try:
        edges = view.getVisibleEdges()
    except Exception:
        edges = []
    ext = 0.0
    for e in edges:
        bb = e.BoundBox
        ext = max(ext, abs(bb.XMin), abs(bb.XMax), abs(bb.YMin), abs(bb.YMax))
    ext = ext / 1000.0 if ext else 0.03
    return (ext + 0.02, ext + 0.02)


ADDED_MODEL_ORIENTATIONS = ("*Right", "*Isometric")     # measured SOLIDWORKS templates (viewblocks)
# projected views: (direction, x direction) in the reader's convention, as viewblocks.PROJ_ROTATIONS
PROJECTED_KINDS = {"Bottom": ((0, -1, 0), (1, 0, 0)), "Top": ((0, 1, 0), (1, 0, 0)),
                   "Right": ((1, 0, 0), (0, 0, -1)), "Left": ((-1, 0, 0), (0, 0, 1))}
# placement next to the front view -> projection angle (measured: W07 and wit-mv-W00 third, lad-*-L05 first)
PROJECTED_ANGLE = {("Bottom", "below"): "third", ("Right", "right"): "third",
                   ("Top", "below"): "first", ("Left", "right"): "first"}
ADDED_VIEW_KINDS = ("added views can be Right or Isometric model views, or Top, Bottom, Left or Right views "
                    "projected from a front view, for now")


def _host_angle(layout, sheet):
    """'first' / 'third' from the projected views already on ``sheet`` (None when it has none, or they disagree)."""
    by_name = {(v.get("internal_name") or v["name"]): v for v in layout["views"]}
    by_name.update({v["name"]: v for v in layout["views"]})
    seen = set()
    for v in layout["views"]:
        p = by_name.get(v.get("parent") or "")
        if v.get("kind") != "projected" or v.get("sheet") != sheet or p is None or not v.get("position"):
            continue
        if not _close(p.get("direction") or (), (0, 0, 1)):
            continue
        (x, y), (px, py) = v["position"], p["position"]
        side = "below" if abs(x - px) < 1e-6 and y < py else "right" if abs(y - py) < 1e-6 and x > px else \
            "above" if abs(x - px) < 1e-6 else "left" if abs(y - py) < 1e-6 else None
        d = v.get("direction") or ()
        kind = next((k for k, (pd, _px) in PROJECTED_KINDS.items() if _close(d, pd)), None)
        third = {("Bottom", "below"), ("Right", "right"), ("Top", "above"), ("Left", "left")}
        first = {("Top", "below"), ("Left", "right"), ("Bottom", "above"), ("Right", "left")}
        if (kind, side) in third:
            seen.add("third")
        elif (kind, side) in first:
            seen.add("first")
    return seen.pop() if len(seen) == 1 else None


def _close(a, b, tol=1e-6):
    return all(abs(x - y) < tol for x, y in zip(a, b))


def _added_dimension(obj):
    """Why a dimension added in FreeCAD is not saved (it used to read "only plain part views can be added")."""
    host = None
    try:
        refs = obj.References2D
        host = refs[0][0] if refs else None
    except Exception:
        pass
    where = " to %s" % host.Label if host is not None and getattr(host, "Label", None) else ""
    return "a dimension (%s) was added%s (adding dimensions is not saved yet)" % (obj.Label, where)


def _dimension_template(doc, layout, obj, busy):
    """(view name, dimension name) of the reference dimension of the drawing that an added FreeCAD dimension copies
    (dimadd.py: same view, same edges, same type, shown and left as it is), else None."""
    try:
        refs = [(o.Name, tuple(subs)) for o, subs in obj.References2D]
    except Exception:
        return None
    if not refs or len({n for n, _s in refs}) != 1:
        return None
    view = next((v["name"] for v in layout["views"] if v.get("object") == refs[0][0]), None)
    if view is None:
        return None
    for d in layout.get("dimensions", []):
        if d.get("view") != view or not d.get("driven") or d.get("hidden") or (view, d.get("name")) in busy:
            continue
        if not re.fullmatch(r"RD\d+", d.get("name") or ""):
            continue
        t = doc.getObject(d.get("object") or "")
        if t is None or t.TypeId != "TechDraw::DrawViewDimension" or t.Type != obj.Type or not t.Visibility:
            continue
        try:
            if [(o.Name, tuple(subs)) for o, subs in t.References2D] == refs:
                return view, d["name"]
        except Exception:
            continue
    return None


def _added_view(doc, layout, obj, sheet, taken):
    """(spec, None) for a view added in FreeCAD that the native writer can store, else (None, reason)."""
    from pathlib import Path as _P
    label = "%s %s was added" % (obj.TypeId.split("::")[-1], obj.Label)
    if obj.TypeId == "TechDraw::DrawViewDetail":
        return _added_detail(doc, layout, obj, sheet, taken, label)
    if obj.TypeId == "TechDraw::DrawViewSection":
        return _added_section(doc, layout, obj, sheet, taken, label)
    if obj.TypeId != "TechDraw::DrawViewPart":
        return None, label + " (only plain part views can be added for now)"
    names = sorted(o.Name for o in obj.Source)
    model = next((m for m in layout.get("models", []) if sorted(m["sources"]) == names), None)
    if model is None or _P(model["path"]).suffix.lower() != ".sldprt":
        return None, label + " (it must show one part the drawing already uses)"
    d = tuple(obj.Direction)
    xd = tuple(obj.XDirection)
    orientation = next((o for o in ADDED_MODEL_ORIENTATIONS
                        if _close(d, reader.ORIENTATIONS[o][0]) and _close(xd, reader.ORIENTATIONS[o][1])), None)
    x, y = obj.X.Value / 1000, obj.Y.Value / 1000
    parent = side = None
    # a projected view (viewblocks.PROJ_ROTATIONS): one of the four directions, in line with a front view of the
    # same part. A Right view that is not in line with a front view stays a model view.
    kind = next((k for k, (pd, px) in PROJECTED_KINDS.items() if _close(d, pd) and _close(xd, px)), None)
    if kind is not None:
        part_file = _P(model["path"]).name.lower()
        for v in layout["views"]:
            vo = doc.getObject(v.get("object") or "")
            if (vo is None or v.get("sheet") != sheet or v.get("model_file", "").lower() != part_file
                    or not _close(v.get("direction") or (), (0, 0, 1))):
                continue
            px, py = vo.X.Value / 1000, vo.Y.Value / 1000
            if abs(px - x) < 1e-6 and abs(py - y) > 1e-6:
                parent, side = v, ("below" if py > y else "above")
            elif abs(py - y) < 1e-6 and abs(px - x) > 1e-6:
                parent, side = v, ("right" if px < x else "left")
            if parent is not None:
                break
    if parent is not None:
        orientation = None
        where = {"below": "below", "above": "above", "right": "right of", "left": "left of"}[side]
        if side not in ("below", "right"):
            return None, label + (" (a projected view %s the front view is not checked against SOLIDWORKS yet; "
                                  "put it %s the front view)" % (where, "below" if side == "above" else "right of"))
        angle = PROJECTED_ANGLE[(kind, side)] if (kind, side) in PROJECTED_ANGLE else None
        if angle is None:
            return None, label + " (a %s view %s the front view fits neither projection angle)" % (kind, where)
        host = _host_angle(layout, sheet)
        if host is None and angle != "third":
            return None, label + (" (a sheet without projected views takes third angle views for now; a %s view "
                                  "%s the front view is first angle)" % (kind, where))
        if host is not None and angle != host:
            return None, label + (" (this sheet uses %s angle projection; a %s view %s the front view is %s angle)"
                                  % (host, kind, where, angle))
    elif orientation is None:
        if kind is not None:
            return None, label + " (a projected %s view must sit straight below or right of the front view)" % kind
        return None, label + " (" + ADDED_VIEW_KINDS + ")"
    try:
        edges = obj.getVisibleEdges()
    except Exception:
        edges = []
    s = obj.Scale
    if edges:
        xs = [v for e in edges for v in (e.BoundBox.XMin, e.BoundBox.XMax)]
        ys = [v for e in edges for v in (e.BoundBox.YMin, e.BoundBox.YMax)]
        box = (x + s * min(xs) / 1000, y + s * min(ys) / 1000, x + s * max(xs) / 1000, y + s * max(ys) / 1000)
    else:
        half = _half(obj)
        box = (x - half[0], y - half[1], x + half[0], y + half[1])
    c = doc.getObject(names[0]).Shape.BoundBox.Center if names else None
    if c is not None:
        up = (d[1] * xd[2] - d[2] * xd[1], d[2] * xd[0] - d[0] * xd[2], d[0] * xd[1] - d[1] * xd[0])
        u = c.x * xd[0] + c.y * xd[1] + c.z * xd[2]
        w = c.x * up[0] + c.y * up[1] + c.z * up[2]
        origin = (x - s * u / 1000, y - s * w / 1000)
    else:
        origin = (x, y)
    model_box = None
    # a model view stores the part's extents (drw-witness-04); a projected view other than the W07 template's
    # direction stores the part's box centre in its frame
    if orientation is not None or (parent is not None and kind != "Bottom"):
        boxes = [doc.getObject(n).Shape.BoundBox for n in names
                 if doc.getObject(n) is not None and hasattr(doc.getObject(n), "Shape")]
        boxes = [b for b in boxes if b.isValid()]
        if not boxes:
            return None, label + " (the part's size could not be read)"
        model_box = (tuple(min(getattr(b, k) for b in boxes) / 1000 for k in ("XMin", "YMin", "ZMin")),
                     tuple(max(getattr(b, k) for b in boxes) / 1000 for k in ("XMax", "YMax", "ZMax")))
    used = {v.get("internal_name") or v["name"] for v in layout["views"]} | set(taken)
    n = 1 + max([int(u[12:]) for u in used if u.startswith("Drawing View") and u[12:].isdigit()] or [0])
    config = next((v.get("configuration") for v in layout["views"]
                   if v.get("model_file", "").lower() == _P(model["path"]).name.lower()), None) or "Default"
    return {"name": "Drawing View%d" % n, "part_title": _P(model["path"]).stem, "centre": (x, y), "scale": s,
            "geom_box": box, "origin": origin, "orientation": orientation,
            "parent": (parent.get("internal_name") or parent["name"]) if parent else None, "configuration": config, "sheet": sheet,
            "model_box": model_box, "direction": PROJECTED_KINDS[kind][0] if parent else None,
            "side": side if parent else None,
            # SOLIDWORKS "Use sheet scale": only when the TechDraw view takes the page scale
            "use_sheet_scale": getattr(obj, "ScaleType", "") == "Page"}, None


def _rotation_extent(obj):
    """extent(u, v) for viewrot: (min, max) of p.u and p.v over the view's part geometry p (metres), or None."""
    shapes = [o.Shape for o in (getattr(obj, "Source", None) or []) if hasattr(o, "Shape") and not o.Shape.isNull()]
    if not shapes:
        return None

    def extent(u, v):
        import FreeCAD
        w = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        mat = FreeCAD.Matrix(u[0], u[1], u[2], 0, v[0], v[1], v[2], 0, w[0], w[1], w[2], 0, 0, 0, 0, 1)
        box = None
        for sh in shapes:
            t = sh.copy()
            t.transformShape(mat, True)
            b = t.optimalBoundingBox() if hasattr(t, "optimalBoundingBox") else t.BoundBox
            box = b if box is None else box.united(b)
        return (box.XMin / 1000, box.XMax / 1000), (box.YMin / 1000, box.YMax / 1000)
    return extent


def _added_detail(doc, layout, obj, sheet, taken, label):
    """(spec, None) for a TechDraw detail view the native writer can store (adddetail, EXPERIMENTAL: only while
    adddetail.ENABLED), else (None, reason)."""
    from . import adddetail
    if not adddetail.ENABLED:
        return None, label + " (detail views are not saved natively yet)"
    base = getattr(obj, "BaseView", None)
    parent = next((v for v in layout["views"] if base is not None and v.get("object") == base.Name), None)
    if parent is None:
        return None, label + " (its base view must be a view the drawing already had)"
    if parent.get("sheet") != sheet:
        return None, label + " (it must be on the sheet of its base view)"
    if abs(float(getattr(obj, "Rotation", 0) or 0)) > 1e-9 or abs(float(getattr(base, "Rotation", 0) or 0)) > 1e-9:
        return None, label + " (rotated views are not saved natively yet)"
    if not (parent.get("model_file") or ""):
        return None, label + " (its base view's part file is not known)"
    ps = float(base.Scale)
    ax, ay = obj.AnchorPoint.x, obj.AnchorPoint.y
    bx, by = base.X.Value / 1000, base.Y.Value / 1000
    circle = (bx + ps * ax / 1000, by + ps * ay / 1000, ps * obj.Radius.Value / 1000)
    used = {v.get("internal_name") or v["name"] for v in layout["views"]} | set(taken)
    n = 1 + max([int(u[12:]) for u in used if u.startswith("Drawing View") and u[12:].isdigit()] or [0])
    from pathlib import Path as _P
    model = parent.get("model_file") or ""
    return {"kind": "detail", "name": "Drawing View%d" % n, "parent": parent.get("internal_name") or parent["name"],
            "part_title": _P(model).stem, "sheet": sheet, "letter": (getattr(obj, "Reference", "") or "A")[:3],
            # SOLIDWORKS stores a detail's scale relative to its parent (drw-witness-05: the detail block maps the
            # parent's sheet points by s, and "2 : 1" details of 1:1, 2:1 and 5:1 parents all have the same outline);
            # TechDraw's Scale is the absolute one
            "geom": {"circle": circle, "centre": (obj.X.Value / 1000, obj.Y.Value / 1000), "scale": float(obj.Scale) / ps},
            "parent_scale": ps}, None


def _added_section(doc, layout, obj, sheet, taken, label):
    """(spec, None) for a TechDraw section view the native writer can store, else (None, reason). The checks are
    addsection.section_spec's (drawing-caches thread; it refuses everything while addsection.ENABLED is off); this
    hook only finds the base view and the part's box centre."""
    try:
        from . import addsection
    except ImportError:
        return None, label + " (section views are not saved natively yet)"
    base = getattr(obj, "BaseView", None)
    parent = next((v for v in layout["views"] if base is not None and v.get("object") == base.Name), None)
    if parent is None:
        return None, label + " (its base view must be a view the drawing already had)"
    if parent.get("sheet") != sheet:
        return None, label + " (it must be on the sheet of its base view)"
    if abs(float(getattr(obj, "Rotation", 0) or 0)) > 1e-9 or abs(float(getattr(base, "Rotation", 0) or 0)) > 1e-9:
        return None, label + " (rotated views are not saved natively yet)"
    if not (parent.get("model_file") or ""):
        return None, label + " (its base view's part file is not known)"
    shapes = [o.Shape for o in getattr(base, "Source", []) if hasattr(o, "Shape") and not o.Shape.isNull()]
    if not shapes:
        return None, label + " (the part's size could not be read)"
    box = shapes[0].BoundBox
    for sh in shapes[1:]:
        box.add(sh.BoundBox)
    c = box.Center
    others = any(o is not obj and getattr(o, "TypeId", "") == "TechDraw::DrawViewSection"
                 for o in getattr(doc, "Objects", [])) or any(v.get("kind") == "section" for v in layout["views"])
    spec, why = addsection.section_spec(parent, obj, (c.x, c.y, c.z), others)
    if spec is None:
        return None, label + " (%s)" % why
    used = {v.get("internal_name") or v["name"] for v in layout["views"]} | set(taken)
    n = 1 + max([int(u[12:]) for u in used if u.startswith("Drawing View") and u[12:].isdigit()] or [0])
    spec = dict(spec, name="Drawing View%d" % n)
    spec.setdefault("sheet", sheet)
    return spec, None


def _projection(a):
    """addview keyword arguments for a projected view's direction and side (none for the W07 default)."""
    return {k: a[k] for k in ("direction", "side") if a.get(k) is not None}


META_SHA = "FreeWorksSourceSha256"     # the drawing's bytes when it was opened (save-safety D6)


def _sha256(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _same_file(a, b):
    try:
        return Path(a).resolve() == Path(b).resolve() or Path(a).samefile(b)
    except OSError:
        return False


def _label_names(source, raw_labelled):
    """{old view name: name after the label edits}: a detail/section letter change renames its view too
    ("Detail View A (2 : 1)" -> "Detail View C (2 : 1)"); read from the label dry run on the original."""
    from ..sldasm import container
    before = [v["name"] for v in reader.read_streams(container.parse(Path(source).read_bytes()).get, str(source))["views"]]
    after = [v["name"] for v in reader.read_streams(container.parse(raw_labelled).get, str(source))["views"]]
    return dict(zip(before, after)) if len(before) == len(after) else None


def _check_dimension_inventory(writer, layout, got, source, archive, gone, names,
                               deletes, hides, shows, copies):
    """review053 drawings: check surviving decoded rows and, where readable, the underlying display records."""
    from collections import Counter
    from ..sldasm import container
    from . import dimdelete, dimhide

    def verify(before, after, native=False):
        expected = Counter()
        removed = set(deletes)
        for view, name, kind, hidden in before:
            key = (view, name)
            if view in gone:
                continue
            if key in removed:
                continue
            if native and key in hides:
                hidden = True
            elif native and key in shows:
                hidden = False
            view = names.get(view, view)
            expected[view, name, kind, hidden] += 1
        for view, donor, new in copies:
            kinds = [k for v, n, k, _ in before if (v, n) == (view, donor)]
            if kinds:
                expected[names.get(view, view), new, kinds[0], False if native else None] += 1
        remaining = {(v, n) for v, n, _, _ in after}
        for view, name in removed:
            writer._require((names.get(view, view), name) not in remaining,
                            "Read back: deleted dimension %s in %s remains; nothing was written" % (name, view))
        missing = expected - Counter(after)
        if missing:
            view, name, _, _ = next(iter(missing))
            writer._require(False, "Read back: dimension %s in %s is missing or changed unexpectedly; "
                            "nothing was written" % (name, view))

    def decoded(rows):
        return [(d.get("view"), d.get("name"), d.get("kind"), None) for d in rows]

    verify(decoded(layout.get("dimensions", ())), decoded(got.get("dimensions", ())))

    def records(data):
        found, reader_, tree = dimdelete.view_dimensions(data)
        rows = []
        for view, (_, dims) in found.items():
            for disp, name in dims:
                try:
                    hidden = data[dimhide._flag_at(data, reader_, tree, disp)] == dimhide.HIDDEN
                except dimhide.DimensionHideRefused:
                    hidden = None
                rows.append((view, name, tree.name[disp], hidden))
        return rows

    try:
        original = container.read(str(source)).get(dimdelete.DEFINITION)
        final = archive.get(dimdelete.DEFINITION)
        if original == final and not (hides or shows or copies or deletes):
            return
        before = records(original)
    except (dimdelete.WalkError, dimdelete.DimensionRefused):
        return  # Unsupported original archive. Only decoded rows could be checked.
    if before:
        try:
            after = records(final)
        except (dimdelete.WalkError, dimdelete.DimensionRefused):
            writer._require(False, "Cannot verify the finished drawing dimensions; nothing was written")
        verify(before, after, native=True)


def _final_check(writer, raw, source, layout, moves, scales, deleted, added, added_notes, texts, deleted_notes=(),
                 names=None, deletes=(), hides=(), shows=(), copies=()):
    """Read the finished drawing bytes back once (save-safety D8): deleted views gone, added views and notes
    there, every other view still there at its place (or its new place) and scale."""
    from ..sldasm import container
    try:
        archive = container.parse(raw)
        got = reader.read_streams(archive.get, str(source))
    except Exception as exc:
        writer._require(False, "The finished drawing does not read back (%s); nothing was written" % exc)
    views = {v["name"]: v for v in got["views"]}
    gone = {v["name"] for v in deleted}
    if review053.on("drawings"):
        _check_dimension_inventory(writer, layout, got, source, archive, gone, names or {},
                                   deletes, hides, shows, copies)
    for v in layout["views"]:
        if v["name"] in gone:
            writer._require(v["name"] not in views, "Read back: deleted view %s is still there; nothing was written"
                            % v["name"])
            continue
        w = views.get((names or {}).get(v["name"], v["name"]))
        writer._require(w is not None, "Read back: view %s is missing; nothing was written" % v["name"])
        want = moves.get(v["name"], v["position"])
        moved_parent = v.get("parent") in moves or v.get("parent") in scales or v["name"] in scales
        if not moved_parent:
            writer._require(all(abs(a - b) < 1e-9 for a, b in zip(w["position"], want)),
                            "Read back: view %s is not where it should be; nothing was written" % v["name"])
    for a in added:
        writer._require(a["name"] in views, "Read back: added view %s is missing; nothing was written" % a["name"])
    notes = [n["text"] for n in got["notes"]]
    for text, _xy, sheet in added_notes:
        writer._require(any(n["text"] == text and n.get("sheet") == sheet for n in got["notes"])
                        or (len(got["sheets"]) == 1 and text in notes),
                        "Read back: added note %r is missing; nothing was written" % text)
    for old, new in texts.items():
        writer._require(new in notes, "Read back: note %r is missing; nothing was written" % new)
    for text in deleted_notes:
        writer._require(notes.count(text) == [n["text"] for n in layout["notes"]].count(text) - 1,
                        "Read back: deleted note %r is still there; nothing was written" % text)


BROKENOUT_REFUSAL = ("Drawings with broken-out views cannot be saved as SOLIDWORKS yet (SOLIDWORKS does not open "
                     "our saves of them); save as FreeCAD instead")


def _has_brokenout(source):
    """True when the drawing holds a broken-out section view (moBreakoutSectionPart_c: the cut part's model kept in
    the drawing). drwbonote-e2e-01: SOLIDWORKS refused every save of ours (error 2097152); edits that do not go
    through addnote's guard (moves, dimension and symbol edits, view hide/rotate, note format) are not checked."""
    from ..sldasm import container
    try:
        data = container.parse(source.read_bytes()).get("Contents/Definition") or b""
    except Exception:
        return False
    return b"moBreakoutSectionPart_c" in data


def save_as(doc, target):
    """Save As .SLDDRW for a drawing opened by the general reader.

    Save safety (dev-050 SAVE-SAFETY-050 D1-D8): every edit is made on the drawing bytes in memory, in the
    order they are written, the result is read back once, and only then is the target replaced in one step
    (temp file + os.replace). Saving over the opened drawing keeps a .bak of it first. Linked parts are checked
    before anything is written and published after the drawing."""
    import shutil
    import tempfile
    import FreeCAD as App
    from . import writer

    source = Path(doc.Meta.get("FreeWorksSource", ""))
    target = Path(target)
    writer._require(source.is_file(), "The original drawing %s is no longer on disk" % source)
    opened = doc.Meta.get(META_SHA)
    writer._require(not opened or _sha256(source) == opened,
                    "%s changed on disk after it was opened here; open it again before saving" % source.name)
    writer._require(not _has_brokenout(source), BROKENOUT_REFUSAL)
    layout = json.loads(doc.Meta[META_LAYOUT])
    moves, notes, halves, refused, texts, dims, scales = {}, {}, {}, [], {}, {}, {}
    deleted = []        # views deleted in FreeCAD: written natively (delview.py), projected children first
    deleted_notes = []  # sheet notes deleted in FreeCAD (delnote.py)
    pages = {o.Label: o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage"}
    if [s["name"] for s in layout["sheets"]] != [p.Label for p in doc.Objects if p.TypeId == "TechDraw::DrawPage"]:
        refused.append("sheets were added, removed, renamed or reordered")
    guard = review053.on("drawings")
    # review053 drawings: a detached TechDraw object still exists, can be valid and visible, and
    # keeps its internal name. Saving it on the old sheet loses the user's edit.
    owners = {}
    for sheet, page in pages.items():
        for item in page.Views:
            owners.setdefault(item.Name, []).append(sheet)

    def on_sheet(obj, sheet, label):
        if not guard:
            return True
        attached = owners.get(obj.Name, [])
        if len(attached) == 1 and (not sheet or attached[0] == sheet):
            return True
        refused.append("%s was detached or changed sheets" % label)
        return False

    # Deleted objects are handled by the specialized annotation writers.
    # A surviving leader can be moved independently of its annotation.
    for section in ("symbols", "tables", "notes") if guard else ():
        for row in layout.get(section, ()):
            for key in ("object", "leader"):
                if section == "notes" and key == "object":
                    continue  # checked with note text below
                obj = doc.getObject(row.get(key) or "")
                if obj is not None:
                    on_sheet(obj, row.get("sheet"), obj.Name)
    view_sheets = {v["name"]: v.get("sheet") for v in layout["views"]}
    for v in layout["views"]:
        obj = doc.getObject(v.get("object") or "")
        if obj is None:
            deleted.append(v)
            continue
        on_sheet(obj, v.get("sheet"), "view %s" % v["name"])
        if abs(obj.Scale - v["scale"]) > 1e-12:
            scales[v["name"]] = obj.Scale
        if (obj.Direction - App.Vector(*v["direction"])).Length > 1e-9 or (
                obj.XDirection - App.Vector(*v["x_direction"])).Length > 1e-9:
            refused.append("view %s orientation changed" % v["name"])
        xy = (obj.X.Value / 1000, obj.Y.Value / 1000)
        if any(abs(a - b) > 1e-9 for a, b in zip(xy, v["position"])):
            moves[v["name"]] = xy
            halves[v["name"]] = _half(obj)
    for n in layout["notes"]:
        if n.get("balloon"):
            continue   # shown as a balloon symbol: annsave checks it
        obj = doc.getObject(n.get("object") or "")
        if n.get("view_label"):   # a detail / section view's label (reader._view_labels): edits not measured yet
            if obj is None or "\n".join(obj.Text) != n["text"] or any(
                    abs(a - b) > 1e-9 for a, b in zip((obj.X.Value / 1000, obj.Y.Value / 1000), n["position"])):
                refused.append("the label of a view (%r) was changed (not saved yet)" % n["text"].split("\n")[0])
            continue
        if obj is None:
            deleted_notes.append(n["text"])     # written natively (delnote.py) after the writer
            continue
        if not on_sheet(obj, n.get("sheet"), "note %s" % obj.Name):
            continue
        if "\n".join(obj.Text) != n["text"]:
            texts[n["text"]] = "\n".join(obj.Text)
        xy = (obj.X.Value / 1000, obj.Y.Value / 1000)
        if any(abs(a - b) > 1e-9 for a, b in zip(xy, n["position"])):
            notes[n["text"]] = xy
    edited = sorted(set(notes) | set(texts) | set(deleted_notes))
    view_note_texts = set()
    if edited:   # notes that belong to a view: their stored layout is not measured yet (drw-e2e-10)
        from ..sldasm import container
        from . import delnote
        try:
            in_views = delnote.view_notes(container.parse(source.read_bytes()).get("Contents/Definition"), edited)
        except Exception:
            in_views = None
        from . import viewnote   # notes inside views: drw-e2e-10 measured, off until checked in SOLIDWORKS
        for text in in_views or []:
            if not viewnote.ENABLED:
                refused.append("note %r belongs to a view (editing notes inside views is not saved yet)" % text)
            elif moves and not viewnote.CARRY:   # view scales: drw-vnscale-01, the note's bytes keep (last bits only)
                refused.append("note %r belongs to a view; save its edit and view moves separately"
                               % text)
        view_note_texts = set(in_views or []) if viewnote.ENABLED else set()
        texts_all = [n["text"] for n in layout["notes"]]
        for text in edited:
            if texts_all.count(text) > 1:   # fidelity R4: the edit must not land on the other note
                refused.append("%d notes read %r; give them different text before moving, editing or deleting one"
                               % (texts_all.count(text), text))
    gone_views = {v["name"] for v in deleted}
    from . import dimdelete     # dimensions deleted in a view: written natively (drw-dimdel-02), off until checked
    dim_deletes = []
    from . import dimhide       # dimensions hidden in a view: written natively (drw-dimdel-02 X05 / X06), off until checked
    dim_hides, dim_shows = [], []
    for d in layout.get("dimensions", []):
        obj = doc.getObject(d.get("object") or "")
        if obj is not None and d.get("view") not in gone_views:
            sheet = view_sheets.get(d.get("view"))
            if not on_sheet(obj, sheet, "dimension %s" % d["name"]):
                continue
        if obj is not None and d.get("view") not in gone_views and hasattr(obj, "Visibility"):
            if not obj.Visibility and not d.get("hidden"):
                if dimhide.ENABLED and d.get("view"):
                    dim_hides.append((d["view"], d["name"]))
                else:   # hidden in FreeCAD: the file would still show it (was silently lost)
                    refused.append("dimension %s in %s was hidden (hiding dimensions is not saved yet)"
                                   % (d["name"], d.get("view") or "the sheet"))
            elif obj.Visibility and d.get("hidden"):
                if dimhide.ENABLED and d.get("view"):
                    dim_shows.append((d["view"], d["name"]))
                else:
                    refused.append("dimension %s in %s was shown again (showing a hidden dimension is not saved yet)"
                                   % (d["name"], d.get("view") or "the sheet"))
        if obj is None and d.get("object") and d.get("view") not in gone_views:
            if dimdelete.ENABLED and d.get("view"):
                dim_deletes.append((d["view"], d["name"]))
                continue
            # deleted in FreeCAD while its view stays: the file would still show it (was silently kept)
            refused.append("dimension %s in %s was deleted (deleting dimensions is not saved yet)"
                           % (d["name"], d.get("view") or "the sheet"))
            continue
        if obj is None or not d.get("text_xy"):
            continue
        view = doc.getObject(next((v.get("object") for v in layout["views"] if v["name"] == d.get("view")), "") or "")
        if view is None:
            continue
        if obj.TypeId == "TechDraw::DrawViewDimension":
            xy = ((obj.X.Value + view.X.Value) / 1000, (obj.Y.Value + view.Y.Value) / 1000)
        else:  # dimension shown as text (no matching edge): annotation positions are on the page
            xy = (obj.X.Value / 1000, obj.Y.Value / 1000)
        if any(abs(a - b) > 1e-9 for a, b in zip(xy, d["text_xy"])) and d.get("view") not in moves:
            same = sum(1 for e in layout["dimensions"] if e.get("name") == d["name"])
            dims[d["name"] if same == 1 else "%s@%s" % (d["name"], d["view"])] = xy
    known = ({v.get("object") for v in layout["views"]} | {n.get("object") for n in layout["notes"]}
             | {d.get("object") for d in layout.get("dimensions", [])}
             | {a.get("object") for a in layout.get("symbols", []) + layout.get("tables", [])}
             # leader lines opened from the file (annshow): part of their note or symbol, not added views
             | {a.get("leader") for a in layout.get("symbols", []) + layout.get("notes", [])})
    added, added_notes = [], []
    from . import dimadd        # dimensions added in a view: copies of a reference dimension (drw-dimadd-02), off
    dim_adds = []               # until checked in SOLIDWORKS (drw-dimadd-open-01)
    for sheet_name, p in pages.items():
        for o in p.Views:
            if o.Name not in known and o.TypeId == "TechDraw::DrawViewAnnotation":
                text = "\n".join(o.Text)
                from . import addnote   # notes of several lines: addnote.MULTILINE (off until checked)
                if not text.strip() or ("\n" in text and not addnote.MULTILINE):
                    refused.append("note %r was added (added notes must be one line of text for now)" % text)
                elif any(not line.strip() for line in text.split("\n")):
                    refused.append("note %r was added with an empty line (not saved yet)" % text)
                else:
                    added_notes.append((text, (o.X.Value / 1000, o.Y.Value / 1000), sheet_name))
                continue
            if o.Name not in known and o.TypeId == "TechDraw::DrawViewDimension":
                busy = set(dim_deletes) | set(dim_hides) | set(dim_shows)
                hit = _dimension_template(doc, layout, o, busy) if dimadd.ENABLED else None
                host = doc.getObject(next((v.get("object") for v in layout["views"]
                                           if hit and v["name"] == hit[0]), "") or "")
                if hit is None or host is None:
                    refused.append(_added_dimension(o) if not dimadd.ENABLED else
                                   "a dimension (%s) was added (only a reference dimension on edges another reference "
                                   "dimension of the same view and type already measures is saved yet)" % o.Label)
                else:
                    dim_adds.append((hit[0], hit[1], ((o.X.Value + host.X.Value) / 1000,
                                                      (o.Y.Value + host.Y.Value) / 1000)))
                continue
            if o.Name not in known:
                spec, why = _added_view(doc, layout, o, sheet_name, [a["name"] for a in added])
                if spec is None:
                    refused.append(why)
                else:
                    added.append(spec)
    gone = {v["name"] for v in deleted}
    for v in deleted:
        kids = [c["name"] for c in layout["views"] if c.get("parent") == v["name"] and c["name"] not in gone]
        if kids:
            refused.append("view %s was deleted but its projected view%s %s %s kept"
                           % (v["name"], "s" if len(kids) > 1 else "", ", ".join(kids), "are" if len(kids) > 1 else "is"))
    deleted.sort(key=lambda v: (v.get("kind") != "alternate", v.get("kind") != "projected"))
    from . import annsave  # center marks, cosmetic lines, symbols (refused until measured); labels and names
    cmark_deletes = []                          # whole center marks deleted: written natively (cmarkedit.py)
    symbol_edits = {"deletes": [], "moves": {}}  # symbols deleted or moved: written natively (symedit.py)
    note_edits = {}                             # note colour / leader removed: notefmt.py (when ENABLED)
    refused += annsave.refusals(doc, layout, cmark_deletes, symbol_edits, note_edits=note_edits)
    from . import saveguard   # edits the writer cannot store are refused, not lost; display style written (viewprops)
    display_edits = {}
    visibility_edits = {}                       # views hidden or shown: viewhide.py (when ENABLED)
    rotation_edits = {}                         # views rotated: viewrot.py (when ENABLED)
    tangent_edits = {}                          # tangent edges shown/hidden: viewprops (when TANGENT)
    sheet_edits = {}                            # sheet scale changed: sheetscale.py (when ENABLED)
    caption_edits = {}                          # captions typed under a view: notes (caption.py, when ENABLED)
    refused += saveguard.refusals(doc, layout, display_edits, visibility_edits, rotation_edits, tangent_edits,
                                  sheet_edits, caption_edits, note_edits=note_edits)
    if note_edits:
        from . import notefmt
        try:
            notefmt.apply(source.read_bytes(), note_edits)   # dry run on the original: refuse early
        except notefmt.NoteFormatRefused as exc:
            refused.append(str(exc))
    if caption_edits:   # written by the added-note writer, placed under the view's stored outline
        from . import caption
        for name in sorted(set(caption_edits) & (set(moves) | set(scales))):
            refused.append("view %s was moved or rescaled and given a caption: save the move first, then the "
                           "caption" % name)
            del caption_edits[name]
        try:
            added_notes += caption.notes_for(source.read_bytes(), layout, caption_edits)
        except caption.CaptionRefused as exc:
            refused.append("caption: %s" % exc)
    for n in layout["notes"]:   # a note attached to a turned view turns with it in the file (drwrot-w01 W75)
        if n.get("view") in rotation_edits and n["text"] in notes:
            refused.append("note %r is attached to view %s, which was turned: turn the view and move its notes in two "
                           "saves" % (n["text"], n["view"]))
    if display_edits:
        from . import viewprops
        try:
            saveguard.apply_display(source.read_bytes(), display_edits)   # dry run on the original: refuse early
        except viewprops.ViewPropsError as exc:
            refused.append("display style: %s" % exc)
    if tangent_edits:
        from . import viewprops
        try:
            saveguard.apply_tangent(source.read_bytes(), tangent_edits)   # dry run on the original: refuse early
        except viewprops.ViewPropsError as exc:
            refused.append("tangent edges: %s" % exc)
    if symbol_edits["deletes"] or symbol_edits["moves"] or symbol_edits.get("texts") or symbol_edits.get("cells") \
            or symbol_edits.get("carry") or symbol_edits.get("balloon_texts"):
        from . import symedit
        try:   # dry run: refuse early. Symbols carried with their moved view first (symedit.carry_on): a symbol
            # move of a carried symbol starts where the carry put it (annsave.refusals)
            annsave.apply_symbol_edits(symedit.carry(source.read_bytes(), annsave.carry_list(layout, symbol_edits)),
                                       symbol_edits)
        except symedit.SymbolRefused as exc:
            refused.append(str(exc))
    if cmark_deletes:
        from . import cmarkedit
        try:
            annsave.apply_center_mark_deletes(source.read_bytes(), cmark_deletes)   # dry run: refuse early
        except cmarkedit.CenterMarkRefused as exc:
            refused.append("center mark%s %s deleted: %s" % ("s" if len(cmark_deletes) > 1 else "",
                                                             ", ".join(cmark_deletes), exc))
    if dim_adds:
        try:
            dimadd.add(source.read_bytes(), dim_adds)   # dry run on the original: refuse early
        except dimadd.DimensionAddRefused as exc:
            refused.append("dimension%s added to %s: %s" % ("s" if len(dim_adds) > 1 else "",
                                                           ", ".join(sorted({v for v, _n, _xy in dim_adds})), exc))
    if dim_deletes:
        try:
            dimdelete.delete(source.read_bytes(), dim_deletes)   # dry run on the original: refuse early
        except dimdelete.DimensionRefused as exc:
            refused.append("dimension%s %s deleted: %s" % ("s" if len(dim_deletes) > 1 else "",
                                                           ", ".join("%s in %s" % (n, v) for v, n in dim_deletes),
                                                           exc))
    if dim_hides or dim_shows:
        try:
            dimhide.show(dimhide.hide(source.read_bytes(), dim_hides), dim_shows)   # dry run: refuse early
        except dimhide.DimensionHideRefused as exc:
            refused.append("dimension%s %s hidden or shown: %s"
                           % ("s" if len(dim_hides) + len(dim_shows) > 1 else "",
                              ", ".join("%s in %s" % (n, v) for v, n in dim_hides + dim_shows), exc))
    labels = annsave.label_edits(doc, layout)   # written natively after the writer (labeledit.py)
    label_names = None
    if labels["renames"] or labels["letters"]:
        from . import labeledit
        try:
            dry = annsave.apply_label_edits(source.read_bytes(), labels)   # dry run on the original: refuse early
        except labeledit.LabelRefused as exc:
            refused.append(str(exc))
        else:
            try:
                label_names = _label_names(source, dry)
            except Exception:
                label_names = None
            if label_names is None:
                refused.append("view labels were changed but the new view names do not read back")
    from . import dimtextsave   # dimension text edits (prefix, suffix, whole text): nothing while not ENABLED
    dim_texts, why = dimtextsave.edits(doc, layout, {v["name"] for v in deleted})
    refused += why
    if dim_texts:
        refused += dimtextsave.dry_run(source.read_bytes(), dim_texts)     # on the original: refuse early
    writer._require(not refused, "This drawing can be saved as SOLIDWORKS only with view moves and scales, note moves, "
                    "one-line note text edits, added one-line notes, deleted sheet notes, deleted views, added Right, Isometric or projected Top, Bottom, Left or Right views, view renames, "
                    "detail and section label letters, whole center marks deleted, and linked part edits for now. "
                    "Undo these changes or save as FreeCAD: " + "; ".join(refused))
    # linked models, checked before anything is written (D4, D5): an unchanged one is copied beside the new
    # drawing unless the same bytes are already there; a different file with its name there is refused (the
    # drawing would show that part). An edited one is exported to a temp folder now and moved in after the drawing.
    companions, copies, edited = [], [], []
    for m in layout.get("models", []):
        src = Path(m["path"])
        dst = target.with_name(src.name)
        objs = [doc.getObject(n) for n in m["sources"]]
        changed = "shape_key" in m and _shape_key(objs) != m["shape_key"]
        if changed:
            writer._require(src.suffix.lower() == ".sldprt", "Edited assemblies inside a drawing are not saved yet")
            writer._require(not _same_file(dst, src),
                            "Save the drawing to another folder so the edited part does not overwrite the original")
            edited.append((objs, dst))
        elif not _same_file(dst, src):
            if dst.exists():
                writer._require(src.is_file() and dst.read_bytes() == src.read_bytes(),
                                "A different %s already sits in %s; the drawing would show that part. Save to "
                                "another folder or move that file away" % (dst.name, dst.parent))
            else:
                writer._require(src.is_file(), "The drawing's part %s is no longer on disk" % src)
                copies.append((src, dst))
    # a projected view follows its parent's scale (SOLIDWORKS): drop the child entries that only follow
    for v in layout["views"]:
        if v.get("kind") == "projected" and v.get("parent") in scales and v["name"] in scales:
            parent = next(p for p in layout["views"] if p["name"] == v["parent"])
            if abs(scales[v["name"]] - v["scale"] * scales[v["parent"]] / parent["scale"]) < 1e-12:
                del scales[v["name"]]
    if sheet_edits:   # the views that follow the sheet scale changed with it: that is the sheet edit, not theirs
        writer._require(len(sheet_edits) == 1 and len(layout["sheets"]) == 1,
                        "Changing the sheet scale is saved only on drawings with one sheet")
        (sheet_name, sheet_new), = sheet_edits.items()
        q = sheet_new / layout["sheets"][0]["scale"]
        for v in layout["views"]:
            if v["name"] in scales and abs(scales[v["name"]] - v["scale"] * q) < 1e-12:
                del scales[v["name"]]
        writer._require(not scales and not moves,
                        "The sheet scale and view %s were changed together: save the sheet scale change on its own "
                        "first, then move or rescale views" % ", ".join(sorted(set(scales) | set(moves))))
    if dims:
        try:
            from slddrw_dims import edit as dims_edit
        except ImportError:
            dims_edit = None
        if dims_edit is not None:  # the label mover needs the view names to tell "D1@Drawing View2" apart
            from ..sldasm import container
            kw = container.read(str(source)).get("KeyWords")
            writer.dimension_label_editor = (
                lambda definition, name, xy: dims_edit.move_dimension_text(definition, name, xy, kw))

    # every pass on the bytes in memory, in write order (D1, D3): a refusal anywhere leaves no file behind
    original = source.read_bytes()
    sheet_report = None
    if sheet_edits:      # first, on the original bytes: the passes below see the drawing at its new sheet scale
        from . import sheetscale
        try:
            original, sheet_report = sheetscale.plan(original, layout, sheet_new, str(source))
        except sheetscale.SheetScaleRefused as exc:
            writer._require(False, "The sheet scale cannot be saved as SOLIDWORKS yet: %s" % exc)
    # note text edits that change the number of characters renumber the archive (noteresize); same length stays
    # with the writer's in-place edit
    resized = {old: new for old, new in texts.items() if len(old) != len(new)}
    same = {old: new for old, new in texts.items() if old not in resized}
    raw, report = writer.build(original, str(source), moves, notes, halves, note_texts=same, dimension_moves=dims,
                               view_scales=scales)
    if sheet_report:
        report["sheet_scale"] = sheet_report["sheet_scale"]
        report["changed_values"] += sheet_report.get("changed_values", 0)
    from . import viewnote
    if moves and viewnote.CARRY:   # a moved view's notes keep their place on the page, attached to the moved view
        from ..sldasm import container
        arch = container.parse(raw)
        lay = dict(layout, notes=[dict(n, text=same.get(n["text"], n["text"])) for n in layout["notes"]])
        try:
            new_def = viewnote.carry(arch.get("Contents/Definition"), lay, moves)
        except Exception as exc:
            writer._require(False, "Moving a view with notes inside it cannot be saved as SOLIDWORKS yet: %s. Save "
                                   "as FreeCAD instead." % exc)
        if new_def != arch.get("Contents/Definition"):
            raw = container.repack(arch, {"Contents/Definition": new_def})
            report["view_notes_carried"] = True
    if dim_texts:
        try:
            raw = dimtextsave.apply(raw, dim_texts)
        except Exception as exc:
            writer._require(False, "Dimension text edits cannot be saved as SOLIDWORKS yet: %s. Save as FreeCAD "
                                   "instead." % exc)
        report["dimension_texts"] = {n: p for n, _v, p in dim_texts}
    if resized:
        from . import noteresize
        for old, new in resized.items():
            try:
                raw = noteresize.resize_note(raw, old, new)
            except Exception as exc:
                writer._require(False, "Note %r changed to %r cannot be saved as SOLIDWORKS yet: %s. Save as FreeCAD "
                                       "instead." % (old, new, exc))
        report.setdefault("note_texts", {}).update(resized)
    if deleted_notes:
        from . import delnote
        for text in deleted_notes:
            try:
                raw = delnote.delete_note(raw, text, in_views=text in view_note_texts)
            except Exception as exc:
                writer._require(False, "Deleting note %r cannot be saved as SOLIDWORKS yet: %s. Save as FreeCAD "
                                       "instead." % (text, exc))
        report["deleted_notes"] = list(deleted_notes)
    if deleted:
        from . import altdel, delview
        for v in deleted:
            try:
                if v.get("kind") == "alternate":   # an Alternate Position view (altdel.py; refused unless ENABLED)
                    raw = altdel.delete_alternate(raw, v["name"])
                    continue
                raw = delview.delete_view(raw, v["name"])
            except Exception as exc:
                writer._require(False, "Deleting view %s cannot be saved as SOLIDWORKS yet: %s. Save as FreeCAD instead."
                                % (v["name"], exc))
        report["deleted_views"] = [v["name"] for v in deleted]
    if added:
        from . import addview
        for a in added:
            if a.get("kind") == "section":
                from . import addsection
                try:
                    raw = addsection.add_section(raw, a["parent"], a["part_title"], a["letter"], sheet=a["sheet"],
                                                 direction=a["direction"])
                except Exception as exc:
                    writer._require(False, "Section view %s-%s cannot be saved as SOLIDWORKS yet: %s. Save as FreeCAD "
                                    "instead." % (a["letter"], a["letter"], exc))
                continue
            if a.get("kind") == "detail":
                from . import adddetail
                try:
                    sc = a["geom"]["scale"]          # relative to the parent, as SOLIDWORKS labels it
                    text = ("%g : 1" % sc) if sc >= 1 else ("1 : %g" % (1 / sc))
                    raw = adddetail.add_detail(raw, a["parent"], a["part_title"], a["letter"], text, a["sheet"],
                                               geom=a["geom"], parent_scale=a["parent_scale"])
                except Exception as exc:
                    writer._require(False, "Detail view %s cannot be saved as SOLIDWORKS yet: %s. Save as FreeCAD "
                                    "instead." % (a["name"], exc))
                continue
            try:
                raw = addview.add_view(raw, a["name"], a["part_title"], a["centre"], a["scale"], a["geom_box"],
                                       a["origin"], a["orientation"], a["parent"], a["configuration"], a["sheet"],
                                       model_box=a.get("model_box"),
                                       use_sheet_scale=a.get("use_sheet_scale", False), **_projection(a))
            except Exception as exc:
                writer._require(False, "View %s cannot be saved as SOLIDWORKS yet: %s. Save as FreeCAD instead."
                                % (a["name"], exc))
        report["added_views"] = [a["name"] for a in added]
    if added_notes:
        from . import addnote
        for text, xy, sheet in added_notes:
            try:
                raw = addnote.add_note(raw, text, xy, sheet)
            except Exception as exc:
                writer._require(False, "Note %r cannot be saved as SOLIDWORKS yet: %s. Save as FreeCAD instead."
                                % (text, exc))
        report["added_notes"] = [t for t, _xy, _s in added_notes]
    if symbol_edits.get("carry"):   # symbols carried with their moved view (symedit.carry_on), before their moves
        from . import symedit
        try:
            raw = symedit.carry(raw, annsave.carry_list(layout, symbol_edits))
        except symedit.SymbolRefused as exc:
            writer._require(False, "Symbols moved with their view cannot be saved in SOLIDWORKS format yet: %s" % exc)
        report["symbols_carried"] = sorted(symbol_edits["carry"])
    if symbol_edits["deletes"] or symbol_edits["moves"] or symbol_edits.get("texts") or symbol_edits.get("cells") \
            or symbol_edits.get("balloon_texts"):
        from . import symedit
        try:
            raw = annsave.apply_symbol_edits(raw, symbol_edits)
        except symedit.SymbolRefused as exc:
            writer._require(False, "Symbols cannot be saved in SOLIDWORKS format yet: %s" % exc)
        report["symbols_deleted"] = list(symbol_edits["deletes"])
        report["symbols_moved"] = sorted(symbol_edits["moves"])
        report["symbol_texts"] = sorted(symbol_edits.get("texts") or {})
        if symbol_edits.get("balloon_texts"):
            report["balloon_texts"] = sorted(symbol_edits["balloon_texts"])
        report["table_cells"] = sorted(name for _k, name, _b, _a in symbol_edits.get("cells") or [])
    if cmark_deletes:
        from . import cmarkedit
        try:
            raw = annsave.apply_center_mark_deletes(raw, cmark_deletes)
        except cmarkedit.CenterMarkRefused as exc:
            writer._require(False, "Center marks %s cannot be deleted in SOLIDWORKS format yet: %s"
                            % (", ".join(cmark_deletes), exc))
        report["center_marks_deleted"] = list(cmark_deletes)
    if dim_adds:   # first: the copies are made of dimensions as the file has them
        try:
            raw, names = dimadd.add(raw, dim_adds)
        except dimadd.DimensionAddRefused as exc:
            writer._require(False, "Dimensions added to %s cannot be saved in SOLIDWORKS format yet: %s"
                            % (", ".join(sorted({v for v, _n, _xy in dim_adds})), exc))
        report["dimensions_added"] = ["%s@%s (copy of %s)" % (n, v, c) for (v, c, _xy), n in zip(dim_adds, names)]
    if dim_deletes:
        try:
            raw = dimdelete.delete(raw, dim_deletes)
        except dimdelete.DimensionRefused as exc:
            writer._require(False, "Dimensions %s cannot be deleted in SOLIDWORKS format yet: %s"
                            % (", ".join("%s in %s" % (n, v) for v, n in dim_deletes), exc))
        report["dimensions_deleted"] = ["%s@%s" % (n, v) for v, n in dim_deletes]
    if dim_hides:
        try:
            raw = dimhide.hide(raw, dim_hides)
        except dimhide.DimensionHideRefused as exc:
            writer._require(False, "Dimensions %s cannot be hidden in SOLIDWORKS format yet: %s"
                            % (", ".join("%s in %s" % (n, v) for v, n in dim_hides), exc))
        report["dimensions_hidden"] = ["%s@%s" % (n, v) for v, n in dim_hides]
    if dim_shows:
        try:
            raw = dimhide.show(raw, dim_shows)
        except dimhide.DimensionHideRefused as exc:
            writer._require(False, "Dimensions %s cannot be shown again in SOLIDWORKS format yet: %s"
                            % (", ".join("%s in %s" % (n, v) for v, n in dim_shows), exc))
        report["dimensions_shown"] = ["%s@%s" % (n, v) for v, n in dim_shows]
    if labels["renames"] or labels["letters"]:
        from . import labeledit
        try:
            raw = annsave.apply_label_edits(raw, labels)
        except labeledit.LabelRefused as exc:
            writer._require(False, str(exc))
        report["labels"] = labels
    if note_edits:
        from . import notefmt
        try:
            raw = notefmt.apply(raw, note_edits)
        except notefmt.NoteFormatRefused as exc:
            writer._require(False, "Note colours and leaders cannot be saved as SOLIDWORKS yet: %s" % exc)
        report["note_formats"] = {k: dict(v) for k, v in note_edits.items()}
    if display_edits:
        from . import viewprops
        try:
            raw = saveguard.apply_display(raw, display_edits)
        except viewprops.ViewPropsError as exc:
            writer._require(False, "View display styles cannot be saved as SOLIDWORKS yet: %s" % exc)
        report["display_styles"] = dict(display_edits)
    if tangent_edits:
        from . import viewprops
        try:
            raw = saveguard.apply_tangent(raw, tangent_edits)
        except viewprops.ViewPropsError as exc:
            writer._require(False, "Tangent edges cannot be saved as SOLIDWORKS yet: %s" % exc)
        report["tangent_edges"] = dict(tangent_edits)
    if visibility_edits:
        from . import viewhide
        from ..sldasm import container
        try:   # on the bytes as they are now (earlier passes may have moved records): read the layout again
            now = reader.read_streams(container.parse(raw).get, str(source))
            raw = viewhide.apply(raw, now, visibility_edits)
        except viewhide.HideRefused as exc:
            writer._require(False, "Hidden or shown views cannot be saved as SOLIDWORKS yet: %s" % exc)
        report["views_hidden"] = sorted(n for n, h in visibility_edits.items() if h)
        report["views_shown"] = sorted(n for n, h in visibility_edits.items() if not h)
    if rotation_edits:
        from . import viewrot
        from ..sldasm import container
        try:   # on the bytes as they are now; the outline from the part FreeCAD draws (checked against the old one)
            now = reader.read_streams(container.parse(raw).get, str(source))
            raw = viewrot.apply(raw, now, {n: a for n, (a, _o) in rotation_edits.items()},
                                {n: _rotation_extent(doc.getObject(o)) for n, (_a, o) in rotation_edits.items()})
        except viewrot.RotateRefused as exc:
            writer._require(False, "Rotated views cannot be saved as SOLIDWORKS yet: %s" % exc)
        report["views_rotated"] = {n: round(math.degrees(a), 6) for n, (a, _o) in rotation_edits.items()}
    from . import thumbs   # slddrwthumbs050: the FreeCAD-drawn sheet as PreviewPNG / Images/Sheet_0 (off by default)
    if thumbs.ENABLED:
        try:
            from swstyle import drawthumb
            page = pages.get(layout.get("active_sheet")) or next(iter(pages.values()), None)
            png = drawthumb.page_png(page) if page is not None else None
            if png:
                raw = thumbs.with_thumbnails(raw, png)
                report["thumbnail"] = page.Label
        except Exception as exc:   # a missing picture never blocks the save; SOLIDWORKS draws the views itself
            App.Console.PrintWarning("FreeWorks: no drawing thumbnail (%s)\n" % exc)
    # read the finished bytes back once (D8); renamed and re-lettered views are looked up by their new names
    _final_check(writer, raw, source, layout, moves, scales, deleted, added, added_notes, texts, deleted_notes,
                 label_names, dim_deletes, dim_hides, dim_shows,
                 [(v, c, n) for (v, c, _), n in zip(dim_adds, names)] if dim_adds else [])

    # edited parts: exported now into a temp folder beside the target, moved in after the drawing (D5)
    staged = []
    tmpdir = None
    try:
        if edited:
            from .. import save as fwsave
            tmpdir = Path(tempfile.mkdtemp(prefix=".fw-parts-", dir=str(target.parent)))
            for objs, dst in edited:
                tmp = tmpdir / dst.name
                fwsave.export_part(objs, str(tmp))
                writer._require(tmp.is_file() and tmp.stat().st_size > 0, "The edited part %s was not written" % dst.name)
                staged.append((tmp, dst))
        # saving over the opened drawing keeps its old bytes as .bak (D2)
        if _same_file(target, source):
            bak = target.with_name(target.name + ".bak")
            writer.publish(bak, original)
            report["backup"] = str(bak)
        writer.publish(target, raw)
        for tmp, dst in staged:
            if dst.exists():
                writer.publish(dst.with_name(dst.name + ".bak"), dst.read_bytes())
            os.replace(str(tmp), str(dst))
            companions.append((dst.name, "edited"))
        for src, dst in copies:
            writer.publish(dst, src.read_bytes())
            companions.append((dst.name, "copied"))
    finally:
        if tmpdir is not None:
            shutil.rmtree(str(tmpdir), ignore_errors=True)
    report["models"] = companions
    # projected views followed their parent's new scale in the file: show the same in FreeCAD
    for v in layout["views"]:
        parent = next((p for p in layout["views"] if p["name"] == v.get("parent")), None)
        if v.get("kind") == "projected" and parent is not None and parent["name"] in scales:
            obj = doc.getObject(v.get("object") or "")
            if obj is not None:
                obj.Scale = v["scale"] * scales[parent["name"]] / parent["scale"]
    doc.recompute()
    App.Console.PrintMessage("Drawing saved: %s (%d stored values changed; views %s; notes %s). "
                             "Not yet checked in SOLIDWORKS for this layout.\n"
                             % (target.name, report["changed_values"], sorted(moves), sorted(notes)))
    return report

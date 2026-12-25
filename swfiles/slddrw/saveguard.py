# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDDRW: edits the native writer cannot store are REFUSED in plain words, never silently lost.

The 12-04 save audit (14 SOLIDWORKS drawings, one FreeCAD edit each, saved and compared with a no-op save) found
these edits saved as if nothing had changed: view rotation, hidden lines shown/removed, tangent edges, view hidden,
view caption, sheet scale, a detail circle's size or place, a section line's place, a note's font size, colour or
font, a balloon's text, hatches added to a view. record() keeps what each had when the drawing was opened;
refusals() names every one that changed.

View Display Style is WRITTEN when viewprops.ENABLED (drw-witness-07 table; drwprops-e2e-01: SOLIDWORKS opened our
style writes 0/0 with the same style and edges as its own saves, 16/16 on 4 parts). Until then it is refused too.
apply_display() writes the asked styles after the other edits.

Tangent edges (FreeCAD's SmoothVisible: visible / hidden) are WRITTEN when viewprops.ENABLED and viewprops.TANGENT
and the table has tangent fields (drwprops-w03, learned by tools/learn_tangent_w03.py); the view's stored mode is
read when the drawing opens and shown (SmoothVisible). "Visible with font" has no FreeCAD twin: such a view opens
with tangent edges shown, and is written back unchanged unless the user hides them. apply_tangent() writes them.
"""
import json

META = "FreeWorksSaveGuard"
GUARD = True            # refuse instead of losing the edit (the audit's silent drops)
TOL = 1e-9


def _vec(v):
    return [float(v.x), float(v.y), float(v.z)]


def _view_state(obj):
    st = {"rotation": float(getattr(obj, "Rotation", 0) or 0), "caption": getattr(obj, "Caption", "") or "",
          "visible": bool(getattr(obj, "Visibility", True))}
    if obj.TypeId in ("TechDraw::DrawViewDetail", "TechDraw::DrawViewSection"):
        st["reference"] = str(getattr(obj, "Reference", "") or getattr(obj, "SectionSymbol", "") or "")
    if obj.TypeId == "TechDraw::DrawViewDetail":
        st["radius"] = float(getattr(obj.Radius, "Value", obj.Radius))
        st["anchor"] = _vec(obj.AnchorPoint)
    if obj.TypeId == "TechDraw::DrawViewSection":
        st["origin"] = _vec(obj.SectionOrigin)
        st["normal"] = _vec(obj.SectionNormal)
    return st


def caption_follows_letter(was, now):
    """True when a detail / section view's caption changed only because its letter did: FreeCAD 26.3 rewrites the
    caption ("DETAIL <letter>") when the Reference changes, so the letter edit (saved or refused on its own) is
    not also a caption edit."""
    old, new = was.get("reference"), now.get("reference")
    return bool(new) and old is not None and old != new and new in (now.get("caption") or "")


def _note_state(obj):
    return {"size": float(getattr(obj.TextSize, "Value", obj.TextSize)), "color": list(obj.TextColor)[:3],
            "font": getattr(obj, "Font", "") or "", "style": str(getattr(obj, "TextStyle", "") or "")}


def record(doc, layout, source_bytes=None):
    """Called by open_drawing once its views and notes exist: what each had when opened, and each view's stored
    display style (the view shows it: SWDisplayStyle, and hidden lines for HLV and Wireframe)."""
    from . import viewprops
    views = {v["name"]: doc.getObject(v.get("object") or "") for v in layout["views"]}
    views = {k: o for k, o in views.items() if o is not None}
    styles, tangents = {}, {}
    if source_bytes is not None:
        names = [v.get("internal_name") or v["name"] for v in layout["views"] if v["name"] in views]
        try:
            styles = viewprops.read_styles(source_bytes, names)
        except Exception:
            styles = {}
        try:
            tangents = viewprops.read_tangents(source_bytes, names) if viewprops.tangent_measured() else {}
        except Exception:
            tangents = {}
    out = {"views": {}, "notes": {}, "pages": {}, "symbols": {}, "hatched": []}
    for v in layout["views"]:
        obj = views.get(v["name"])
        if obj is None:
            continue
        style = styles.get(v.get("internal_name") or v["name"])
        if style is not None:
            try:
                if "SWDisplayStyle" not in obj.PropertiesList:
                    obj.addProperty("App::PropertyString", "SWDisplayStyle", "FreeCAD", "Display Style")
                obj.SWDisplayStyle = viewprops.STYLE_NAMES[style]
                obj.HardHidden = style in ("hlv", "wireframe")
            except Exception:
                pass
        tangent = tangents.get(v.get("internal_name") or v["name"]) or v.get("tangent")
        if tangent is not None:
            try:
                obj.SmoothVisible = tangent != "hidden"
            except Exception:
                pass
        st = _view_state(obj)
        if v.get("kind") == "alternate" or any(a.get("kind") == "alternate" and a.get("parent") == v["name"]
                                               for a in layout["views"]):
            st["placement"] = [float(getattr(obj.X, "Value", obj.X)), float(getattr(obj.Y, "Value", obj.Y)),
                               float(obj.Scale)]
            st["alternate"] = v.get("kind") == "alternate"
        st["display"] = style
        st["tangent"] = tangent
        st["asked"] = viewprops.props_spec(obj)
        out["views"][obj.Name] = st
    for n in layout.get("notes", []):
        obj = doc.getObject(n.get("object") or "")
        if obj is not None and obj.TypeId == "TechDraw::DrawViewAnnotation":
            out["notes"][obj.Name] = _note_state(obj)
    for p in doc.Objects:
        if p.TypeId == "TechDraw::DrawPage":
            out["pages"][p.Name] = float(p.Scale)
    for a in layout.get("symbols", []):
        obj = doc.getObject(a.get("object") or "")
        if obj is not None and obj.TypeId == "TechDraw::DrawViewBalloon":
            out["symbols"][obj.Name] = getattr(obj, "Text", "")
    out["hatched"] = sorted(o.Name for o in doc.Objects if o.TypeId in ("TechDraw::DrawHatch", "TechDraw::DrawGeomHatch"))
    try:   # every other user-settable property of the opened items (propguard: the 12-05 sweep)
        from . import propguard
        out["props"] = propguard.record(doc, layout)
        out["file"] = propguard.file_state(doc)
    except Exception:
        pass
    doc.Meta = {**doc.Meta, META: json.dumps(out)}
    return out


def refusals(doc, layout, display_edits, visibility_edits=None, rotation_edits=None, tangent_edits=None,
             sheet_edits=None, caption_edits=None, note_edits=None):
    """Plain sentences for the edits the writer would lose. ``display_edits`` gets {view name: style key} for
    display style changes the writer can store (viewprops.ENABLED); ``visibility_edits`` gets {view name: True
    (hidden) / False (shown)} when viewhide.ENABLED; ``rotation_edits`` gets {view name: (angle in radians,
    counter-clockwise, as FreeCAD's Rotation, view object name)} when viewrot.ENABLED; ``tangent_edits`` gets
    {view name: "visible" / "hidden"} when viewprops.ENABLED and viewprops.TANGENT and the file's mode was read;
    ``sheet_edits`` gets {sheet name: new scale} when sheetscale.ENABLED; ``caption_edits`` gets {view name:
    caption text} for a one-line caption typed on a view that had none, when caption.ENABLED (saved as a note);
    ``note_edits`` gets {note text: {"colour": (r, g, b)}} for a note whose colour alone changed, when
    notefmt.ENABLED (drw-noteleader-02 N04)."""
    from . import viewprops
    if META not in doc.Meta:
        return []
    was = json.loads(doc.Meta[META])
    out = []
    names = {v.get("object"): v for v in layout["views"]}
    for oname, st in was["views"].items():
        obj = doc.getObject(oname)
        v = names.get(oname) or {}
        if obj is None:
            from . import altdel
            if st.get("alternate") and not altdel.ENABLED:
                out.append("Alternate Position view %s was deleted (not saved yet)" % v.get("name", oname))
            continue                      # deleted: delview's business
        label = v.get("name") or obj.Label
        now = _view_state(obj)
        if "placement" in st:
            at = [float(getattr(obj.X, "Value", obj.X)), float(getattr(obj.Y, "Value", obj.Y)), float(obj.Scale)]
            if any(abs(a - b) > 1e-6 for a, b in zip(at, st["placement"])):
                out.append("view %s %s moved or rescaled (views with an Alternate Position are not saved moved yet)"
                           % (label, "is an Alternate Position view and was" if st.get("alternate") else "was"))
            if st.get("alternate"):
                now["visible"] = st["visible"]   # shown or hidden in FreeCAD only; the file is unchanged
        if abs(now["rotation"] - st["rotation"]) > TOL:
            from . import viewrot
            if viewrot.ENABLED and rotation_edits is not None and v.get("name") and abs(st["rotation"]) <= TOL:
                import math
                rotation_edits[v["name"]] = (math.radians(now["rotation"]), oname)
            else:
                out.append("view %s was rotated (%s)" % (label, "rotating a view rotated already is not saved yet"
                                                         if viewrot.ENABLED else "view rotation is not saved yet"))
        if now["visible"] != st["visible"]:
            from . import viewhide
            if viewhide.ENABLED and visibility_edits is not None and v.get("name"):
                visibility_edits[v["name"]] = not now["visible"]
            else:
                out.append("view %s was %s (hiding views is not saved yet)"
                           % (label, "hidden" if not now["visible"] else "shown"))
        if now["caption"] != st["caption"] and not caption_follows_letter(st, now):
            from . import caption
            text = now["caption"]
            if caption.ENABLED and caption_edits is not None and v.get("name") and not st["caption"] and \
                    text == text.strip() and text and "\n" not in text:
                caption_edits[v["name"]] = text
            elif caption.ENABLED:
                out.append("the caption of view %s was changed (only a one-line caption typed on a view without one "
                           "is saved, as a note under the view)" % label)
            else:
                out.append("the caption of view %s was changed (not saved yet)" % label)
        if "radius" in st and (abs(now["radius"] - st["radius"]) > TOL or
                               any(abs(a - b) > TOL for a, b in zip(now["anchor"], st["anchor"]))):
            out.append("the detail circle of view %s was moved or resized (not saved yet)" % label)
        if "origin" in st and any(abs(a - b) > TOL for a, b in zip(now["origin"] + now["normal"],
                                                                   st["origin"] + st["normal"])):
            out.append("the section line of view %s was moved (not saved yet)" % label)
        asked = viewprops.props_spec(obj)
        if asked["tangent"] != st["asked"]["tangent"]:
            if asked["tangent"] == st.get("tangent"):
                pass                       # back to what the file has
            elif viewprops.ENABLED and viewprops.TANGENT and tangent_edits is not None and st.get("tangent") \
                    and asked["tangent"] in viewprops.tangent_measured():
                tangent_edits[v.get("internal_name") or label] = asked["tangent"]
            else:
                out.append("tangent edges of view %s were changed (not saved yet)" % label)
        if asked["display"] != st["asked"]["display"]:
            if st["display"] is None:
                out.append("the display style of view %s was changed; in the file this view uses its parent view's "
                           "style or a style we cannot read, so changing it on its own is not saved yet" % label)
            elif asked["display"] == st["display"]:
                pass                       # back to what the file has
            elif viewprops.ENABLED and asked["display"] in viewprops.DISPLAY_STYLES and \
                    asked["display"] in viewprops.load_table()["display"]["values"]:
                display_edits[v.get("internal_name") or label] = asked["display"]
            else:
                out.append("the display style of view %s was changed to %s (not saved yet)"
                           % (label, viewprops.STYLE_NAMES.get(asked["display"], asked["display"])))
    for oname, st in was["notes"].items():
        obj = doc.getObject(oname)
        if obj is None:
            continue
        now = _note_state(obj)
        # bold / italic (TextStyle) was not compared and so was lost silently; layouts stored before have no "style"
        coloured = any(abs(a - b) > 1e-6 for a, b in zip(now["color"], st["color"]))
        same_rest = abs(now["size"] - st["size"]) <= TOL and now["font"] == st["font"] and \
            now["style"] == st.get("style", now["style"])
        from . import notefmt
        text = next((n.get("text") for n in layout.get("notes", []) if n.get("object") == oname), None)
        if coloured and same_rest and note_edits is not None and notefmt.ENABLED and text:
            if "\n".join(obj.Text) != text:
                out.append("the colour and the text of note %r were both changed: save them one at a time"
                           % text[:30])
            else:
                note_edits.setdefault(text, {})["colour"] = list(now["color"])
            continue
        if not same_rest or coloured:
            out.append("the font, size, bold / italic or colour of note %r was changed (not saved yet)"
                       % "\n".join(obj.Text)[:30])
    for oname, scale in was["pages"].items():
        p = doc.getObject(oname)
        if p is not None and abs(float(p.Scale) - scale) > TOL:
            from . import sheetscale
            if sheetscale.ENABLED and sheet_edits is not None:
                sheet_edits[p.Label] = float(p.Scale)
                continue
            out.append("the scale of sheet %s was changed (sheet scale is not saved yet; change the view scales)"
                       % p.Label)
    from . import symedit
    for oname, text in was["symbols"].items():
        obj = doc.getObject(oname)
        if obj is not None and getattr(obj, "Text", "") != text and not symedit.balloon_text_on():
            # with SlddrwBalloonText on, annsave saves the text or says why not
            out.append("the text of balloon %s was changed (not saved yet)" % text)
    hatched = sorted(o.Name for o in doc.Objects if o.TypeId in ("TechDraw::DrawHatch", "TechDraw::DrawGeomHatch"))
    new = [h for h in hatched if h not in was["hatched"]]
    if new:
        out.append("%d hatch(es) were added (hatches are not saved yet)" % len(new))
    if was.get("props"):
        from . import propguard
        out += propguard.refusals(doc, layout, was["props"]) + propguard.file_refusals(doc, was.get("file", {}))
    return out if GUARD else []


def apply_display(raw, display_edits):
    """Bytes of ``raw`` with each view's display style written (viewprops)."""
    from . import viewprops
    for name, style in sorted(display_edits.items()):
        raw = viewprops.set_view_props(raw, name, display=style)
    return raw


def apply_tangent(raw, tangent_edits):
    """Bytes of ``raw`` with each view's tangent-edge mode written (viewprops)."""
    from . import viewprops
    for name, mode in sorted(tangent_edits.items()):
        raw = viewprops.set_view_props(raw, name, tangent=mode)
    return raw

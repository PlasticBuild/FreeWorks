# SPDX-License-Identifier: LGPL-2.1-or-later
"""Plain words, and a way forward, when a part cannot be saved as a SOLIDWORKS part.

Save As to .SLDPRT tries, in order (save.export_part / save.save_part_document):
1. an imported part that was not changed: the original file, byte for byte (any feature layout, no SOLIDWORKS);
2. the standalone writer, for the feature layouts it was measured on;
3. SOLIDWORKS itself, when it is installed and allowed in Options (any layout: it rebuilds the features);
4. otherwise a NotWritable error: what happened in plain words, the technical reason as details, and the
   actions that do work here (STEP, FreeCAD file, put a loose solid into a Body, save just the active Body).

The text builders are plain functions (no Qt) so they can be tested without FreeCAD's GUI."""
import os
import re

STEP = "step"
FCSTD = "fcstd"
MAKE_BODY = "make_body"
ONE_BODY = "one_body"
CANCEL = "cancel"

LABELS = {STEP: "Save as STEP...", FCSTD: "Save as FreeCAD file...", MAKE_BODY: "Put it in a Body and save",
          CANCEL: "Cancel"}

_LAYOUT_PREFIX = "The document is outside the supported standalone layout."


def _save():
    from . import save
    return save


def feature_labels(body, limit=6):
    """The labels of a body's features in tree order, shortened for a message."""
    names = []
    for obj in getattr(body, "Group", []) or []:
        type_id = getattr(obj, "TypeId", "")
        if type_id.startswith(("PartDesign::", "Sketcher::")) and type_id not in (
                "PartDesign::Plane", "PartDesign::Line", "PartDesign::Point", "PartDesign::CoordinateSystem"):
            names.append(getattr(obj, "Label", getattr(obj, "Name", "?")))
    if len(names) > limit:
        names = names[:limit] + ["and %d more" % (len(names) - limit)]
    return ", ".join(names)


def technical(exc):
    """The writer's own reason without the generic prefix (shown under Details)."""
    text = str(exc).strip()
    if text.startswith(_LAYOUT_PREFIX):
        text = text[len(_LAYOUT_PREFIX):].strip()
    return text


def _number(value):
    value = getattr(value, "Value", value)
    if isinstance(value, float):
        return "%.9g" % round(value, 9)
    return str(value)


def _point(p):
    return "(%s)" % ",".join(_number(getattr(p, axis, 0.0)) for axis in ("x", "y", "z"))


def _sketch_rows(sketch, *, canonical_axes=False):
    """Geometry and constraints of a sketch.

    A sketch edit need not change the solid: an unconsumed sketch, a construction line, a driven dimension.
    Without these rows such an edit looked 'unchanged' and Save As copied the original file over it."""
    rows = []
    placement = getattr(sketch, "Placement", None)
    if placement is not None:
        rows.append("P%s%s" % (_point(getattr(placement, "Base", None)),
                               ",".join(_number(v) for v in getattr(getattr(placement, "Rotation", None), "Q", ()))))
    for i, geo in enumerate(getattr(sketch, "Geometry", None) or []):
        parts = [getattr(geo, "TypeId", type(geo).__name__)]
        for name in ("StartPoint", "EndPoint", "Center", "Location", "XAxis", "Axis"):
            if hasattr(geo, name):
                point = getattr(geo, name)
                if canonical_axes and name in ("XAxis", "Axis"):
                    # FCStd may discard the sign of a zero axis component.
                    components = [float(getattr(point, axis)) for axis in ("x", "y", "z")]
                    parts.append("(" + ",".join("0" if v == 0.0 else v.hex() for v in components) + ")")
                else:
                    parts.append(_point(point))
        for name in ("X", "Y", "Z", "Radius", "MajorRadius", "MinorRadius", "FirstParameter", "LastParameter"):
            if hasattr(geo, name):
                parts.append(_number(getattr(geo, name)))
        try:
            parts.append("c%d" % bool(sketch.getConstruction(i)))
        except Exception:
            pass
        rows.append("g%d:%s" % (i, ":".join(parts)))
    for i, c in enumerate(getattr(sketch, "Constraints", None) or []):
        rows.append("k%d:%s" % (i, ":".join(_number(getattr(c, name, "")) for name in (
            "Type", "First", "FirstPos", "Second", "SecondPos", "Third", "ThirdPos", "Value", "Name",
            "Driving", "IsActive"))))
    return rows


def fingerprint(body, *, canonical_axes=False):
    """Shape plus feature tree (names, types, labels, main values, sketch geometry and constraints) of a body,
    and any sketch outside it, to tell 'unchanged' safely.

    Shape alone misses edits that leave the solid as it was (a rename, an edit undone by another, a change to
    a sketch no feature uses)."""
    from . import part as partmod
    rows = []
    group = list(getattr(body, "Group", []) or [])
    document = getattr(body, "Document", None)
    loose = [obj for obj in (getattr(document, "Objects", None) or [])
             if getattr(obj, "TypeId", "") == "Sketcher::SketchObject" and obj not in group]
    for obj in group + loose:
        values = []
        for prop in ("Type", "Length", "Length2", "Angle", "Angle2", "Reversed", "Midplane", "Offset", "Radius",
                     "Size", "Suppressed"):
            if prop in getattr(obj, "PropertiesList", ()):
                value = getattr(obj, prop, None)
                values.append("%s=%s" % (prop, getattr(value, "Value", value)))
        if getattr(obj, "TypeId", "") == "Sketcher::SketchObject":
            values.extend(_sketch_rows(obj, canonical_axes=canonical_axes))
        rows.append("%s/%s/%s[%s]" % (obj.Name, obj.TypeId, obj.Label, ";".join(values)))
    return "%s#%s" % (partmod.shape_key(body.Shape), "|".join(rows))


DATUMS = ("PartDesign::Plane", "PartDesign::Line", "PartDesign::Point", "PartDesign::CoordinateSystem")


def datum_check_enabled():
    """Post-0.5.0 trial switch (preference SaveNoticesDatumMoves, off by default): a moved datum plane, axis, point
    or coordinate system counts as a change, even when nothing built on it changed the solid."""
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("SaveNoticesDatumMoves", False)
    except Exception:
        return False


def datum_fingerprint(body):
    """Names, types, labels, placements and attachments of a body's datums. The feature fingerprint leaves them out,
    so a plane moved with nothing built on it looked unchanged and Save As copied the original file over it."""
    rows = []
    for obj in getattr(body, "Group", []) or []:
        if getattr(obj, "TypeId", "") not in DATUMS:
            continue
        values = []
        for prop in ("Placement", "AttachmentOffset"):
            placement = getattr(obj, prop, None) if prop in getattr(obj, "PropertiesList", ("Placement",)) else None
            if placement is not None:
                values.append("%s%s%s" % (prop[0], _point(getattr(placement, "Base", None)), ",".join(
                    _number(v) for v in getattr(getattr(placement, "Rotation", None), "Q", ()))))
        if "MapMode" in getattr(obj, "PropertiesList", ()):
            values.append("M=%s" % getattr(obj, "MapMode", ""))
        rows.append("%s/%s/%s[%s]" % (obj.Name, obj.TypeId, obj.Label, ";".join(values)))
    return "|".join(rows)


# 0.5.0 RC1: the other properties of the features, sketches and datums of a body (taper, symmetric extent, custom
# direction, attachment, a plane's offset, ...). The fingerprint above has only the main values, so a change to one of
# these that left the solid as it was (or broke a later feature) looked "unchanged" and Save As copied the original
# file over it with no word. Stored as opened (FwSourceProps); a part opened before it existed keeps the old check.
PROPS_SKIP = {"Label", "Label2", "Visibility", "ExpressionEngine", "Refine", "FuzzyTolerance", "AllowMultiFace",
              "SupportTransform", "ShapeMaterial", "AttacherEngine", "ResizeMode", "MakeInternals", "ArcFitTolerance",
              "Constraints", "Geometry", "ExternalGeometry", "Exports", "Tip", "Group", "BaseFeature", "Origin",
              "AddSubShape", "SuppressedShape", "Shape", "InternalShape", "Suppressed", "_Body", "Content",
              "OutList", "ElementMap"}
PROPS_TYPES_SKIP = ("Part::PropertyPartShape", "App::PropertyPythonObject", "App::PropertyMap", "App::PropertyUUID",
                    "App::PropertyExpressionEngine", "App::PropertyFileIncluded", "Part::PropertyTopoShapeList",
                    "Part::PropertyGeometryList", "Sketcher::PropertyConstraintList", "App::PropertyMaterialList",
                    "App::PropertyMaterial")
# edge / face picks (a fillet's edges, a sketch's support face) are renamed by FreeCAD's topological naming when an
# earlier feature changes ("Edge3" -> "?Edge3"): only the linked objects are compared, a new pick changes the solid
PROPS_LINKSUB = ("App::PropertyLinkSub", "App::PropertyLinkSubList", "App::PropertyLinkSubGlobal",
                 "App::PropertyLinkSubListGlobal", "App::PropertyLinkSubHidden", "App::PropertyLinkSubListHidden",
                 "App::PropertyLinkSubChild", "App::PropertyLinkSubListChild")
_MAIN = ("Type", "Length", "Length2", "Angle", "Angle2", "Reversed", "Midplane", "Offset", "Radius", "Size")


def _prop_value(v):
    v = getattr(v, "Value", v) if not isinstance(v, (int, float, str, bool)) else v
    if v is None or isinstance(v, (bool, int, str)):
        return str(v)
    if isinstance(v, float):
        return _number(v)
    if hasattr(v, "Base") and hasattr(v, "Rotation"):
        return "%s%s" % (_point(v.Base), ",".join(_number(q) for q in v.Rotation.Q))
    if all(hasattr(v, a) for a in ("x", "y", "z")):
        return _point(v)
    if hasattr(v, "Name") and hasattr(v, "TypeId"):
        return v.Name
    if isinstance(v, (list, tuple)):
        return "[%s]" % ",".join(_prop_value(x) for x in v)
    return str(v)


def _linked_names(value):
    """The object names of a link-with-sub-elements value, without the sub-element names."""
    if value is None:
        return []
    if isinstance(value, tuple) and value and hasattr(value[0], "Name"):
        return [value[0].Name]
    out = []
    for item in value if isinstance(value, (list, tuple)) else [value]:
        obj = item[0] if isinstance(item, tuple) and item else item
        out.append(getattr(obj, "Name", str(obj)))
    return out


def _translate_surface(obj):
    """Translate surface of an Offset From Surface end: on a face square to the extrusion it changes no shape."""
    out = []
    for side in ("", "2"):
        name = "SWTranslateSurface" + side
        if (name in getattr(obj, "PropertiesList", ()) and getattr(obj, "Type" + side, "") == "UpToFace"
                and abs(getattr(getattr(obj, "Offset" + side, 0), "Value", 0)) > 1e-12):
            out.append("%s=%s" % (name, bool(getattr(obj, name))))
    return out


def props_fingerprint(body):
    """Every user-settable data property of the body's features, sketches and datums that fingerprint() leaves out."""
    group = list(getattr(body, "Group", []) or [])
    document = getattr(body, "Document", None)
    loose = [obj for obj in (getattr(document, "Objects", None) or [])
             if getattr(obj, "TypeId", "") == "Sketcher::SketchObject" and obj not in group]
    rows = []
    for obj in group + loose:
        values = []
        attached = str(getattr(obj, "MapMode", "Deactivated")) != "Deactivated"
        values += _translate_surface(obj)
        for prop in getattr(obj, "PropertiesList", ()):
            if prop in PROPS_SKIP or prop in _MAIN or prop.startswith(("Fw", "Sw", "SW", "_")):
                continue
            if prop == "Placement" and (attached or getattr(obj, "TypeId", "").startswith("PartDesign::") and
                                        getattr(obj, "TypeId", "") not in DATUMS):
                continue       # follows its attachment / its feature: not set by hand
            try:
                if obj.getTypeIdOfProperty(prop) in PROPS_TYPES_SKIP:
                    continue
                mode = obj.getEditorMode(prop) or []
                status = obj.getPropertyStatus(prop) if hasattr(obj, "getPropertyStatus") else []
                if "ReadOnly" in mode or "Hidden" in mode or any(s in status for s in ("ReadOnly", "Output", "Hidden",
                                                                                       "Transient")):
                    continue
                value = getattr(obj, prop)
                if obj.getTypeIdOfProperty(prop) in PROPS_LINKSUB:
                    value = _linked_names(value)
                values.append("%s=%s" % (prop, _prop_value(value)))
            except Exception:
                continue
        rows.append("%s[%s]" % (obj.Name, ";".join(values)))
    return "|".join(rows)


def props_changed(body):
    """Names of the features / sketches / datums whose other properties changed since the part was opened
    (empty when nothing changed, or the part was opened before FwSourceProps existed)."""
    stored = getattr(body, "FwSourceProps", "")
    if not stored:
        return []
    try:
        now = props_fingerprint(body)
    except Exception:
        return ["?"]
    if now == stored:
        return []
    before = dict(r.split("[", 1) for r in stored.split("|") if "[" in r)
    after = dict(r.split("[", 1) for r in now.split("|") if "[" in r)
    names = [n for n in after if before.get(n) != after[n]] + [n for n in before if n not in after]
    if not names:
        return ["?"]
    labels = []
    for n in names:
        obj = body.Document.getObject(n) if getattr(body, "Document", None) is not None else None
        if n in before and n in after and driven_only(obj, before[n], after[n]):
            continue    # sldprtpropsilent050-r7: values an expression sets follow the edit (a sketch on a pad's cap)
        labels.append(getattr(obj, "Label", n) if obj is not None else n)
    return labels


def _expression_paths(obj):
    """Property paths an expression drives on obj, without the leading dot ("AttachmentOffset.Base.z")."""
    try:
        return [str(path).lstrip(".") for path, _ in getattr(obj, "ExpressionEngine", None) or ()]
    except Exception:
        return []


_PLACEMENT_VALUE = re.compile(r"^\(([^,()]*),([^,()]*),([^,()]*)\)(.*)$")


def _masked(value, driven, base):
    """value (a _prop_value text: placement "(x,y,z)q" or vector "(x,y,z)") with the components an expression
    drives replaced by "*"; None when a driven path is not one of those components."""
    m = _PLACEMENT_VALUE.match(value)
    if m is None:
        return None
    parts = list(m.groups())
    for sub in driven:
        axis = sub[len(base):] if base and sub.startswith(base) else (None if base else sub)
        if axis not in ("x", "y", "z"):
            return None
        parts["xyz".index(axis)] = "*"
    return "(%s,%s,%s)%s" % tuple(parts)


def driven_only(obj, before, after):
    """True when every setting that differs between a stored props_fingerprint row and now is set by an expression
    of obj (sldprtpropsilent050-r6/r7: rebuild_api attaches a sketch drawn on a pad's end face with
    AttachmentOffset.Base.z = Pad.Length, so stretching the pad moves the sketch; that is the edit itself, not a
    hand-changed setting). A placement or vector property counts only when the components that differ are the
    driven ones; anything else set by hand still counts as changed. Same rule as save._driven_only (r6)."""
    if obj is None:
        return False
    paths = _expression_paths(obj)
    if not paths:
        return False
    old, new = before.rstrip("]").split(";"), after.rstrip("]").split(";")
    if len(old) != len(new):
        return False
    for a, b in zip(old, new):
        if a == b:
            continue
        name, _, va = a.partition("=")
        name_b, _, vb = b.partition("=")
        if name != name_b or not name:
            return False
        if name in paths:
            continue            # the whole property is an expression
        driven = [p[len(name) + 1:] for p in paths if p.startswith(name + ".")]
        if not driven:
            return False
        base = "Base." if not va.endswith(")") else ""     # a placement has its rotation after the point
        ma, mb = _masked(va, driven, base), _masked(vb, driven, base)
        if ma is None or ma != mb:
            return False
    return True


def datums_moved(body):
    """True when the switch is on and a datum of the body is not where it was when the part was opened. A body
    opened while the switch was off has no stored datums: nothing can be told, and the old check stands."""
    if not datum_check_enabled():
        return False
    stored = getattr(body, "FwSourceDatums", None)
    if not stored:
        return False
    try:
        return stored != (datum_fingerprint(body) or "-")
    except Exception:
        return True


def remember(body):
    """Store the fingerprint of a body as opened (part.mark_source_body calls this), and with the datum switch on
    (SaveNoticesDatumMoves) where its datums were."""
    if not hasattr(body, "FwSourceTree"):
        body.addProperty("App::PropertyString", "FwSourceTree", "Source file",
                         "Fingerprint of the feature tree as opened")
    body.FwSourceTree = fingerprint(body)
    body.setEditorMode("FwSourceTree", 2)
    try:
        if not hasattr(body, "FwSourceProps"):
            body.addProperty("App::PropertyString", "FwSourceProps", "Source file",
                             "The other properties of the features, sketches and datums as opened")
        body.FwSourceProps = props_fingerprint(body)
        body.setEditorMode("FwSourceProps", 2)
    except Exception:
        pass
    if datum_check_enabled():
        if not hasattr(body, "FwSourceDatums"):
            body.addProperty("App::PropertyString", "FwSourceDatums", "Source file",
                             "Datum planes, axes and points as opened")
        body.FwSourceDatums = datum_fingerprint(body) or "-"
        body.setEditorMode("FwSourceDatums", 2)


def _year_matches(source, part_year):
    if part_year in (None, "", "source"):
        return True
    try:
        from . import part_save_version
        return str(part_save_version._RELEASE_YEAR.get(part_save_version.read_format(source))) == str(part_year)
    except Exception:
        return False


def checked_part(source, expected, *, capture=False):
    """Only dispatch bytes matching the import. A refusal must not fall through to a writer."""
    from hashlib import sha256
    if not isinstance(expected, str) or len(expected) != 64:
        raise _save().SaveError("Original part fingerprint missing. Reopen the part or save as FCStd.")
    try:
        with open(source, "rb") as stream:
            data = stream.read()
    except OSError as exc:
        raise _save().SaveError("Cannot read the original part. Save as FCStd.") from exc
    if sha256(data).hexdigest() != expected:
        raise _save().SaveError("The original part changed on disk. Reopen it or save as FCStd.")
    return (source, data) if capture else source


def unchanged_source(objs, part_year=None, *, capture=False):
    """The .SLDPRT to copy as is: one imported body, nothing changed since it was opened, same file year.

    Works for every feature layout and needs no SOLIDWORKS: the person's file comes back exactly."""
    save = _save()
    bodies = [o for o in save._solid_objects(list(objs)) if getattr(o, "TypeId", "") == "PartDesign::Body"]
    if len(bodies) != 1 or len(save._solid_objects(list(objs))) != 1:
        return None
    body, = bodies
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        return None
    stored = getattr(body, "FwSourceTree", "")
    try:
        if stored:
            same = stored == fingerprint(body)
        else:           # opened before FwSourceTree existed: the old shape-only check
            same = save._unchanged_source(body) == source and bool(getattr(body, "FwSourceShape", ""))
    except Exception:
        same = False
    if not same or datums_moved(body) or props_changed(body) or not _year_matches(source, part_year):
        return None
    return checked_part(source, getattr(body, "FwSourceSha", ""), capture=capture)


DOCUMENT_TREE = "FreeWorksSourceDocumentTree"


def document_fingerprint(doc):
    """Every object of a part with no solid (planes, axes, sketches): names, types, labels, placements, sketches."""
    rows = []
    for obj in getattr(doc, "Objects", None) or []:
        values = []
        placement = getattr(obj, "Placement", None)
        if placement is not None:
            values.append("P%s%s" % (_point(getattr(placement, "Base", None)),
                                     ",".join(_number(v) for v in getattr(getattr(placement, "Rotation", None), "Q", ()))))
        for prop in ("MapMode", "AttachmentOffset", "Suppressed", "Visibility"):
            if prop in getattr(obj, "PropertiesList", ()):
                values.append("%s=%s" % (prop, getattr(obj, prop, None)))
        if getattr(obj, "TypeId", "") == "Sketcher::SketchObject":
            values.extend(_sketch_rows(obj))
        rows.append("%s/%s/%s[%s]" % (obj.Name, obj.TypeId, obj.Label, ";".join(values)))
    return "|".join(rows)


def remember_document(doc):
    """Store the fingerprint of a part opened without any solid (part.open_part calls this)."""
    from hashlib import sha256
    meta = dict(doc.Meta)
    with open(meta["FreeWorksSource"], "rb") as stream:
        meta["FwDocumentSourceSha"] = sha256(stream.read()).hexdigest()
    doc.Meta = {**meta, DOCUMENT_TREE: document_fingerprint(doc)}


def unchanged_document(doc, part_year=None, *, capture=False):
    """The .SLDPRT to copy as is for a part with no solid (only planes, axes or sketches) that was not changed.

    native_loose_sketch_save needs a sketch to write; a part of planes only has none, and copying the person's
    file is exact anyway."""
    meta = dict(getattr(doc, "Meta", {}) or {})
    stored = meta.get(DOCUMENT_TREE)
    source = meta.get("FreeWorksSource", "")
    if (not stored or meta.get("FreeWorksSourceKind") != "sldprt" or not source.lower().endswith(".sldprt")
            or not os.path.isfile(source)):
        return None
    if any(_has_solid(obj) for obj in doc.Objects):
        return None
    try:
        same = stored == document_fingerprint(doc)
    except Exception:
        same = False
    if not same or not _year_matches(source, part_year):
        return None
    return checked_part(source, meta.get("FwDocumentSourceSha"), capture=capture)


def _bodies(objs):
    return [o for o in objs if getattr(o, "TypeId", "") == "PartDesign::Body"]


def _name(obj):
    return getattr(obj, "Label", None) or getattr(obj, "Name", "?")


def _has_solid(obj):
    try:
        shape = obj.Shape
        return not shape.isNull() and bool(shape.Solids)
    except Exception:
        return False


def _active_body(bodies):
    try:
        import FreeCAD as App
        if not App.GuiUp:
            return None
        import FreeCADGui as Gui
        active = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
    except Exception:
        return None
    return active if active in bodies else None


def body_refusal(objs, selected, *, active=None):
    """The 'needs one PartDesign body' case, said so the person knows what to do."""
    save = _save()
    objs, selected = list(objs), list(selected)
    bodies = _bodies(selected)
    others = [o for o in selected if getattr(o, "TypeId", "") in ("App::Part", "App::Link")]
    loose = [o for o in selected if o not in bodies and o not in others and _has_solid(o)]
    if not bodies and not loose and not others:
        return save.NotWritable("There is no solid body to save yet. Make a feature first (for example an "
                                "Extruded Boss/Base), then save again.", actions=(CANCEL,))
    if not bodies and loose and not others:
        names = ", ".join(_name(o) for o in loose[:4])
        return save.NotWritable(
            "SOLIDWORKS parts are saved from a FreeCAD Body, and %s %s not in one. FreeCAD can put %s into a new "
            "Body (as its base feature) and save that, or you can save it as STEP." % (
                names, "is" if len(loose) == 1 else "are", "it" if len(loose) == 1 else "them"),
            actions=(MAKE_BODY, STEP, CANCEL) if len(loose) == 1 else (STEP, CANCEL), bodies=loose)
    if len(bodies) > 1 or loose or others:
        loose = loose + others
        listed = ", ".join(_name(o) for o in (bodies + loose)[:5])
        active = active if active is not None else _active_body(bodies)
        text = ("This part has %d bodies or parts (%s). FreeCAD saves one Body per SOLIDWORKS part. Select the Body to "
                "save, or save all of them together as STEP." % (len(bodies) + len(loose), listed))
        actions = ((ONE_BODY,) if active is not None else ()) + (STEP, CANCEL)
        return save.NotWritable(text, actions=actions, bodies=[active] if active is not None else bodies)
    return save.NotWritable("FreeCAD could not tell which Body to save. Select one Body and save again.",
                            actions=(STEP, CANCEL), bodies=bodies)


def _solidworks_hint():
    from . import params, swapp
    try:
        installed = swapp.solidworks_installed()
    except Exception:
        installed = False
    if installed and not params().GetBool("UseSolidWorks", True):
        return ("The other CAD program is installed on this PC, but saving through it is switched off (UseSolidWorks "
                "under Tools > Edit parameters > Preferences > Mod > FreeWorks > SolidWorksFiles). Switch it on and "
                "save again, and the other CAD program will write this part.")
    if installed:
        return ("The other CAD program on this PC can write it, but only in its own file version: in Save As choose "
                "'Keep source version' and save again.")
    return "On a PC with the other CAD program installed, FreeCAD saves any part through it."


def plain_reason(exc):
    """The person-facing reason a native sketch writer gave (an exception marked plain_words), else None."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if getattr(exc, "plain_words", False):
            return str(exc)
        exc = exc.__cause__ or exc.__context__
    return None


def sketch_refusal(plain, exc):
    """A sketch edit FreeCAD can't write into the SOLIDWORKS file yet: say exactly which, and keep the edits."""
    text = "%s\n\nYour edits are still open: save them as a FreeCAD file so nothing is lost." % plain
    return _save().NotWritable(text, details=technical(exc), actions=(FCSTD, CANCEL))


def layout_refusal(objs, exc, *, hint=None):
    """No measured layout, and SOLIDWORKS can't help here: plain words, then the details."""
    save = _save()
    selected = save._solid_objects(list(objs))
    bodies = _bodies(selected)
    doc = getattr(selected[0], "Document", None) if selected else None
    meta = getattr(doc, "Meta", {}) or {}
    imported = meta.get("FreeWorksSourceKind") == "sldprt"
    what = "this part"
    if len(bodies) == 1:
        features = feature_labels(bodies[0])
        what = "%s (%s)" % (_name(bodies[0]), features) if features else _name(bodies[0])
    generic = ("FreeCAD can't save %s as a SOLIDWORKS part yet. FreeCAD writes SOLIDWORKS parts itself only for "
               "the feature layouts it has been tested on, and this one isn't one of them yet." % what)
    unchanged = " The file you opened is unchanged on disk." if imported else ""
    settings = props_changed(bodies[0]) if len(bodies) == 1 else []
    if settings and settings != ["?"]:     # 0.5.0 RC1: say which settings, instead of copying the original over them
        generic = ("FreeCAD can't save the changed settings of %s (for example a taper, a direction, an attachment or "
                   "a plane's position) to a SOLIDWORKS part yet." % ", ".join(settings[:6]))
    plain = plain_reason(exc)
    if plain is not None:   # a writer said what is wrong in words for the person: that is the message
        text = "%s%s\n\nYour edits are still open: save them as a FreeCAD file or as STEP so nothing is lost." % (
            plain, unchanged)
        return save.NotWritable(text, details="%s\n\n%s" % (generic, technical(exc)),
                                actions=(STEP, FCSTD, CANCEL), bodies=bodies)
    text = "%s%s\n\n%s\n\nYour edits are still open: save them as a FreeCAD file or as STEP so nothing is lost." % (
        generic, unchanged, hint if hint is not None else _solidworks_hint())
    return save.NotWritable(text, details=technical(exc), actions=(STEP, FCSTD, CANCEL), bodies=bodies)


# ---------------------------------------------------------------- GUI
def _ask_path(title, suggested, pattern):
    from PySide import QtGui
    import FreeCADGui as Gui
    path, _ = QtGui.QFileDialog.getSaveFileName(Gui.getMainWindow(), title, suggested, pattern)
    return path


def _sibling(path, ext):
    return os.path.splitext(path)[0] + ext


def run_action(action, doc, path, error, *, ask_path=None):
    """Do what a button of the box says. Returns the file written, or None."""
    import FreeCAD as App
    save = _save()
    ask_path = ask_path or _ask_path
    if action == STEP:
        objs = save._solid_objects(list(doc.Objects))
        save._require_rebuilt(objs)
        target = ask_path("Save as STEP", _sibling(path, ".step"), "STEP (*.step *.stp)")
        if not target:
            return None
        from swstyle import saveas
        saveas.write_one(doc, target)
        return target
    if action == FCSTD:
        target = ask_path("Save as FreeCAD file", _sibling(path, ".FCStd"), "FreeCAD (*.FCStd)")
        if not target:
            return None
        from swstyle import saveas
        saveas._save_model_as(doc, target)
        return target
    if action == MAKE_BODY:
        solid, = error.bodies
        doc.openTransaction("Put in a Body")
        try:
            body = doc.addObject("PartDesign::Body", "Body")
            body.BaseFeature = solid
            doc.recompute()
        finally:
            doc.commitTransaction()
        save.export_part([body], path)
        return path
    if action == ONE_BODY:
        body, = error.bodies
        save.export_part([body], path)
        return path
    return None


def show_choices(doc, path, error):
    """The box: plain words, a button per thing that works here, the technical reason under Show Details."""
    from PySide import QtGui
    import FreeCADGui as Gui
    box = QtGui.QMessageBox(Gui.getMainWindow())
    box.setObjectName("FW_SldprtNotWritable")
    box.setIcon(QtGui.QMessageBox.Warning)
    box.setWindowTitle("Save As")
    box.setText("%s was not saved." % os.path.basename(path))
    box.setInformativeText(error.text)
    if error.details:
        box.setDetailedText(error.details)
    buttons = {}
    for action in error.actions:
        label = LABELS.get(action)
        if action == ONE_BODY:
            label = "Save %s only" % _name(error.bodies[0])
        role = QtGui.QMessageBox.RejectRole if action == CANCEL else QtGui.QMessageBox.AcceptRole
        buttons[box.addButton(label, role)] = action
    box.exec_()
    action = buttons.get(box.clickedButton(), CANCEL)
    try:
        return run_action(action, doc, path, error)
    except Exception as exc:        # a second refusal (e.g. the new Body still can't be written): say it once
        again = exc if isinstance(exc, _save().NotWritable) else None
        QtGui.QMessageBox.warning(Gui.getMainWindow(), "Save As", "%s was not saved.\n\n%s" % (
            os.path.basename(path), again.text if again is not None else exc))
        return None

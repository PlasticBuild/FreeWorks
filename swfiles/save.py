# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As SolidWorks part (.sldprt) and assembly (.sldasm).

The isolated native trial handles validated part, assembly and drawing layouts without SOLIDWORKS.
The ordinary export path uses the installed SOLIDWORKS API (swhelper.py, outside FreeCAD):

- part with one body: SolidWorks rebuilds the body's features as its own (sketches with their
  relations, extrudes, cuts, revolves, fillets, chamfers; swhelper.TreeBuilder) and checks the
  volume; when a feature has no counterpart yet, or the shape differs, it falls back to:
- part as shape: FreeWorks writes the shape as STEP; SolidWorks imports it as a new part
  ("Imported1") in millimetres and saves it.
- assembly: every part a component uses is written as above, next to the assembly; then
  SolidWorks makes a new assembly, adds each component where FreeWorks has it, and saves it.

Files saved with a SolidWorks Student or Education licence carry SolidWorks' educational
watermark. An existing file is kept as NAME.SLDPRT.bak before the first save over it replaces it.
"""
import os
import re
import shutil
import tempfile

import FreeCAD as App

from . import msg, params, swapp, tell


class SaveError(RuntimeError):
    pass


class NativeRefusal(SaveError):
    """The standalone writer has no measured layout for this document (save_guard explains it)."""


class NotWritable(SaveError):
    """A part that can't be written here, in plain words, with what can be done instead.

    text: for the person; details: the writer's technical reason; actions: save_guard action keys;
    bodies: the objects an action works on. str() keeps both, for the console and older message boxes."""

    def __init__(self, text, *, details="", actions=(), bodies=()):
        super().__init__(text + ("\n\nDetails: %s" % details if details else ""))
        self.text, self.details, self.actions, self.bodies = text, details, tuple(actions), list(bodies)


def _need_solidworks():
    if not swapp.solidworks_installed():
        raise SaveError("This SOLIDWORKS file can only be saved with the other CAD program installed on this "
                        "PC. Save as STEP or Parasolid instead to use it elsewhere.")


def _backup(path):
    """Copy path to path.bak before it is replaced. An existing .bak is kept: it holds the file as it was before the
    first save over it, which a second save must not drop."""
    if os.path.exists(path):
        if not os.path.exists(path + ".bak"):
            shutil.copy2(path, path + ".bak")
        return path + ".bak"
    return None


def _solid_objects(objs):
    """The objects whose shapes make the part: bodies and loose solids, not their insides."""
    keep = []
    for o in objs:
        if o.TypeId == "PartDesign::Body" or (o.isDerivedFrom("Part::Feature") and not o.InList):
            if hasattr(o, "Shape") and not o.Shape.isNull() and o.Shape.Solids:
                keep.append(o)
        elif o.TypeId in ("App::Part", "App::Link"):
            keep.append(o)
    return keep or [o for o in objs if hasattr(o, "Shape") and not o.Shape.isNull()]


def solidworks_allowed():
    """False when FW_SAVE_NO_SOLIDWORKS=1: Save As never hands a part to SOLIDWORKS and refuses instead (headless gates,
    sldprtpropsilent050-r2: a gate on a PC with SOLIDWORKS started SLDWORKS)."""
    return os.environ.get("FW_SAVE_NO_SOLIDWORKS", "") not in ("1", "true", "yes")


def _settings_changed(doc):
    """Labels of the feature / sketch / datum settings changed since a body of doc was opened from a .SLDPRT.
    Only items the part was opened with count (sldprtpropsilent050-r3): a feature added or deleted after the
    reopen is a tree change the authoring writers handle (or refuse) themselves, not a changed setting."""
    from . import save_guard
    out = []
    for body in [o for o in getattr(doc, "Objects", []) if getattr(o, "TypeId", "") == "PartDesign::Body"]:
        stored = getattr(body, "FwSourceProps", "")
        if not stored:
            continue
        try:
            now = save_guard.props_fingerprint(body)
        except Exception:
            out.append("?")
            continue
        if now == stored:
            continue
        before = dict(r.split("[", 1) for r in stored.split("|") if "[" in r)
        after = dict(r.split("[", 1) for r in now.split("|") if "[" in r)
        for n in [n for n in after if n in before and before[n] != after[n]]:
            obj = doc.getObject(n) if hasattr(doc, "getObject") else None
            if _series_feature(obj):
                continue    # r4/r5: patterns and mirrors are written from their FreeCAD values by the series writers
            if _driven_only(obj, before[n], after[n]):
                continue    # r6: values an expression sets (a sketch on a pad's end face follows the pad's Length)
            out.append(getattr(obj, "Label", n) if obj is not None else n)
    return out


def _expression_paths(obj):
    """Property paths an expression drives on obj, without the leading dot ("AttachmentOffset.Base.z")."""
    try:
        return [str(path).lstrip(".") for path, _ in getattr(obj, "ExpressionEngine", None) or ()]
    except Exception:
        return []


_PLACEMENT_VALUE = re.compile(r"^\(([^,()]*),([^,()]*),([^,()]*)\)(.*)$")


def _masked(value, driven, base):
    """value (save_guard._prop_value text of a placement "(x,y,z)q" or a vector "(x,y,z)") with the components an
    expression drives replaced by "*"; None when a driven path is not one of those components."""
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


def _driven_only(obj, before, after):
    """True when every setting that differs between the stored row and now is set by an expression of obj (r6,
    sldprtpropsilent050: rebuild_api attaches a sketch drawn on a pad's end face with AttachmentOffset.Base.z =
    Pad.Length, so stretching the pad moves the sketch; that is the edit itself, not a hand-changed setting). A
    placement or vector property counts only when the components that differ are the driven ones; anything else
    the user set by hand is still refused."""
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


# Pattern and mirror features: the standalone series writers (native_export._author_series and the pattern writers)
# write them from the FreeCAD feature and check the solid, so a changed setting there is not dropped
# (test_fresh_corner_author: a mirror saved once, reopened and edited again).
SERIES_TYPES = ("PartDesign::Mirrored", "PartDesign::LinearPattern", "PartDesign::PolarPattern",
                "PartDesign::MultiTransform", "PartDesign::Scaled")


def _series_feature(obj):
    """A pattern or mirror, however it was made (r5: a part reopened through the native-tree fallback can carry
    them as other types; anything transformed has an Originals list)."""
    if obj is None:
        return False
    if getattr(obj, "TypeId", "") in SERIES_TYPES:
        return True
    try:
        if obj.isDerivedFrom("PartDesign::Transformed"):
            return True
    except Exception:
        pass
    return "Originals" in (getattr(obj, "PropertiesList", None) or ())


# Standalone layouts that write a multi-configuration part the SOLIDWORKS way (the active configuration only; the
# others kept): their doc.Meta marker lets such a part through the configuration check below.
CONFIGURATION_AWARE = ("native_tube_save", "native_configured_cut", "native_selected_configuration",
                       "native_tall_depth")


def _configuration_aware(doc):
    from importlib import import_module
    meta = getattr(doc, "Meta", None) or {}
    for name in CONFIGURATION_AWARE:
        try:
            marker = import_module("." + name, __package__).MARKER
        except Exception:
            continue
        if meta.get(marker):
            return True
    return False


def _multi_configuration(doc):
    """The largest configuration count of the .SLDPRT files the document's Bodies were opened from, and of the
    document's own source part (1: none). multiconfigguard050-r3: a part opened with no Body holding the source (a
    sketch-only part, surfaces, a static configuration view, several bodies) is counted by the document's source."""
    import types
    bodies = [o for o in getattr(doc, "Objects", []) if getattr(o, "TypeId", "") == "PartDesign::Body"]
    counts = [source_configurations(b) for b in bodies]
    meta = getattr(doc, "Meta", None) or {}
    if meta.get("FreeWorksSourceKind") == "sldprt" and meta.get("FreeWorksSource"):
        counts.append(source_configurations(types.SimpleNamespace(FwSourceFile=meta["FreeWorksSource"])))
    if 0 in counts:
        return 0        # multiconfigguard050-r4: a source whose count can't be read refuses (fail closed)
    return max(counts or [1])


def _own_write(fn):
    """review053 assemblies (A1): a SOLIDWORKS file this save writes stays the accepted reference of the open
    assemblies that use it (sldasm/fcbridge.own_write; nothing happens with the setting off)."""
    import functools

    @functools.wraps(fn)
    def run(first, path, *args, **kwargs):
        from .sldasm import fcbridge
        with fcbridge.own_write(path):
            return fn(first, path, *args, **kwargs)
    return run


def _check_sketch_ownership(doc):
    if doc is not None and doc.Meta.get("FreeWorksMixedSurfaces"):
        raise SaveError("Native export could omit open surfaces. Save a FreeCAD document instead.")
    if doc is not None and doc.Meta.get("FreeWorksAmbiguousSketch"):
        raise SaveError("Uncertain sketch ownership. Save a FreeCAD document instead.")


@_own_write
def export_native_trial(doc, path, *, part_year=None):
    _check_sketch_ownership(doc)
    from . import native_export
    if os.path.splitext(str(path))[1].lower() == ".sldprt":
        settings = _settings_changed(doc)
        if settings:    # 0.5.0 RC1 r2: on 26.3 the standalone writers took such parts and dropped the setting
            raise NativeRefusal("The changed settings of %s are not written by the standalone writer."
                                % ", ".join(settings[:6]))
        # 0.5.0 RC1 (multiconfigguard050-r2): a part with several configurations is written only by a layout that
        # keeps the other configurations (configured tube, configured cut, selected configuration, tall depth)
        configurations = _multi_configuration(doc)
        if configurations == 0 and not _configuration_aware(doc):
            raise NativeRefusal("The configurations of the part's SOLIDWORKS file could not be read; the standalone "
                                "writer would risk changing all of them.")
        if configurations > 1 and not _configuration_aware(doc):
            raise NativeRefusal("The part has %d configurations; the standalone writer would change all of them."
                                % configurations)
    try:
        native_export.export_document(doc, path, part_year=part_year)
    except (AssertionError, AttributeError, KeyError, TypeError, ValueError) as exc:
        detail = str(exc)
        if not detail or "unpack" in detail or type(exc) is not ValueError:
            # a Python error from a writer that met a document it does not know (POSTCUT r1: UJoint opened
            # without its part files went to the two-part writer): say so instead of showing the error
            detail = "None of the layouts it knows matches this document (%s)." % (detail or type(exc).__name__)
        raise NativeRefusal(f"The document is outside the supported standalone layout. {detail}") from exc
    msg("Saved %s with the standalone trial writer." % path)


def _copy_unchanged(snapshot, path):
    source, data = snapshot
    if os.path.normcase(os.path.abspath(source)) != os.path.normcase(os.path.abspath(path)):
        from .native_pad_stretch_save import publish
        publish(data, path)
    msg("Saved %s: the part was not changed, so its original SOLIDWORKS file was kept as is." % path)


def _rebuild_changes(objs):
    """A changed part that waits for a rebuild still has its old shape: it would pass for the unchanged original."""
    from swstyle import exportguard
    exportguard.fresh(objs)


def _require_rebuilt(objs):
    """A failed feature keeps an earlier shape: the file would silently lack it (an unchanged original is copied first)."""
    from swstyle import exportguard
    exportguard.require(objs)


@_own_write
def save_part_document(doc, path, *, part_year=None):
    """Save As .SLDPRT of a whole document (the Save As dialog): see save_guard for the order tried."""
    from . import save_guard
    _check_sketch_ownership(doc)
    objs = _solid_objects(list(doc.Objects))
    _rebuild_changes(objs)
    source = save_guard.unchanged_source(objs, part_year, capture=True) or save_guard.unchanged_document(doc, part_year, capture=True)
    if source:
        return _copy_unchanged(source, path)
    _require_rebuilt(objs)
    try:
        return export_native_trial(doc, path, part_year=part_year)
    except NativeRefusal as exc:
        return _after_refusal(objs, path, part_year, exc)


def source_configurations(body):
    """How many configurations the .SLDPRT a Body was opened from holds: 1 when it has no source file, 0 (unknown)
    when the file is there but can't be read or parsed (multiconfigguard050-r4: the value writers read it on their own
    terms, e.g. past the reader's size limit, so an unknown count refuses them). Counts docProps/Config-N-Properties.xml
    and *-ResolvedFeatures streams."""
    import re
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source):
        return 1
    try:
        from .native_body_position import codecs, read_source
        streams = codecs()[0]["parse_archive"](read_source(source)).streams
    except Exception:
        return 0
    props = {name for name in streams if re.match(r"docProps/Config-\d+-Properties\.xml$", name)}
    resolved = [name for name in streams if name.endswith("-ResolvedFeatures")]
    return max(len(props), len(resolved), 1)


class MultiConfiguration(SaveError):
    """The part has more than one configuration: a value edit there is SOLIDWORKS's "this configuration" change,
    which the standalone value writers do not write (they would change every configuration, or be undone by the
    configuration's own value on the next rebuild)."""


def _after_refusal(objs, path, part_year, exc):
    """The standalone writer has no layout for this part: SOLIDWORKS writes it where it can, else plain words."""
    from . import save_guard
    selected = _solid_objects(list(objs))
    one_body = len(selected) == 1 and selected[0].TypeId == "PartDesign::Body"
    stretch, writer = None, "The first Pad depth writer"
    # 0.5.0 RC1: a depth / angle / sketch writer stores only its own value; with another setting changed too (a taper,
    # a direction, an attachment...) it would drop that one without a word, so none of them runs
    settings = save_guard.props_changed(selected[0]) if one_body else []
    # 0.5.0 RC1: in a part with several configurations SOLIDWORKS changes a value in the active one only (featcap47:
    # the value goes into each configuration's parameter list); the writers can't, so none of them runs
    configurations = source_configurations(selected[0]) if one_body else 1
    if configurations != 1 and part_year in (None, "", "source"):
        stretch, writer = MultiConfiguration(
            "the part has %d configurations; a value changed in one of them is not written" % configurations
            if configurations else "the configurations of the part's SOLIDWORKS file could not be read; a value "
            "change is not written"), "The standalone value writers"
    if part_year in (None, "", "source") and one_body and not settings and configurations == 1:
        from . import native_pad_stretch_save
        try:            # only the first Pad's depth changed: stretch the saved solid, checked against FreeCAD's
            details = native_pad_stretch_save.save(selected[0].Document, selected[0], path)
            msg("Saved %s: %s depth %.4g -> %.4g mm." % (
                path, details["feature"], details["old"] * 1000., details["new"] * 1000.))
            return None
        except native_pad_stretch_save.NotThisEdit:
            stretch = None
        except Exception as reason:     # never in the way of SOLIDWORKS or the plain-words refusal
            stretch = reason
        if stretch is None:
            from . import native_revolve_sector_save
            try:        # only a full-turn Revolve's angle changed: trim the saved solid, checked against FreeCAD's
                details = native_revolve_sector_save.save(selected[0].Document, selected[0], path)
                msg("Saved %s: %s angle %.6g -> %.6g degrees." % (
                    path, details["feature"], details["old"], details["new"]))
                return None
            except native_revolve_sector_save.NotThisEdit:
                pass
            except Exception as reason:
                stretch, writer = reason, "The Revolve angle writer"
        if stretch is None or writer == "The first Pad depth writer":
            from . import native_extrude_depth_save
            try:        # one blind Pad's or Pocket's depth changed: move its end face, checked against FreeCAD's
                details = native_extrude_depth_save.save(selected[0].Document, selected[0], path)
                msg("Saved %s: %s depth %.4g -> %.4g mm." % (
                    path, details["feature"], details["old"] * 1000., details["new"] * 1000.))
                return None
            except native_extrude_depth_save.NotThisEdit:
                pass
            except Exception as reason:     # a first-Pad refusal from above stays the one shown
                if stretch is None:
                    stretch, writer = reason, "The Extrude depth writer"
        if stretch is None:
            from . import native_round_edit_save
            try:        # one Fillet's radius or Chamfer's size changed: rescale its faces, checked against FreeCAD's
                details = native_round_edit_save.save(selected[0].Document, selected[0], path)
                msg("Saved %s: %s %s %.4g -> %.4g mm." % (
                    path, details["feature"], "distance" if details["chamfer"] else "radius",
                    details["old"] * 1000., details["new"] * 1000.))
                return None
            except native_round_edit_save.NotThisEdit:
                pass
            except Exception as reason:
                stretch, writer = reason, "The Fillet and Chamfer writer"
        if stretch is None:
            from . import native_shell_edit_save
            try:        # one Shell's thickness changed (off unless NativeShellSave): offset its inner faces
                details = native_shell_edit_save.save(selected[0].Document, selected[0], path)
                msg("Saved %s: %s thickness %.4g -> %.4g mm." % (
                    path, details["feature"], details["old"] * 1000., details["new"] * 1000.))
                return None
            except native_shell_edit_save.NotThisEdit:
                pass
            except Exception as reason:
                stretch, writer = reason, "The Shell thickness writer"
        if stretch is None:
            from . import native_pattern_spacing_save
            try:        # one Linear Pattern's spacing changed (off unless NativePatternSpacingSave): move its instances
                details = native_pattern_spacing_save.save(selected[0].Document, selected[0], path)
                msg("Saved %s: %s spacing %.4g -> %.4g mm." % (
                    path, details["feature"], details["old"] * 1000., details["new"] * 1000.))
                return None
            except native_pattern_spacing_save.NotThisEdit:
                pass
            except Exception as reason:
                stretch, writer = reason, "The Linear Pattern spacing writer"
        if stretch is None:
            from . import native_draft_angle_save
            try:        # one Draft's angle changed (off unless NativeDraftSave): turn its faces about their hinges
                from math import degrees
                details = native_draft_angle_save.save(selected[0].Document, selected[0], path)
                msg("Saved %s: %s angle %.4g -> %.4g deg." % (
                    path, details["feature"], degrees(details["old"]), degrees(details["new"])))
                return None
            except native_draft_angle_save.NotThisEdit:
                pass
            except Exception as reason:
                stretch, writer = reason, "The Draft angle writer"
        if stretch is None:
            from . import native_hole_size_save
            try:        # one Hole Wizard hole's size changed (off unless NativeHoleSave): resize its bore and point
                details = native_hole_size_save.save(selected[0].Document, selected[0], path)
                msg("Saved %s: %s %.4g x %.4g -> %.4g x %.4g mm." % (
                    path, details["feature"], details["old"][0] * 1000., details["old"][1] * 1000.,
                    details["new"][0] * 1000., details["new"][1] * 1000.))
                return None
            except native_hole_size_save.NotThisEdit:
                pass
            except Exception as reason:
                stretch, writer = reason, "The Hole Wizard size writer"
        if stretch is None:
            from . import native_chamfer_angle_save
            try:        # one Chamfer's angle changed (off unless NativeChamferAngleSave): move its far circle
                from math import degrees
                details = native_chamfer_angle_save.save(selected[0].Document, selected[0], path)
                msg("Saved %s: %s angle %.4g -> %.4g deg." % (
                    path, details["feature"], degrees(details["old"]), degrees(details["new"])))
                return None
            except native_chamfer_angle_save.NotThisEdit:
                pass
            except Exception as reason:
                stretch, writer = reason, "The Chamfer angle writer"
        if stretch is None:
            from . import native_pattern_count_save
            try:        # one Linear Pattern's instance count changed (off unless NativePatternCountSave): copy or drop
                details = native_pattern_count_save.save(selected[0].Document, selected[0], path)
                msg("Saved %s: %s instances %d -> %d." % (path, details["feature"], details["old"], details["new"]))
                return None
            except native_pattern_count_save.NotThisEdit:
                pass
            except Exception as reason:
                stretch, writer = reason, "The Linear Pattern count writer"
        if stretch is None:
            from . import native_cpattern_save
            try:        # one Circular Pattern's count or angle changed (off unless NativeCirPatternSave)
                from math import degrees
                details = native_cpattern_save.save(selected[0].Document, selected[0], path)
                msg("Saved %s: %s %d x %.4g deg -> %d x %.4g deg." % (
                    path, details["feature"], details["old"][0], degrees(details["old"][1]),
                    details["new"][0], degrees(details["new"][1])))
                return None
            except native_cpattern_save.NotThisEdit:
                pass
            except Exception as reason:
                stretch, writer = reason, "The Circular Pattern writer"
        if stretch is None:
            from . import native_plane_offset_save
            try:        # one reference plane's offset changed (off unless NativePlaneOffsetSave)
                details = native_plane_offset_save.save(selected[0].Document, selected[0], path)
                msg("Saved %s: %s offset %.6g mm -> %.6g mm." % (
                    path, details["plane"], details["old"] * 1000., details["new"] * 1000.))
                return None
            except native_plane_offset_save.NotThisEdit:
                pass
            except Exception as reason:
                stretch, writer = reason, "The plane offset writer"
        if stretch is None:
            from . import native_sketch_dim_save
            try:        # one linear sketch dimension under a Boss/Cut changed (off unless NativeSketchDimSave)
                details = native_sketch_dim_save.save(selected[0].Document, selected[0], path)
                msg("Saved %s: %s %.6g mm -> %.6g mm." % (
                    path, details["dimension"], details["old"] * 1000., details["new"] * 1000.))
                return None
            except native_sketch_dim_save.NotThisEdit:
                pass
            except Exception as reason:
                stretch, writer = reason, "The sketch dimension writer"
    if part_year in (None, "", "source") and one_body and solidworks_allowed() and swapp.use_solidworks():
        msg("%s: no standalone layout for this part (%s); the other CAD program writes it."
            % (os.path.basename(path), save_guard.technical(exc)))
        return _export_part_solidworks(selected, path)
    plain = save_guard.plain_reason(exc)
    if plain is not None:   # a sketch edit FreeCAD can name exactly (e.g. a dimension kind not supported yet)
        raise save_guard.sketch_refusal(plain, exc) from exc
    if not one_body:
        raise save_guard.body_refusal(objs, selected) from exc
    if stretch is not None:     # the edit was recognised but could not be written: say why
        wrapped = NativeRefusal("%s %s: %s" % (exc, writer, stretch))
        wrapped.__cause__ = stretch     # a writer's plain-words reason stays findable (save_guard.plain_reason)
        exc = wrapped
    raise save_guard.layout_refusal(objs, exc) from exc


def export_supporting(doc, path):
    from . import native_supporting
    try:
        native_supporting.export_document(doc, path)
    except (AttributeError, KeyError, OSError, ValueError) as exc:
        raise SaveError(str(exc)) from exc
    msg("Saved %s with the standalone trial writer." % path)


@_own_write
def export_part(objs, path, *, part_year=None):
    """Save As .SLDPRT / .PRTDOT of the selected objects: see save_guard for the order tried."""
    from . import save_guard
    objs = list(objs)
    if any(getattr(getattr(obj, "Document", None), "Meta", {}).get("FreeWorksMixedSurfaces")
           for obj in objs):
        from . import clean_selection
        if len(objs) == 1 and getattr(objs[0], clean_selection.TOKEN, ""):
            return clean_selection.export_clean(objs, path, part_year)
        raise SaveError("Native export could omit open surfaces. Save a FreeCAD document instead.")
    if any(getattr(getattr(obj, "Document", None), "Meta", {}).get("FreeWorksAmbiguousSketch")
           for obj in objs):
        from . import clean_selection
        return clean_selection.export_clean(objs, path, part_year)
    sldprt = os.path.splitext(path)[1].lower() == ".sldprt"
    _rebuild_changes(objs)
    if sldprt:
        documents = list({id(obj.Document): obj.Document for obj in objs
                          if getattr(obj, "Document", None) is not None}.values())
        source = save_guard.unchanged_source(objs, part_year, capture=True) or (
            save_guard.unchanged_document(documents.pop(), part_year, capture=True) if len(documents) == 1 else None)
        if source:
            return _copy_unchanged(source, path)
    _require_rebuilt(objs)
    try:
        return _export_part(objs, path, part_year=part_year)
    except NativeRefusal as exc:
        if not sldprt:
            raise
        return _after_refusal(objs, path, part_year, exc)


# Part layouts native_export.export_document writes that the list in _export_part did not name: with
# SOLIDWORKS installed these went to SOLIDWORKS instead of the measured standalone writer
_MORE_NATIVE = ("native_side_plane_rect_pad", "native_vertex_pad", "native_corner_pocket", "native_corner_pocket_append",
                "native_corner_pattern_append", "native_corner_mirror", "native_pattern_mirror_save",
                "native_d_profile_save", "native_obround_bore_save", "native_obround_pattern_save",
                "native_obround_pocket_state", "native_through_cut_return", "native_upper_block", "native_scale",
                "native_body_mirror", "native_body_position", "native_composed_body", "native_cylinder_2022",
                "native_cylinder_2023", "native_straight_weldment_save", "native_weldment_frame_save")


def _more_native_markers():
    import importlib
    markers = []
    for name in _MORE_NATIVE:
        try:
            marker = getattr(importlib.import_module("." + name, __package__), "MARKER", None)
        except ImportError:
            continue
        if marker:
            markers.append(marker)
    return tuple(markers)


def _export_part(objs, path, *, part_year=None):
    from . import native_export
    from . import native_body_combine_save, native_body_rotation, native_delete_patch, native_full_revolve, native_partial_revolve
    from . import native_combine_fillet_save
    from . import native_cylinder_2024, native_double_bore
    from . import native_fresh_combine
    from . import native_bore_fillet, native_bore_fillet_author, native_bored_loft, native_bored_loft_author
    from . import native_loft_author, native_loft_save
    from . import native_off_axis_loft, native_planar_split_save, native_shell_save
    from . import native_cylindrical_wrap_save, native_linear_grid_save
    from . import native_forming_recipient_save
    from . import native_bearing_revolve_save, native_groove_sector_save, native_stepped_pad_save, native_tube_save
    from . import native_configured_cut, native_counterbore_diameter, native_countersink, native_selected_configuration, native_tall_depth
    from . import native_patterned_cut_radius, native_ujoint_female_yoke, native_ujoint_shaft, native_ujoint_yoke
    from .native_straight_weldment import MARKER as NATIVE_STRAIGHT_WELDMENT
    from .native_weldment_frame import MARKER as NATIVE_WELDMENT_FRAME
    from .part import ACTIVE_CONFIGURATION, SKETCH_ONLY_SOURCE, SPARE_SKETCH_SOURCE
    objs = list(objs)
    documents = {obj.Document.Name: obj.Document for obj in objs}
    if os.path.splitext(path)[1].lower() == ".sldprt" and len(documents) == 1:
        document, = documents.values()
        from . import native_fresh_sketch_save

        if ((any(document.Meta.get(key) for key in (SKETCH_ONLY_SOURCE, SPARE_SKETCH_SOURCE))
             or native_fresh_sketch_save.sketch_in(document) is not None)
                and all(obj.TypeId in ("PartDesign::Body", "Sketcher::SketchObject") for obj in objs)):
            return export_native_trial(document, path, part_year=part_year)
    selected = _solid_objects(objs)
    if (os.path.splitext(path)[1].lower() == ".sldprt" and selected
            and all(obj.TypeId == "PartDesign::Body" and obj.Document == selected[0].Document for obj in selected)):
        document = selected[0].Document
        candidates = native_fresh_combine.result_bodies(document) + native_fresh_combine.result_bodies(document, fillet=True)
        if any(body in selected for body in candidates):
            return export_native_trial(document, path, part_year=part_year)
    if os.path.splitext(path)[1].lower() == ".sldprt" and len(selected) == 1:
        solid = selected[0]
        marker = {"StructuralMember": NATIVE_STRAIGHT_WELDMENT, "StructuralFrame": NATIVE_WELDMENT_FRAME}.get(solid.Name)
        if marker and solid.Document.Meta.get(marker):
            return export_native_trial(solid.Document, path, part_year=part_year)
    if part_year is not None and os.path.splitext(path)[1].lower() == ".sldprt":
        if len(selected) != 1 or selected[0].TypeId != "PartDesign::Body":
            from . import save_guard
            raise save_guard.body_refusal(objs, selected)
        return export_native_trial(selected[0].Document, path, part_year=part_year)
    if (os.path.splitext(path)[1].lower() == ".sldprt" and
            any(native_forming_recipient_save.remembered(obj.Document) for obj in objs)):
        if len(selected) != 1 or selected[0].TypeId != "PartDesign::Body":
            raise SaveError("The formed-sheet trial needs one unmodified recipient feature tree.")
        return export_native_trial(selected[0].Document, path)
    if (os.path.splitext(path)[1].lower() == ".sldprt" and len(selected) == 1
            and selected[0].TypeId == "PartDesign::Body"):
        document = selected[0].Document
        supported = (native_tube_save.MARKER, native_stepped_pad_save.MARKER, native_bearing_revolve_save.MARKER,
                     native_groove_sector_save.MARKER, native_body_rotation.MARKER,
                     native_full_revolve.MARKER, native_partial_revolve.MARKER,
                     native_tall_depth.MARKER, native_configured_cut.MARKER,
                     native_selected_configuration.MARKER, native_shell_save.MARKER, native_loft_save.MARKER,
                     native_off_axis_loft.MARKER, native_bored_loft.MARKER, native_bore_fillet.MARKER,
                     native_patterned_cut_radius.MARKER,
                     native_ujoint_shaft.MARKER, native_ujoint_yoke.MARKER, native_ujoint_female_yoke.MARKER,
                     native_planar_split_save.MARKER, native_cylindrical_wrap_save.MARKER, native_linear_grid_save.MARKER,
                     native_delete_patch.MARKER, native_body_combine_save.MARKER, native_combine_fillet_save.MARKER,
                     native_cylinder_2024.MARKER, native_double_bore.MARKER) + _more_native_markers()
        from . import native_bearing_author_profile
        if (native_loft_author.candidate(document) or native_bored_loft_author.candidate(document)
                or native_bearing_author_profile.candidate(document)
                or native_bore_fillet_author.fresh_candidate(document)
                or native_bored_loft_author.append_candidate(document)
                or native_counterbore_diameter.remembered(document)
                or native_countersink.remembered(document)
                or any(document.Meta.get(marker) for marker in supported)):
            return export_native_trial(document, path)
    if any(obj.Document.Meta.get(ACTIVE_CONFIGURATION) for obj in selected):
        raise SaveError("Native Part Save As cannot preserve all configurations of this part. Save your edits as FCStd.")
    if os.path.splitext(path)[1].lower() == ".prtdot" or native_export.use_trial("sldprt"):
        if len(selected) != 1 or selected[0].TypeId != "PartDesign::Body":
            from . import save_guard
            raise save_guard.body_refusal(objs, selected)
        return export_native_trial(selected[0].Document, path)
    if not selected:
        from . import save_guard
        raise save_guard.body_refusal(objs, selected)
    if os.path.splitext(path)[1].lower() == ".sldprt" and (not solidworks_allowed() or not swapp.solidworks_installed()):
        from . import save_guard
        raise save_guard.layout_refusal(objs, SaveError("The other CAD program is not installed, and FreeCAD "
                                                        "has no tested layout for this part."))
    return _export_part_solidworks(selected, path)


def _export_part_solidworks(objs, path):
    """SOLIDWORKS writes the part (swhelper): its features rebuilt where it can, else the shape."""
    _need_solidworks()
    if not objs:
        raise SaveError("Nothing with a solid shape to save.")
    tmp = tempfile.mkdtemp(prefix="fw-sw-")
    try:
        import Import
        step = os.path.join(tmp, "part.step")
        Import.export(objs, step)
        bodies = [o for o in objs if o.TypeId == "PartDesign::Body"]
        source = _unchanged_source(bodies[0]) if len(bodies) == 1 and len(objs) == 1 else None
        if source:              # opened from SolidWorks and not changed: its own file, exactly
            from . import save_guard
            snapshot = save_guard.checked_part(source, getattr(bodies[0], "FwSourceSha", ""), capture=True)
            return _copy_unchanged(snapshot, path)
        job, args = "save-part", [step, path]
        if len(bodies) == 1 and len(objs) == 1 and params().GetBool("SaveFeatureTree", True):
            import json
            from . import fctree
            data = fctree.body_data(bodies[0])
            data["volume"] = bodies[0].Shape.Volume
            tree = os.path.join(tmp, "tree.json")
            with open(tree, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            job, args = "save-tree", [tree, step, path]
        _backup(path)
        bak = None          # the file as it is now, to put back if the other program fails (.bak may be older)
        if os.path.exists(path):
            bak = os.path.join(tmp, "previous" + os.path.splitext(path)[1])
            shutil.copy2(path, bak)
        label = "Saving %s..." % os.path.basename(path)
        try:
            try:
                res = swapp.run(job, args, label)
            except swapp.HelperError as exc:
                if job != "save-tree" or str(exc) == "Cancelled.":
                    raise
                # SolidWorks fell over while rebuilding the features: save the shape instead
                res = swapp.run("save-part", [step, path], label)
                res.update(how="solid", tree_not_saved="The other CAD program stopped while rebuilding the features (%s)" % exc)
        except swapp.HelperError as exc:
            if bak:
                shutil.copy2(bak, path)
            raise SaveError(str(exc))
        for note in res.get("notes", []):
            tell(note, icon="warning")
        if res.get("how") == "solid" and res.get("tree_not_saved"):
            msg("%s: saved as an imported body; the feature tree was not carried over (%s)"
                % (os.path.basename(path), res["tree_not_saved"]))
        elif res.get("how") == "tree":
            msg("%s: saved with its feature tree" % os.path.basename(path))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    msg("Saved %s" % path)


def _assembly(objs):
    for o in objs:
        if o.TypeId == "Assembly::AssemblyObject":
            return o
    doc = objs[0].Document if objs else App.ActiveDocument
    for o in doc.RootObjects:
        if o.TypeId == "Assembly::AssemblyObject":
            return o
    return None


def _rows(placement):
    m = placement.toMatrix()
    return [[m.A11, m.A12, m.A13, m.A14], [m.A21, m.A22, m.A23, m.A24],
            [m.A31, m.A32, m.A33, m.A34], [0.0, 0.0, 0.0, 1.0]]


def _safe(name):
    return "".join(ch if ch not in '<>:"/\\|?*' else "_" for ch in name).strip() or "Part"


# FreeWorks mate (FwMateType) -> SolidWorks mate; joints made in FreeCAD's own Assembly
# workbench carry only their JointType
_JOINT_MATE = {"Fixed": "Lock", "Cylindrical": "Concentric", "Slider": "Concentric", "Revolute": "Concentric",
               "Ball": "Coincident", "Parallel": "Parallel", "Perpendicular": "Perpendicular", "Angle": "Angle"}


def _mate_kind(joint):
    kind = getattr(joint, "FwMateType", "")
    if kind:
        return kind
    jt = getattr(joint, "JointType", "")
    if jt == "Distance":
        return "Distance" if abs(float(getattr(joint, "Distance", 0))) > 1e-9 else "Coincident"
    return _JOINT_MATE.get(jt)


def _point_on(shape):
    """A point inside the element (not on its edge), so SolidWorks finds the same face."""
    kind = shape.ShapeType
    if kind == "Vertex":
        return shape.Point
    if kind == "Edge":
        a, b = shape.ParameterRange
        return shape.valueAt((a + b) / 2.0)
    pts, tris = shape.tessellate(0.1)
    best, area = None, -1.0
    for i, j, k in tris:
        a = (pts[j] - pts[i]).cross(pts[k] - pts[i]).Length
        if a > area:
            best, area = (pts[i] + pts[j] + pts[k]) * (1.0 / 3.0), a
    return best if best is not None else shape.CenterOfMass


def _mate_ref(ref, index):
    """{"comp": component number, "kind": Face/Edge/Vertex, "point": assembly mm, "local": part mm}."""
    if not ref or ref[0] is None:
        return None
    obj, subs = ref[0], ref[1]
    sub = subs[0] if isinstance(subs, (list, tuple)) else subs
    comp = obj
    if obj not in index:                    # a joint made from the assembly root: Assembly.Component.Face
        first = sub.split(".")[0]
        comp = obj.Document.getObject(first)
        if comp not in index:
            return None
        sub = sub[len(first) + 1:]
    shape = comp.getSubObject(sub)
    if shape is None or shape.isNull():
        return None
    number, matrix = index[comp]
    p = _point_on(shape)
    local = matrix.inverse().multVec(p)
    kind = shape.ShapeType
    return {"comp": number, "kind": kind if kind in ("Face", "Edge", "Vertex") else "Face",
            "point": [p.x, p.y, p.z], "local": [local.x, local.y, local.z]}


def _mates(asm, index):
    """(mates, fixed component numbers, notes) for the SolidWorks assembly."""
    rows, fixed, notes = [], [], []
    for group in [o for o in asm.Group if o.TypeId == "Assembly::JointGroup"]:
        for j in group.Group:
            ground = getattr(j, "ObjectToGround", None)
            if ground is not None:
                if ground in index:
                    fixed.append(index[ground][0])
                continue
            if not hasattr(j, "JointType") or not hasattr(j, "Reference1"):
                continue
            name = j.Label.split(" (")[0]
            kind = _mate_kind(j)
            if kind is None:
                notes.append("%s: %s mate not saved (the file format has no plain mate for it)" % (name, j.JointType))
                continue
            refs = [_mate_ref(j.Reference1, index), _mate_ref(j.Reference2, index)]
            if kind == "Lock":
                comps = [r["comp"] for r in refs if r]
                if len(comps) != 2:
                    notes.append("%s: its components were not found" % name)
                    continue
            elif None in refs:
                notes.append("%s: a picked face or edge was not found" % name)
                continue
            rows.append({"name": name, "kind": kind, "refs": refs,
                         "distance": float(getattr(j, "Distance", 0) or 0),
                         "angle": float(getattr(j, "Angle", 0) or 0),
                         "lock_rotation": bool(getattr(j, "FwLockRotation", False)) or j.JointType == "Slider",
                         "suppressed": bool(getattr(j, "Suppressed", False))})
            if j.JointType == "Revolute" and not getattr(j, "FwMateType", ""):
                notes.append("%s: Revolute saved as a Concentric mate" % name)
    return rows, fixed, notes


def _unchanged_source(target):
    """The .SLDPRT an imported body came from, when nothing has been added to the body since."""
    path = getattr(target, "FwSourceFile", "")
    if not path or target.TypeId != "PartDesign::Body" or not os.path.isfile(path):
        return None
    from . import save_guard
    if save_guard.datums_moved(target):     # a moved plane changes the part, whatever the solid (switch on only)
        return None
    if save_guard.props_changed(target):    # a feature, sketch or datum setting changed (0.5.0 RC1)
        return None
    if not any(o.isDerivedFrom("PartDesign::Feature") and o.TypeId != "PartDesign::FeatureBase" for o in target.Group):
        return path
    from . import part as partmod
    key = getattr(target, "FwSourceShape", "")
    if key and key == partmod.shape_key(target.Shape):     # opened with its tree and not edited since
        return path
    return None


def _tree_body(target):
    """The body whose features make the component's part: the body itself, or the one body of a
    Part container (its other children only datums and sketches), else None."""
    if target.TypeId == "PartDesign::Body":
        return target
    if target.TypeId != "App::Part":
        return None
    bodies, others = [], []
    for o in target.Group:
        if o.TypeId == "PartDesign::Body":
            bodies.append(o)
        elif o.TypeId in ("App::Origin", "Sketcher::SketchObject") or o.isDerivedFrom("App::DocumentObjectGroup") \
                or o.TypeId.startswith(("PartDesign::Plane", "PartDesign::Line", "PartDesign::Point")):
            continue
        elif not getattr(o, "Shape", None) or o.Shape.isNull() or not o.Shape.Solids:
            continue
        else:
            others.append(o)
    return bodies[0] if len(bodies) == 1 and not others else None


ASSEMBLY_REFUSAL = (
    "%s can't be saved as a SOLIDWORKS assembly without the other CAD program. FreeCAD writes SOLIDWORKS "
    "assemblies itself only when they were opened with all their part files in the same folder, and only for "
    "the assembly layouts it has been tested on.\n\nIf some part files were missing when you opened it, put "
    "them next to the assembly, open it again and save. Your changes are still open: save them as a FreeCAD "
    "file so nothing is lost.\n\nDetails: %s")


def _own_layout(doc):
    """Opened in one of the measured layouts that have a writer of their own."""
    from .native_bore_assembly import MARKER as BORE_MATES
    from .native_grid_assembly import MARKER as GRID_MATES
    from .native_linear_assembly import MARKER as LINEAR_PATTERN
    from .native_mixed_mate_assembly import MARKER as MIXED_MATES
    from .native_named_assembly import MARKER as NAMED_ASSEMBLY
    from .native_nested_copy_save import MARKER, SAVED_MARKER
    from .native_ujoint_bundle import MARKER as NATIVE_UJOINT
    return any(doc.Meta.get(key) for key in (BORE_MATES, GRID_MATES, LINEAR_PATTERN, MIXED_MATES, NAMED_ASSEMBLY,
                                             MARKER, SAVED_MARKER, NATIVE_UJOINT))


def writes_copy(doc):
    """Save As .sldasm copies the SOLIDWORKS files this assembly was opened from and writes places, mates and states
    into the copy: no shape is read, so what a shape export asks of every feature does not stand in the way."""
    from .sldasm import fcbridge
    return bool(doc.Meta.get(fcbridge.MARKER)) and not _own_layout(doc)


def _save_copy(asm, path):
    from swstyle import exportguard

    from . import partedits
    from .sldasm import fcbridge
    exportguard.fresh([asm])
    reason = partedits.reason(asm)      # the part files are copied as they were opened
    if reason:
        raise SaveError(reason)
    # an assembly, a body or a component is often marked for nothing: places and shapes are compared as they are
    waiting = [o for o in exportguard._waiting([asm])
               if o.TypeId not in exportguard._HOLDERS and o.TypeId != "Assembly::JointGroup"]
    if waiting:
        raise SaveError("Cannot save %s. %s was changed and is not rebuilt yet. Rebuild it (Ctrl+B) and try again."
                        % (asm.Document.Label, waiting[0].Label))
    try:                        # opened from the file alone: write the changes into a copy of it
        fcbridge.hold_again(asm.Document)
        return fcbridge.save_native(asm.Document, path)
    except fcbridge.Refused as exc:
        raise SaveError("%s can't be saved as a SOLIDWORKS assembly without the other CAD program: %s."
                        % (asm.Document.Label, str(exc).rstrip(".")))


def export_assembly(objs, path):
    asm = _assembly(objs)
    if asm is None:
        raise SaveError("The document has no assembly to save.")
    from . import asmpicture, native_export
    missing = asmpicture.shown(asm.Document)
    if missing:
        raise SaveError(asmpicture.REASON % (asm.Document.Label, ", ".join(missing)))
    extension = os.path.splitext(path)[1].lower()
    tracked = _own_layout(asm.Document)
    from .sldasm import fcbridge
    from . import review053
    if review053.on("assemblies"):
        try:
            fcbridge.guard_complete(asm.Document, path if fcbridge.COMPONENT_FILES in asm.Document.Meta else None)
        except fcbridge.Refused as exc:
            raise SaveError(str(exc)) from exc
    # an assembly opened from the SLDASM file alone is written into a copy of that file; this comes before the
    # standalone trial writer, which is on whenever SOLIDWORKS is not used and only knows its own layouts
    if extension == ".sldasm" and writes_copy(asm.Document):
        return _save_copy(asm, path)
    if (extension == ".asmdot" or (extension == ".sldasm" and tracked)
            or native_export.use_trial("sldasm")):
        try:
            return export_native_trial(asm.Document, path)
        except NativeRefusal as exc:
            if extension != ".sldasm":
                raise
            # RC1: an assembly opened without its part files (or in a layout no writer knows) reached the
            # standalone writers, whose reason ("It holds 2 assemblies ...") does not tell the person what to do
            from . import save_guard
            raise NativeRefusal(ASSEMBLY_REFUSAL % (asm.Document.Label, save_guard.technical(exc))) from exc
    _need_solidworks()
    if params().GetBool("AssemblyTree", True):
        try:                    # subassemblies, patterns, folders, advanced mates, assembly cuts
            from . import asmrt
            import swstyle.asmcore  # noqa: F401  (FreeWorks' assemblies)
        except ImportError:
            asmrt = None
        if asmrt is not None:
            try:
                return asmrt.export_assembly(asm, path)
            except swapp.HelperError as exc:
                if "save-asm2" not in str(exc) and "unknown" not in str(exc).lower():
                    raise SaveError(str(exc))
                msg("The helper has no assembly save: saving components and mates only")
    folder = os.path.dirname(os.path.abspath(path))
    tmp = tempfile.mkdtemp(prefix="fw-sw-")
    try:
        import Import
        parts, files, components = [], {}, []
        index = {}                  # component -> (number, placement of its part in the assembly)
        for link in asm.Group:
            if link.TypeId != "App::Link" or link.LinkedObject is None:
                continue
            target = link.LinkedObject
            key = (target.Document.Name, target.Name)
            if key not in files:
                name = target.Document.Label if target.Document is not asm.Document else target.Label
                part_file = os.path.join(folder, _safe(name) + ".SLDPRT")
                step = os.path.join(tmp, "p%d.step" % len(files))
                # the part in its own coordinates: placement comes from the component
                saved = target.Placement
                row = {"step": step, "file": part_file}
                source = _unchanged_source(target)
                if source:
                    # an imported SolidWorks part nothing was added to: SolidWorks' own file, as it was
                    if os.path.normcase(source) != os.path.normcase(os.path.abspath(part_file)):
                        _backup(part_file)
                    parts.append({"copy": source, "file": part_file})
                    files[key] = part_file
                    where = link.Placement.multiply(target.Placement)
                    index[link] = (len(components), where.toMatrix())
                    components.append({"file": part_file, "name": link.Label, "matrix": _rows(where)})
                    continue
                try:
                    target.Placement = App.Placement()
                    Import.export([target], step)
                    body = _tree_body(target)
                    if body is not None and params().GetBool("SaveFeatureTree", True):
                        from . import fctree
                        try:
                            row["tree"] = fctree.body_data(body)         # in the part's own coordinates
                            row["tree"]["volume"] = body.Shape.Volume
                        except Exception as exc:
                            msg("%s: feature tree not exported (%s)" % (name, exc))
                finally:
                    target.Placement = saved
                _backup(part_file)
                parts.append(row)
                files[key] = part_file
            where = link.Placement.multiply(target.Placement)
            index[link] = (len(components), where.toMatrix())
            components.append({"file": files[key], "name": link.Label, "matrix": _rows(where)})
        if not components:
            raise SaveError("The assembly has no components.")
        import json
        spec = os.path.join(tmp, "spec.json")
        with open(spec, "w", encoding="utf-8") as fh:
            mates, fixed, notes = _mates(asm, index) if params().GetBool("SaveMates", True) else ([], [], [])
            json.dump({"parts": parts, "components": components, "mates": mates, "fixed": fixed}, fh)
        _backup(path)
        try:
            res = swapp.run("save-asm", [spec, path], "Saving %s..." % os.path.basename(path),
                            timeout=1800)
        except swapp.HelperError as exc:
            raise SaveError(str(exc))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    made = [m for m in res.get("mates", []) if m.get("ok")]
    notes += res.get("notes", [])
    notes += ["%s: %s" % (m["name"], m.get("why", "not made")) for m in res.get("mates", []) if not m.get("ok")]
    msg("Saved %s (%d components, %d part files, %d with their feature tree, %d of %d mates)" % (
        path, len(res.get("components", [])), len(res.get("parts_written", [])), res.get("parts_with_tree", 0),
        len(made), len(res.get("mates", []))))
    if notes:
        tell("%s was saved. About its mates:\n\n%s" % (os.path.basename(path), "\n".join(notes)),
             icon="warning")


@_own_write
def export(objs, path):
    from . import native_supporting

    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".sldprt", ".prtdot"):
            export_part(objs, path)
        elif ext in (".sldasm", ".asmdot"):
            if ext != ".sldasm" or not objs or not writes_copy(objs[0].Document):
                _require_rebuilt(objs)
            export_assembly(objs, path)
        elif ext in (".slddrw", ".drwdot"):
            doc = objs[0].Document if objs else App.ActiveDocument
            from .slddrw import fcbridge
            if ext == ".slddrw" and doc.Meta.get("FreeWorksSourceKind") == fcbridge.META_KIND:
                fcbridge.save_as(doc, path)
            else:
                export_native_trial(doc, path)
        elif ext[1:] in native_supporting.FORMATS:
            export_supporting(objs[0].Document if objs else App.ActiveDocument, path)
        else:
            from . import cadconv
            _require_rebuilt(objs)
            cadconv.save_file(objs, path)
    except (SaveError, Exception) as exc:
        tell("Could not save %s:\n\n%s" % (os.path.basename(path), exc), icon="warning")
        raise

# SPDX-License-Identifier: LGPL-2.1-or-later
"""Opens a SolidWorks part (.sldprt) as a FreeWorks part.

1. The exact solid comes from the file itself (sw2fc); no SolidWorks is needed for that.
2. The FeatureManager tree is read through the installed SolidWorks API or the
   standalone native history reader. The PartDesign tree is checked against the exact solid.
3. Otherwise, or when the tree does not come out right, the part opens the way SolidWorks
   opens a foreign file: one body per solid whose first feature is the exact shape,
   "Imported1", ready for new features on top.

The document remembers where it came from (doc.Meta FreeWorksSource*), so Save can offer to
write it back as a SolidWorks part.
"""
import math
import os

import FreeCAD as App
import Part

from . import doc_name, msg, native_labels, params, tell, warn
from . import swapp

TOLERANCE = 0.005        # share of the volume the rebuilt tree may differ by
DETAIL_TOLERANCE = 0.02  # ... when only detail features (fillets, chamfers, threads) did not rebuild
DETAIL_KINDS = ("fillet", "chamfer", "sweepthread", "thread", "cosmeticthread", "engraved text")
ACTIVE_CONFIGURATION = "FreeWorksActiveConfiguration"
SKETCH_ONLY_SOURCE = "FreeWorksSketchOnlySource"
SKETCH_ONLY_HORIZONTAL_DRIVER = "FreeWorksSketchOnlyHorizontalDriver"
LINED_MATCH = 1e-3              # as close as two solids can be told apart along lines (overlap.py)
SPARE_SKETCH_SOURCE = "FreeWorksSpareSketchSource"
NOTICE_LIST_LIMIT = 12   # features named one by one in the open notice
_not_rebuilt = {}        # document name -> log rows of features the last tree rebuild left out
_asked_plain = set()     # names of documents whose part was asked for without its features (import_wait)
_incomplete = {}         # document name -> names of its fillets that leave edges sharp the file has round
_loose = {}              # document name -> (feature, sketch) of copies that don't follow their sketch (sketch_follow)
_shape_off = {}          # document name -> how far its shape is off, when no feature is named for it (shapecheck)
_closed_error = [None]   # why the last closed-solid check failed with an exception


def _mixed_surfaces(bodies):
    """A solids-only replacement cannot represent a separate open face body."""
    shapes = [shape for _, shape, _ in bodies]
    return (any(shape.Solids for shape in shapes)
            and any(shape.Faces and not shape.Solids and not _closed(shape) for shape in shapes))


def exact_bodies(path, *, use_bridge=True):
    """[(label, shape, appearance)] for the part, from sw2fc (cached by file contents). A part
    sw2fc cannot decode is asked from SolidWorks instead, when it is installed."""
    from . import djb_import
    try:
        bodies = djb_import._convert(path)
    except djb_import.NoBodyGeometry:
        raise
    except Exception as exc:
        if not use_bridge or not swapp.use_solidworks():
            raise
        why = exc
    else:
        _closed_error[0] = None
        if not use_bridge or _mixed_surfaces(bodies) or all(_closed(shape) for _l, shape, _a in bodies) or not swapp.use_solidworks():
            return bodies
        check = "; the closed-solid check raised %s" % _closed_error[0] if _closed_error[0] else ""
        try:                    # a face decoded wrongly leaves an open shell: ask SolidWorks
            return solidworks_bodies(path)
        except Exception as exc:
            warn("%s: the decoded shape is not closed%s, and the other CAD program could not give it (%s)" % (
                os.path.basename(path), check, exc))
            return bodies
    try:
        return solidworks_bodies(path)
    except Exception as exc:
        raise RuntimeError("could not decode the part geometry (%s), and the other CAD program could not give it "
                           "either (%s)" % (why, exc))


def configured_bodies(path, configuration, *, data=None):
    """Read the stored geometry of one exact part configuration."""
    from pathlib import Path
    from .native_named_configuration_records import streams
    from .sw2fc import partition, xt
    from .sw2fc.build import Log, build_all
    from .sw2fc.convert import _drop_duplicate_bodies

    source = Path(path)
    member = f"Contents/Config-{configuration}-Partition"
    payload = (streams(source) if data is None else data).get(member)
    variants = partition.candidates({member: payload}) if payload is not None else []
    if not variants:
        raise ValueError(f"No stored geometry for part configuration {configuration}")
    graph = xt.parse(variants[0][3], binary=True)
    log = Log(False)
    bodies, builder = build_all(graph, log=log)
    if not bodies:
        raise ValueError(f"No bodies in part configuration {configuration}")
    appearances = list(builder.appearances)
    appearances += [None] * (len(bodies) - len(appearances))
    items = _drop_duplicate_bodies([(body[0], body[1], app) for body, app in zip(bodies, appearances)], log)
    return [(source.stem if len(items)==1 else f"{source.stem}_Body{index}", shape, app)
            for index, (shape, _kind, app) in enumerate(items, 1)]


def _closed(shape):
    try:                        # an open shell the solid leaves out is still a face decoded wrongly
        if any(not sh.isClosed() for sh in shape.Shells):
            return False
        solids = as_solid(shape).Solids
        return bool(solids) and all(x.isValid() and all(sh.isClosed() for sh in x.Shells) for x in solids)
    except Exception as exc:    # counted as not closed; the reason goes with the fallback warning
        _closed_error[0] = "%s: %s" % (type(exc).__name__, exc)
        App.Console.PrintLog("SOLIDWORKS part: closed-solid check failed (%s)\n" % _closed_error[0])
        return False


def solidworks_bodies(path):
    """The part's solids as SolidWorks writes them to STEP; no colours."""
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="fw-sw-")
    try:
        step = os.path.join(tmp, "part.step")
        swapp.run("export-step", [path, step], "Reading the shape...")
        shape = Part.read(step)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    solids = shape.Solids
    if not solids:
        raise RuntimeError("No solid came back")
    base = os.path.splitext(os.path.basename(path))[0]
    if len(solids) == 1:
        return SolidWorksBodies([(base, solids[0], None)])
    return SolidWorksBodies([("%s %d" % (base, i), sol, None) for i, sol in enumerate(solids, 1)])


class SolidWorksBodies(list):
    """Bodies as SolidWorks gave them (not decoded from the file)."""
    from_solidworks = True


def apply_appearance(obj, appearance, visible=True):
    from . import djb_import
    djb_import._apply_appearance(obj, appearance, visible)


def as_solid(shape):
    from . import rebuild
    return rebuild.as_solid(shape)


def mark_source(doc, path, kind, how):
    meta = dict(doc.Meta)
    meta.update({"FreeWorksSource": os.path.abspath(path), "FreeWorksSourceKind": kind,
                 "FreeWorksTree": how})
    doc.Meta = meta


def _configured_tree_supported(tree, configuration, configuration_name, archives):
    """Only admit the measured pad and through-cut families for a selected snapshot."""
    features = [item for item in tree["features"] if item.get("kind") != "plane"]
    roster = tuple(item["type"] for item in features)
    if roster not in (("ProfileFeature","Extrusion"),("ProfileFeature","Extrusion","ProfileFeature","Cut")):
        return False
    for item in features[1::2]:
        wanted = ("join","blind") if item["type"] == "Extrusion" else ("cut","through_all")
        if (item.get("operation"),item.get("end")) != wanted or item.get("draft") or item.get("both_directions"):
            return False
    if roster == ("ProfileFeature", "Extrusion") and features[0].get("sketch", {}).get("native_tube_profile"):
        from .native_configured_tube import agrees
        return agrees(tree, configuration, configuration_name, archives)
    from .sldtree.archive import read_names
    from .sldtree.configuration_objects import part_configuration_objects

    try:
        scope = part_configuration_objects(archives)[configuration]
        names = read_names(archives[f"Contents/Config-{configuration}-ResolvedFeatures"])
    except (KeyError,ValueError):
        return False
    selected_header = archives.get(f"Contents/Config-{configuration}-ModelHeader")
    if selected_header is None:
        return False
    saved = archives["Header2"] == selected_header
    if scope.active != saved or scope.name != configuration_name:
        return False

    suppressed = {ident for ident, feature in scope.features.items() if feature.suppressed}
    if suppressed:
        cut = features[-1]
        owners = [record.object_id for record in names if record.value == cut["name"]]
        if cut["type"] != "Cut" or len(owners) != 1 or owners[0] is None or suppressed != {owners[0]}:
            return False
        cut["saved_configuration_suppression"] = True
        cut["suppressed"] = True
    if any(item.get("suppressed") and not item.get("saved_configuration_suppression") for item in features):
        return False
    return True


def open_part(path, doc=None, read_tree=None, *, configuration=None, assembly_context=False, notify=False):
    """Opens the part in doc (a new document named after the file when None). Returns
    (doc, how) with how "tree" or "imported". notify (File > Open and Import) shows one
    notice when features were not rebuilt or the file holds data that is not read."""
    from .import_wait import opening
    from .openguard import Rebuilding
    wanted = read_tree if read_tree is not None else params().GetBool("ReadFeatureTree", True)
    wanted = bool(wanted) and os.path.splitext(path)[1].lower() == ".sldprt"
    with Rebuilding(path, wanted) as guard, opening(os.path.basename(path), wanted and not assembly_context):
        opened, how = _open_part(path, doc, False if guard.closed else read_tree, configuration, assembly_context, notify, guard)
    attach_views(opened.Objects)
    return opened, how


def attach_views(objs):
    """Give the Python features that have no view of their own FreeCAD's plain one. Until its Proxy is set, such a feature draws
    nothing, and a body that ends with it is invisible."""
    if App.GuiUp:
        for obj in objs:
            if "Python" in obj.TypeId and obj.isDerivedFrom("Part::Feature") and getattr(obj.ViewObject, "Proxy", 0) is None:
                obj.ViewObject.Proxy = 0


def _open_part(path, doc, read_tree, configuration, assembly_context, notify, guard):
    extension = os.path.splitext(path)[1].lower()
    active = None
    static_view = False
    saved_view = configuration is None      # the configuration the part was saved in
    general_configuration = False
    if (configuration is None or isinstance(configuration, str)) and extension == ".sldprt":
        from .native_named_configuration_records import UnresolvedPartConfiguration, active_part_scope
        try:
            active = active_part_scope(path, configuration)
        except UnresolvedPartConfiguration as error:
            from .native_static_configuration import sole_saved_view, stored_view
            if configuration is not None:
                active = stored_view(error.data, configuration)
            elif assembly_context:
                raise
            else:
                active = sole_saved_view(error.data)
            if active is None:
                raise
            static_view = True
            # sole_saved_view names the configuration the part was saved in and the slot its history and solid are in:
            # that history is rebuilt and compared like any other below (SyringePart1). A configuration asked for by
            # name stays without one.
            if configuration is not None or os.environ.get("FW_SAVED_VIEW_TREE", "1") == "0":
                read_tree = False
        configuration = None
    archives = None
    if active is not None:
        configuration, configuration_name, archives = active
    use_bridge = configuration is None and extension != ".prtdot"
    if read_tree is None:
        read_tree = params().GetBool("ReadFeatureTree", True)
    from .djb_import import NoBodyGeometry
    from .import_wait import stage
    stage("Reading the shape")
    try:
        bodies = (exact_bodies(path, use_bridge=use_bridge) if configuration is None
                  else configured_bodies(path, configuration, data=archives))
    except NoBodyGeometry:
        if read_tree and extension == ".sldprt" and active is None and configuration is None and not assembly_context:
            sketch_doc = _open_sketch_only_part(path, doc)
            if sketch_doc is not None:
                return sketch_doc, "tree"
        raise
    faces_missing = getattr(bodies, "incomplete_import", False)
    if faces_missing:
        # Never accept an editable tree against a partial geometry reference.
        read_tree = False
    mixed = _mixed_surfaces(bodies)
    if mixed:
        # The sheets stay as they are stored. The solids beside them are rebuilt when the features of the file need no
        # sheet but one an extrusion ends at (AX108B). The document is never written as a native part.
        read_tree = (read_tree and extension == ".sldprt" and active is None and configuration is None
                     and os.environ.get("FW_MIXED_TREE", "1") != "0")
        every_body, bodies = bodies, [body for body in bodies if body[1].Solids]
    if active is not None and not static_view and not mixed and any(not _closed(shape) for _label,shape,_appearance in bodies):
        raise ValueError("The saved active configuration has no supported closed solid")
    base = os.path.splitext(os.path.basename(path))[0]
    new_doc = doc is None
    existing_bodies = set() if new_doc else {o.Name for o in doc.Objects if o.TypeId == "PartDesign::Body"}
    if doc is None:
        doc = App.newDocument(doc_name(base))
        doc.Label = base
    how = "imported"
    ownership_issues = []
    upper_block_source = None
    cylinder_2022_source = None
    cylinder_2023_source = None
    cylinder_2024_source = None
    double_bore_source = None
    through_cut_source = None
    rebuilt_member = False
    rebuilt_frame = False
    rebuilt_corners = False
    if read_tree:
        stage("Reading the features")
        using_api = use_bridge and not mixed and swapp.use_solidworks()
        if using_api:
            tree = read_feature_tree(path)
            if extension == ".sldprt" and (tree is None or not tree.get("features")):
                using_api = False
        if not using_api:
            from . import sldtree
            history_available = active is None or f"Contents/Config-{configuration}-ResolvedFeatures" in archives
            tree = sldtree.read_tree(path, configuration=configuration, ownership_issues=ownership_issues) if history_available else None
            if mixed and tree is not None and tree.get("needs_surfaces"):
                tree = None
            if active is not None and tree is not None and not _configured_tree_supported(
                    tree,configuration,configuration_name,archives):
                # Any other tree is admitted only for the configuration the part was saved in,
                # with nothing suppressed: its stored history is then that configuration's own,
                # and the rebuild is checked against its stored solid like a one-configuration part.
                if saved_view and not assembly_context and not any(f.get("suppressed") for f in tree["features"]):
                    general_configuration = True
                else:
                    tree = None
            if tree is not None:
                from . import native_upper_block
                upper_block_source = native_upper_block.prefer_measured_pattern(tree, path)
                if active is None and extension == ".sldprt":
                    from . import native_bore_fillet
                    from . import native_cylinder_2022, native_cylinder_2023, native_cylinder_2024
                    from . import native_double_bore, native_through_cut_return

                    native_bore_fillet.annotate(tree, path)
                    cylinder_2022_source = native_cylinder_2022.annotate(tree, path)
                    if cylinder_2022_source is None:
                        cylinder_2023_source = native_cylinder_2023.annotate(tree, path)
                    if cylinder_2022_source is None and cylinder_2023_source is None:
                        cylinder_2024_source = native_cylinder_2024.annotate(tree, path)
                    if all(source is None for source in (cylinder_2022_source, cylinder_2023_source, cylinder_2024_source)):
                        through_cut_source = native_through_cut_return.annotate(tree, path)
                    if through_cut_source is None:
                        double_bore_source = native_double_bore.annotate(tree, path)
        retry = using_api and not getattr(bodies, "from_solidworks", False)
        if (tree is not None and tree["features"] and tree["features"][-1].get("native_loft_profiles")
                and not using_api and extension == ".sldprt" and active is None):
            from . import native_off_axis_loft, native_three_section_loft

            profiles = tree["features"][-1]["parents"]
            reader = native_three_section_loft if len(profiles) == 3 else native_off_axis_loft
            reference = reader.reference(path, tree)
            if reference is not None:
                appearance = bodies[0][2] if len(bodies) == 1 else None
                bodies = [(base, reference, appearance)]
        if tree is not None and not using_api and extension == ".sldprt" and configuration in (None, 0):
            from . import native_straight_weldment, native_weldment_corner_set, native_weldment_frame

            rebuilt_member = native_straight_weldment.rebuild(doc, path, tree, bodies)
            rebuilt_frame = native_weldment_frame.rebuild(doc, path, tree, bodies)
            rebuilt_corners = native_weldment_corner_set.rebuild(doc, path, tree, bodies)
        if rebuilt_member or rebuilt_frame or rebuilt_corners or (tree is not None and rebuild_tree(
                doc, tree, bodies, base, quiet=retry,
                exact_configuration=active is not None and not general_configuration,
                assembly_context=assembly_context)):
            how = "tree"
        elif using_api and extension == ".sldprt" and doc.Name not in _asked_plain:
            from . import sldtree
            recovered = sldtree.read_tree(path, ownership_issues=ownership_issues)
            if (recovered and recovered.get("features") and not recovered.get("errors")
                    and rebuild_tree(doc, recovered, bodies, base, quiet=True, assembly_context=assembly_context)):
                tree, using_api, how = recovered, False, "tree"
        if how == "imported" and tree is not None and retry and doc.Name not in _asked_plain:
            try:                # the decoded shape may be wrong: check against SolidWorks' own
                sw_bodies = solidworks_bodies(path)
            except Exception as exc:
                sw_bodies = None
                warn("%s: no shape came back (%s)" % (base, exc))
            if sw_bodies and rebuild_tree(doc, tree, sw_bodies, base):
                how, bodies = "tree", sw_bodies
            elif not sw_bodies:
                warn("%s: the feature tree did not rebuild; opened as an imported body" % base)
    if how == "imported":
        _hide_undisplayed(path, add_imported(doc, every_body if mixed else bodies, base), base)
    elif mixed:
        sheets = add_imported(doc, [body for body in every_body if not body[1].Solids], base)
        _hide_undisplayed(path, [o for o in doc.Objects if o.TypeId == "PartDesign::Body"] + sheets, base)
    mark_source(doc, path, "sldprt", how)
    if mixed:
        doc.Meta = {**doc.Meta, "FreeWorksMixedSurfaces": "1"}
        surface_notice = (("Open surface geometry" if how == "tree" else "Solid and open surface geometry")
                          + " imported without feature history. "
                          "Check the surfaces and save changes as a FreeCAD document.")
        warn("%s: %s" % (base, surface_notice))
    if ownership_issues:
        doc.Meta = {**doc.Meta, "FreeWorksAmbiguousSketch": ownership_issues[0]}
        warn("%s: %s Opened as an imported body. Native part save disabled." %
             (base, ownership_issues[0]))
    if new_doc and rebuilt_member:
        native_straight_weldment.remember(doc, path)
    if new_doc and rebuilt_frame:
        native_weldment_frame.remember(doc, path)
    if active is not None:
        doc.Meta = {**doc.Meta, ACTIVE_CONFIGURATION: configuration_name}
    doc.recompute()
    bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
    if new_doc and not static_view:
        try:            # a part of planes or sketches only (a Body may hold them): unchanged Save As copies the file
            from . import save_guard
            if not any(save_guard._has_solid(o) for o in doc.Objects):
                save_guard.remember_document(doc)
        except Exception as exc:
            App.Console.PrintLog("SOLIDWORKS part: document fingerprint not stored (%s)\n" % exc)
    if new_doc and len(bodies) == 1 and not static_view and not mixed:
        mark_source_body(bodies[0], path)
        if (how == "tree" and not using_api and extension == ".sldprt" and active is None and tree
                and any(f.get("sketch", {}).get("native_obround_drivers") for f in tree["features"])):
            if tree["features"][-1].get("kind") in ("native_obround_linear_pattern", "native_obround_pattern_mirror"):
                from . import native_obround_pattern_save
                native_obround_pattern_save.remember(doc, bodies[0], path, tree)
            elif any(f.get("sketch", {}).get("native_pad_top_support") for f in tree["features"]):
                from . import native_obround_pocket_state
                native_obround_pocket_state.remember(doc, bodies[0], path, tree)
            else:
                from . import native_obround_bore_save
                native_obround_bore_save.remember(doc, bodies[0], path, tree)
        if how == "tree" and not using_api and extension == ".sldprt" and active is None:
            if (tree and tree["features"][-1].get("name") == "Spare guide"
                    and tree["features"][-1].get("sketch", {}).get("native_unconsumed_dimension")):
                from .native_loose_sketch_save import remember_spare

                remember_spare(doc, bodies[0], path)
            if tree and any("native_concentric_rim_radius" in f.get("sketch", {}) for f in tree["features"]):
                from . import native_stepped_pad_save
                native_stepped_pad_save.remember(doc, bodies[0], path, tree)
            if tree and any(f.get("sketch", {}).get("native_d_profile_drivers") for f in tree["features"]):
                from . import native_d_profile_save
                native_d_profile_save.remember(doc, bodies[0], path, tree)
            if tree and any(f.get("sketch", {}).get("native_bearing_profile") for f in tree["features"]):
                from . import native_bearing_revolve_save
                native_bearing_revolve_save.remember(doc, bodies[0], path, tree)
            if tree and tree["features"] and tree["features"][-1].get("type") == "RevCut":
                from . import native_groove_sector_save
                native_groove_sector_save.remember(doc, bodies[0], path, tree)
            from . import native_corner_pocket_append, native_side_plane_rect_pad, native_vertex_pad

            native_vertex_pad.remember(doc, bodies[0], path, tree)
            native_side_plane_rect_pad.mark(doc, bodies[0], path, tree)
            native_corner_pocket_append.remember(doc, bodies[0], path, tree)
            from . import native_corner_pattern_append
            native_corner_pattern_append.remember(doc, bodies[0], path, tree)
            from . import native_corner_mirror
            native_corner_mirror.remember(doc, bodies[0], path, tree)
            from . import native_pattern_mirror_save
            native_pattern_mirror_save.remember(doc, bodies[0], path, tree)
        if how == "tree" and tree is not None:
            from . import native_corner_pocket
            native_corner_pocket.remember(doc, bodies[0], path, tree)
        if how == "tree" and tree is not None and tree.get("native_cylindrical_wrap"):
            from . import native_cylindrical_wrap_save

            native_cylindrical_wrap_save.remember(doc, bodies[0], path)
        if how == "tree" and tree is not None and tree.get("native_linear_grid"):
            from . import native_linear_grid_save

            native_linear_grid_save.remember(doc, path)
        if how == "tree" and tree is not None and tree.get("native_planar_split"):
            from . import native_planar_split_save

            native_planar_split_save.remember(doc, bodies[0], path)
        if how == "tree" and tree is not None and tree.get("native_combine_fillet"):
            from . import native_combine_fillet_save

            native_combine_fillet_save.remember(doc, bodies[0], path)
        elif how == "tree" and tree is not None and tree.get("native_body_combine"):
            from . import native_body_combine_save

            native_body_combine_save.remember(doc, bodies[0], path)
        if how == "tree" and tree is not None and "forming_recipient" in tree:
            from . import native_forming_recipient_save

            native_forming_recipient_save.remember(doc, tree)
        if how == "tree" and upper_block_source is not None:
            native_upper_block.remember(doc, bodies[0], upper_block_source)
        if how == "tree" and cylinder_2022_source is not None:
            native_cylinder_2022.remember(doc, bodies[0], cylinder_2022_source)
        if how == "tree" and cylinder_2023_source is not None:
            native_cylinder_2023.remember(doc, bodies[0], cylinder_2023_source)
        if how == "tree" and cylinder_2024_source is not None:
            native_cylinder_2024.remember(doc, bodies[0], cylinder_2024_source)
        if how == "tree" and double_bore_source is not None:
            native_double_bore.remember(doc, bodies[0], double_bore_source)
        elif how == "tree" and through_cut_source is not None:
            native_through_cut_return.remember(doc, bodies[0], through_cut_source)
        elif how == "tree" and not using_api and extension == ".sldprt" and active is None:
            from . import native_fresh_cut

            native_fresh_cut.remember(doc, path, tree)
        if how == "tree" and tree is not None and tree.get("native_compact_cylinder_release"):
            from . import native_fresh_cylinder

            native_fresh_cylinder.remember(doc, path, tree["native_compact_cylinder_release"])
        if how == "tree" and tree is not None and tree["features"][-1].get("native_counterbore_parameters"):
            from . import native_counterbore_diameter

            native_counterbore_diameter.remember(doc, bodies[0], path)
        if how == "tree" and tree is not None and tree["features"][-1].get("native_countersink_parameters"):
            from . import native_countersink

            native_countersink.remember(doc, bodies[0], path)
        if how == "tree" and tree is not None and tree["features"][-1].get("native_shaft_dressup") == "chamfer":
            from . import native_ujoint_shaft

            native_ujoint_shaft.remember(doc, bodies[0], path)
        if how == "tree" and tree is not None and any("end_cap_owner" in item for item in tree["features"]):
            from . import native_ujoint_yoke

            native_ujoint_yoke.remember(doc, bodies[0], path)
        if how == "tree" and tree is not None and any(
                "native_yoke_slot_dimensions" in item.get("sketch", {}) for item in tree["features"]):
            from . import native_ujoint_female_yoke

            native_ujoint_female_yoke.remember(doc, bodies[0], path)
        if how == "tree":
            from . import native_body_mirror, native_body_position, native_body_rotation
            from . import native_full_revolve, native_partial_revolve
            native_body_position.remember(doc, bodies[0], path)
            native_body_rotation.remember(doc, bodies[0], path)
            native_body_mirror.remember(doc,bodies[0],path)
            if extension == ".sldprt" and tree is not None:
                from . import native_patterned_cut_radius

                native_patterned_cut_radius.remember(doc, path, tree)
                if doc.Meta.get(native_patterned_cut_radius.MARKER):
                    from . import native_fresh_patterned

                    native_fresh_patterned.remember(doc, path)
                native_partial_revolve.remember(doc, bodies[0], path, tree)
                native_full_revolve.remember(doc, bodies[0], path, tree)
                from . import native_shell_save

                native_shell_save.remember(doc, bodies[0], path, tree)
                if tree["features"] and tree["features"][-1].get("native_loft_profiles"):
                    from . import native_loft_save, native_off_axis_loft

                    if len(tree["features"][-1]["parents"]) == 3:
                        from . import native_three_section_loft

                        native_three_section_loft.remember(doc, path, tree)
                    elif native_off_axis_loft.RECIPE in tree["features"][-1]:
                        native_off_axis_loft.remember(doc, path, tree)
                    else:
                        native_loft_save.remember(doc, bodies[0], path, tree)
                        from . import native_bored_loft_author

                        native_bored_loft_author.remember_prefix(doc, bodies[0], path, tree)
                elif any(item.get("native_loft_profiles") and len(item["parents"]) == 2
                         for item in tree["features"]):
                    from . import native_bore_fillet, native_bored_loft

                    if native_bored_loft.is_candidate(tree):
                        native_bored_loft.remember(doc, bodies[0], path, tree)
                    elif native_bore_fillet.is_candidate(tree):
                        native_bore_fillet.remember(doc, bodies[0], path, tree)
        if how == "tree" and active is not None and any(
                f.get("sketch", {}).get("native_tube_profile") for f in tree["features"]):
            from . import native_tube_save
            native_tube_save.remember(doc, bodies[0], path, tree)
        elif how == "tree" and active is not None and f"Contents/Config-{configuration}-ModelHeader" in archives:
            if archives["Header2"] == archives[f"Contents/Config-{configuration}-ModelHeader"]:
                from . import native_configured_cut, native_tall_depth

                native_configured_cut.remember(doc, bodies[0], path, archives, configuration_name)
                if configuration_name == "Tall":
                    native_tall_depth.remember(doc, bodies[0], path, archives)
            else:
                from . import native_selected_configuration

                native_selected_configuration.remember(doc, bodies[0], path, archives, configuration)
        if how == "tree" and tree is not None and tree["features"] and tree["features"][-1].get("kind") == "uniform_scale":
            from . import native_composed_body, native_scale

            if native_composed_body.stack(bodies[0]) is not None:
                native_composed_body.remember(doc, bodies[0], path)
            else:
                native_scale.remember(doc, bodies[0], path)
        if how == "tree" and tree is not None and tree["features"] and tree["features"][-1].get("kind") == "delete_patch":
            from . import native_delete_patch

            native_delete_patch.remember(doc,bodies[0],path)
    from . import sldmaterial
    sldmaterial.apply_from_file(doc, path, configuration_name if active is not None else None, archives)
    if (how == "tree" and not using_api and not assembly_context and saved_view
            and extension == ".sldprt" and not static_view and not _not_rebuilt.get(doc.Name)):
        fresh = [o for o in bodies if o.Name not in existing_bodies]
        if len(fresh) == 1:
            from . import clean_selection
            try:
                if not new_doc:
                    mark_source_body(fresh[0], path)
                clean_selection.remember(fresh[0])
            except Exception as exc:
                App.Console.PrintLog("Selected part export unavailable (%s)\n" % exc)
    guard.end()
    from .import_wait import done
    done()
    if guard.closed:
        from .openguard import notice
        warn(notice(os.path.basename(path)))
    if notify and not assembly_context:
        if how == "tree" and read_tree:
            text = outside_edges_notice(os.path.basename(path), doc, tree)
            if text:
                warn(text)
        text = open_notice(path, how, _not_rebuilt.get(doc.Name, []) if how == "tree" else [],
                           _incomplete.get(doc.Name, []) if how == "tree" else [],
                           _shape_off.get(doc.Name) if how == "tree" else None,
                           _loose.get(doc.Name, []) if how == "tree" else [])
        plain = ""
        if how == "imported" and extension == ".sldprt" and not mixed and not ownership_issues:
            plain = (notice(os.path.basename(path)) if guard.closed
                     else plain_body_notice(path, tree if read_tree else None, faces_missing, bool(bodies),
                                            doc.Name in _asked_plain))
        if plain:
            text = plain + ("\n\n" + text.split("\n\n", 1)[1] if text else "")
        if ownership_issues:
            text = ownership_issues[0] + " Opened as an imported body. Native part save disabled. " + (text or "")
        if mixed:
            text = surface_notice + " " + (text or "")
            if doc.Name in _asked_plain:
                text = plain_body_notice(path, tree, False, asked=True) + " " + text
        if text:
            tell(text, icon="warning")
    _not_rebuilt.pop(doc.Name, None)
    _incomplete.pop(doc.Name, None)
    _shape_off.pop(doc.Name, None)
    _loose.pop(doc.Name, None)
    _asked_plain.discard(doc.Name)
    return doc, how


def unread_file_data(path):
    """What the file holds that opening does not read: a list of short phrases."""
    import re
    try:
        from .sldtree.container import read_streams
        with open(path, "rb") as handle:
            _kind, streams = read_streams(handle.read())
    except Exception as exc:
        App.Console.PrintLog("SOLIDWORKS part: file data not checked (%s)\n" % exc)
        return []
    found = []
    names = set()
    for name, data in streams.items():
        if name == "docProps/custom.xml" or re.fullmatch(r"docProps/Config-\d+-Properties\.xml", name):
            names.update(n.decode("utf-8", "replace") for n in re.findall(rb'name="([^"]+)"', data))
    names -= {"DocumentSummaryInformation", "UserDefinedProperties"}
    if names:
        found.append("%d custom propert%s (%s)" % (len(names), "y" if len(names) == 1 else "ies",
                                                  ", ".join(sorted(names)[:6]) + (", ..." if len(names) > 6 else "")))
    tree = streams.get("swXmlContents/MATERIALTREE", b"")
    materials = sorted({m.split("|")[-1] for m in re.findall(r'<material name="([^"]+)"',
                                                             tree.decode("utf-16", "ignore"))})
    from . import sldmaterial
    if materials and not sldmaterial._enabled():   # read on open otherwise
        found.append("material %s" % ", ".join(materials))
    info = streams.get("docProps/ISolidWorksInformation.xml", b"")
    if b"swEquations_LinktoExternalFilePath" in info:
        found.append("equations linked to an outside file")
    return found


def outside_edges_notice(name, doc, tree):
    """One line naming the sketches that SOLIDWORKS ties to edges outside them and that are not tied here,
    or "" when there is none. Only those whose tie the file shows (sldtree/outside_edges.py)."""
    wanted = {f["name"]: f["sketch"]["outside_edges"] for f in (tree or {}).get("features", [])
              if f.get("type") == "ProfileFeature" and (f.get("sketch") or {}).get("outside_edges")}
    sketches = [o for o in doc.Objects if o.isDerivedFrom("Sketcher::SketchObject")]
    found = []
    for wish, edges in wanted.items():
        mine = [o for o in sketches if o.Label == wish or o.Label.startswith(wish + " (")]
        if mine and not any(len(o.ExternalGeometry) >= edges for o in mine):    # none, or only some are tied
            found.append(wish)
    if not found:
        return ""
    shown = ", ".join(found[:NOTICE_LIST_LIMIT])
    if len(found) > NOTICE_LIST_LIMIT:
        shown += " and %d more" % (len(found) - NOTICE_LIST_LIMIT)
    one = len(found) == 1
    return ("%s: SOLIDWORKS ties %s to edges outside %s. Not all of that is read, so %s not follow when those "
            "edges move: %s." % (name, "a sketch" if one else "%d sketches" % len(found), "it" if one else "them",
                        "the sketch may" if one else "these sketches may", shown))


def open_notice(path, how, not_rebuilt, incomplete=(), shape_off=None, loose=()):
    """The text of the open notice, or "" when there is nothing to tell."""
    name = os.path.basename(path)
    parts = []
    if not_rebuilt:
        rows = ["  %s%s" % (row["feature"], " (%s)" % row["kind"] if row.get("kind") else "")
                for row in not_rebuilt[:NOTICE_LIST_LIMIT]]
        if len(not_rebuilt) > NOTICE_LIST_LIMIT:
            rows.append("  ... and %d more" % (len(not_rebuilt) - NOTICE_LIST_LIMIT))
        parts.append("%s opened with its feature tree, but %s not rebuilt and %s missing from the model:\n%s" % (
            name, "1 feature was" if len(not_rebuilt) == 1 else "%d features were" % len(not_rebuilt),
            "is" if len(not_rebuilt) == 1 else "are", "\n".join(rows)))
    if incomplete:
        parts.append("%s%s in SOLIDWORKS than here: some edges could not be rounded and stay sharp." % (
            " and ".join(incomplete), " rounds more edges" if len(incomplete) == 1 else " round more edges"))
    if shape_off is not None:
        parts.append("Its shape is not exactly the one saved in the file: %s. Compare it with the original before you "
                     "make the part." % how_far(shape_off))
    if loose:
        rows = ["  %s does not change with %s" % row for row in loose[:NOTICE_LIST_LIMIT]]
        if len(loose) > NOTICE_LIST_LIMIT:
            rows.append("  ... and %d more" % (len(loose) - NOTICE_LIST_LIMIT))
        parts.append("Some features have their own copy of the areas of a sketch, so changing that sketch leaves them as "
                     "they are:\n%s" % "\n".join(rows))
    if os.path.splitext(path)[1].lower() == ".sldprt":
        data = unread_file_data(path)
        if data:
            parts.append("The file also has %s. FreeCAD does not read these yet, so they are not shown here "
                         "and a Save As may leave them out." % "; ".join(data))
    if parts and not not_rebuilt:
        parts.insert(0, "%s opened%s." % (name, " with its feature tree" if how == "tree" else " as an imported body"))
    return "\n\n".join(parts)


def how_far(off):
    """"up to 0.52 mm off, at Fillet7", for what shapecheck.difference found; two digits, rounded up."""
    away, name = off
    _text, factor, unit = App.Units.Quantity(1.0, App.Units.Length).getUserPreferred()     # not 21 micrometres
    away /= factor
    step = 10.0 ** (math.floor(math.log10(away)) - 1)
    return "up to %g %s off%s" % (math.ceil(away / step - 1e-9) * step, unit, ", at %s" % name if name else "")


def plain_body_notice(path, tree, faces_missing, body=True, asked=False):
    """Why a part opens without its features, or "" when it has none or the person turned reading them off.
    body: features can be added to it (open surfaces get no Body)."""
    name = os.path.basename(path)
    if faces_missing:
        return ("%s opened as an imported body without its features, and the body is not complete: some of its faces "
                "could not be read." % name)
    if not params().GetBool("ReadFeatureTree", True):
        return ""
    if asked:
        return ("%s opened as an imported body, because you stopped building its features. It has the saved shape. "
                "Open the file again to build them." % name)
    steps = None if tree is None else [
        f for f in tree["features"] if f.get("kind") != "plane" and not str(f.get("type")).endswith("Folder")
        and f.get("type") not in ("Attribute", "DetailCabinet", "MarkerHolder", "OriginProfileFeature")]
    if steps is not None and all(f.get("kind") == "imported" or f.get("type") in (
            "BaseBody", "MBimport", "ImportedBody", "Imported") for f in steps):
        return ""                       # an imported body in SOLIDWORKS too
    why = "could not be read" if steps is None else "could not be rebuilt to the shape saved in the file"
    return ("%s opened as an imported body. Its features %s, so they are not shown. It has the saved shape%s."
            % (name, why, ", and you can add new features to it" if body else ""))


def read_feature_tree(path):
    """The tree as SolidWorks reports it, or None. Any failure of the other CAD program (a COM
    "remote procedure call failed", a helper that died, an unreadable answer) returns None, so a
    .SLDPRT falls back to the file's own history (sldtree) instead of failing to open."""
    try:
        return swapp.run("tree", [path], "Reading the feature tree...")["tree"]
    except Exception as exc:
        then = ("reading the history stored in the file instead" if path.lower().endswith(".sldprt")
                else "opened as an imported body")
        warn("%s: the other CAD program did not give the feature tree (%s); %s" % (
            os.path.basename(path), exc, then))
        return None


def mark_source_body(body, path):
    """Remembers the SolidWorks file a body was opened from and its shape as opened, so an
    unchanged body saves as that file (features FreeWorks could not rebuild stay intact)."""
    if not hasattr(body, "FwSourceFile"):
        body.addProperty("App::PropertyFile", "FwSourceFile", "Source file",
                         "The SolidWorks part this body was opened from")
    body.FwSourceFile = os.path.abspath(path)
    body.setEditorMode("FwSourceFile", 1)
    if not hasattr(body, "FwSourceSha"):
        body.addProperty("App::PropertyString", "FwSourceSha", "Source file",
                         "SHA-256 of the SolidWorks file as opened")
    try:        # the depth, stretch and revolve writers edit these bytes only (native_pad_stretch_save.source_bytes)
        from hashlib import sha256
        with open(path, "rb") as stream:
            body.FwSourceSha = sha256(stream.read()).hexdigest()
    except OSError as exc:
        body.FwSourceSha = ""
        App.Console.PrintLog("FreeCAD files: no source fingerprint for %s (%s)\n" % (body.Name, exc))
    body.setEditorMode("FwSourceSha", 2)
    body.Document.recompute()
    if not hasattr(body, "FwSourceShape"):
        body.addProperty("App::PropertyString", "FwSourceShape", "Source file",
                         "Fingerprint of the shape as opened")
    body.FwSourceShape = shape_key(body.Shape)
    body.setEditorMode("FwSourceShape", 2)
    try:        # shape AND tree as opened: Save As of an unchanged part copies the original file (save_guard)
        from . import save_guard
        save_guard.remember(body)
    except Exception as exc:
        App.Console.PrintLog("FreeCAD files: no tree fingerprint for %s (%s)\n" % (body.Name, exc))


def shape_key(shape):
    """A fingerprint of a solid: changes with any edit that changes the geometry."""
    try:
        b = shape.BoundBox
        return "%.6g|%.6g|%s" % (shape.Volume, shape.Area, ",".join("%.4f" % x for x in (
            b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax)))
    except Exception:
        return ""


def _open_sketch_only_part(path, doc):
    """Rebuild a native part made exclusively of support planes and sketches."""
    from . import rebuild_api, sldtree

    tree = sldtree.read_tree(path)
    if not tree or tree.get("errors"):
        return None
    features = [feature for feature in tree["features"] if feature.get("kind") != "plane"]
    # A part saved with only its three standard planes (no body, no sketch) opens empty, as in SOLIDWORKS.
    if not features and sorted(f.get("name") for f in tree["features"]) != ["Front Plane", "Right Plane", "Top Plane"]:
        return None
    if any(feature.get("type") != "ProfileFeature" or feature.get("suppressed")
                           or not feature.get("sketch", {}).get("segments") for feature in features):
        return None
    new_doc = doc is None
    if new_doc:
        label = os.path.splitext(os.path.basename(path))[0]
        doc = App.newDocument(doc_name(label))
        doc.Label = label
    existing = {obj.Name for obj in doc.Objects}
    undo = doc.UndoMode
    doc.UndoMode = 0
    try:
        with native_labels():
            rebuilder = rebuild_api.ApiRebuilder(tree, Part.Shape(), document=doc)
            rebuilder.run()
        for feature in features:
            sketch = rebuilder.made[feature["name"]]
            if sketch.GeometryCount < len(feature["sketch"]["segments"]) or sketch.solve() != 0:
                raise ValueError("The native sketch did not rebuild completely")
            sketch.Visibility = True
        if len(features) == 1:
            # Dimensions FreeWorks added to a native sketch (vertical, aligned, D2, angle) get their constraints
            try:
                from pathlib import Path as _Path
                from .native_loose_sketch_save import restore_added_dimensions

                restore_added_dimensions(rebuilder.made[features[0]["name"]], _Path(path).read_bytes())
            except Exception as exc:
                App.Console.PrintLog("SOLIDWORKS part: added sketch dimensions not restored (%s)\n" % exc)
        doc.recompute()
        mark_source(doc, path, "sldprt", "tree")
        if new_doc:
            from hashlib import sha256
            from pathlib import Path

            meta = {**doc.Meta, SKETCH_ONLY_SOURCE: sha256(Path(path).read_bytes()).hexdigest()}
            if len(features) == 1:
                sketch = rebuilder.made[features[0]["name"]]
                if sketch.GeometryCount == 3 and any(
                    (c.Type, c.First, c.FirstPos, c.Second, c.SecondPos, c.Name) == ("DistanceX", 0, 1, 0, 2, "D1")
                    and sketch.getActive(i) and sketch.getDriving(i) for i, c in enumerate(sketch.Constraints)
                ):
                    meta[SKETCH_ONLY_HORIZONTAL_DRIVER] = sketch.Name
            doc.Meta = meta
            try:        # unchanged Save As copies the file (Belt1, Belt2: sketches only, since reader050-b)
                from . import save_guard
                save_guard.remember_document(doc)
            except Exception as exc:
                App.Console.PrintLog("SOLIDWORKS part: document fingerprint not stored (%s)\n" % exc)
        return doc
    except (KeyError, ValueError, RuntimeError):
        for obj in reversed(doc.Objects):
            if obj.Name not in existing:
                doc.removeObject(obj.Name)
        if new_doc:
            doc.UndoMode = undo
            App.closeDocument(doc.Name)
            doc = None
        return None
    finally:
        if doc is not None:
            doc.UndoMode = undo


def _sewn_solid(shape):
    """A decoded body whose faces miss each other only by a small gap leaves an open shell.
    Sewn with a growing tolerance (at most 0.05 mm) it can close; the closed, valid solid is
    used only as the shape a rebuilt tree is checked against (the imported body is unchanged).
    None when no tolerance closes it, for example when a face is missing."""
    faces = shape.Faces
    if not faces:
        return None
    for tolerance in (1e-4, 1e-3, 1e-2, 5e-2):
        try:
            sewn = Part.makeShell([face.copy() for face in faces])
            sewn.sewShape(tolerance)
            shells = [sh for sh in sewn.Shells if sh.isClosed()]
            if len(shells) != len(sewn.Shells) or not shells:
                continue
            solids = []
            for sh in shells:
                solid = Part.makeSolid(sh)
                if solid.Volume < 0:
                    solid.reverse()
                solids.append(solid)
            if all(x.isValid() and x.Volume > 1e-9 for x in solids):
                App.Console.PrintLog("FreeCAD files: open shell sewn shut at %g mm\n" % tolerance)
                return solids
        except Exception:
            continue
    return None


def _faces_outside_solids(shape):
    """True for a decoded body with closed pieces and other faces beside them."""
    try:
        inside = sum(len(solid.Faces) for solid in shape.Solids)
        return 0 < inside < len(shape.Faces)
    except Exception:
        return False


def reference_shape(bodies):
    solids = []
    for _label, shape, _app in bodies:
        solids.extend(as_solid(shape).Solids)
    if not solids:
        for _label, shape, _app in bodies:
            solids.extend(_sewn_solid(shape) or [])
    if not solids:
        return None
    return solids[0] if len(solids) == 1 else Part.makeCompound(solids)


def _require_slot_links(tree, rebuilt, before, reference=None):
    """A static volume match cannot establish that both slot edits will propagate."""
    features = tree["features"]
    drivers = [row for row in features
               if "width" in ((row.get("sketch") or {}).get("slot_driver") or {})]
    if not drivers:
        return
    from . import converted_cap_link

    stock_sk, _, driver, cut, cap, pad = [row for row in features if row["type"] != "RefPlane"]
    if (drivers != [driver] or driver["sketch"]["slot_driver"].get("verified_cap") is not True
            or cap["sketch"].get("converted_cap_source") != cut["name"]):
        raise ValueError("Slot edge ownership is unresolved")

    def profile(feature):
        value = feature.Profile
        return value[0] if isinstance(value, (list, tuple)) else value

    slot, pocket, sketch, boss = [rebuilt.made[row["name"]] for row in (driver, cut, cap, pad)]
    doc = rebuilt.body.Document
    if any(obj.Document != doc or obj.Name in before or not obj.isValid()
           for obj in (slot, pocket, sketch, boss)):
        raise ValueError("Slot dependencies are missing or invalid")
    if (rebuilt.body.Tip != boss or boss.TypeId != "PartDesign::Pad"
            or profile(boss) != sketch or profile(pocket) != slot
            or not slot.FullyConstrained or sketch.FwConvertedSupport != pocket
            or not sketch.FwConvertedBindings or not getattr(sketch, "FwCapAssociation", "")):
        raise ValueError("Slot rebuild did not retain the linked extrusion profile")
    if ("Equations" in before or getattr(sketch, "FwSlotProfile", None) != slot
            or not getattr(slot, "FwSlotEquations", None)):
        raise ValueError("Missing slot equation ownership")
    issue = converted_cap_link.validate(sketch)
    if issue != "":
        raise ValueError(issue or "Cannot verify the linked extrusion profile")
    proof = driver["sketch"]["slot_driver"]
    if "polygon_prisms" in proof or len(stock_sk["sketch"].get("dimensions", ())) == 6:
        from .sldtree.polygon_slot import require_shape
        require_shape(reference, proof["polygon_prisms"])
        require_shape(boss.Shape, proof["polygon_prisms"])
        if not abs(reference.common(boss.Shape).Volume-reference.Volume)<1e-6:
            raise ValueError("Rebuilt polygon does not cover the source solids")


def rebuild_tree(doc, tree, bodies, base, quiet=False, *, exact_configuration=False, assembly_context=False):
    """Rebuilds the SolidWorks tree in doc. True when it matches the exact solid; otherwise
    everything it made is removed again."""
    from . import rebuild_api
    if tree.get("rim_history_unresolved"):
        return False
    if any(f.get("revolution_axis_error") and not f.get("suppressed") for f in tree["features"]):
        # An exact solid can match even when it comes from a different sketch axis.
        return False
    if tree.get("unrepresented_variable_fillet"):
        return False
    terminal = tree["features"][-1] if tree["features"] else {}
    delete_mode = terminal.get("delete_face_mode") if terminal.get("kind") == "delete_patch" else None
    rollback = tree.get("native_rollback_tip")
    sheet = delete_mode == 0 and not rollback
    if not sheet and any(_faces_outside_solids(shape) for _label, shape, _appearance in bodies):
        # The reference would hold only the closed pieces, and a tree matching those hides the rest.
        warn("%s: part of a body is not closed, so its feature tree could not be checked; "
             "opened as an imported body" % base)
        return False
    ref = (bodies[0][1] if len(bodies) == 1 else None) if sheet else reference_shape(bodies)
    if "forming_recipient" in tree:
        from . import editable_forming_recipient

        return editable_forming_recipient.rebuild(doc, tree["forming_recipient"], ref)
    if ref is None:
        return False
    before = set(o.Name for o in doc.Objects)
    real_new = App.newDocument
    App.newDocument = lambda *a, **k: doc         # the rebuilder makes its own document
    undo = doc.UndoMode
    doc.UndoMode = 0                              # trial features are no undo steps
    mismatch_reason = None
    try:
        with native_labels():
            r = rebuild_api.ApiRebuilder(tree, ref)
            r.run()
            _require_slot_links(tree, r, before, ref)
            from .annular_history import verify
            verify(tree, r)
            if rollback:
                tip = r.made[rollback]
                end = r.body.Tip
                end.Visibility = False
                r.body.Tip = tip
                tip.Visibility = True
                doc.recompute()
                r.ref, r.ref_vol = ref, abs(ref.Volume)
        final = r.tip_shape()
        err = float("inf") if sheet else r.final_mismatch(final)
        # A noisy intersection can exceed the smaller solid. The symmetric
        # difference cannot be less than the absolute volume difference.
        if not sheet and r.ref is not None and final is not None and not final.isNull():
            err = max(err, abs(abs(final.Volume) - r.ref_vol))
        good = err <= TOLERANCE * r.ref_vol
        failed = [row for row in r.log if row["status"] in ("failed", "not rebuilt", "deferred")]
        # a fillet OpenCASCADE cannot roll, or a modelled thread, only changes details: keep the
        # tree (the part saves back as SolidWorks' own file while it is unchanged)
        # asmstricttree050: inside an assembly the detail allowance is not used. The tree must be within
        # TOLERANCE, otherwise the exact solid opens, so that the faces the mates name are all there
        # (hook on 26.3: Chamfer3 not rebuilt, 1.26 % off, the bore Concentric2/6/9 use was gone).
        # FW_ASM_STRICT_TREE=0: the allowance applies inside assemblies too, as before
        # a fillet or chamfer that OCC can't put on all of its edges is a detail that is missing too (forked Fillet1)
        short = [row for row in r.log if row["status"] == "rebuilt" and row.get("partial")
                 and str(row.get("kind", "")).lower() in DETAIL_KINDS]
        if not good and (failed or short) and err <= DETAIL_TOLERANCE * r.ref_vol and \
                all(str(row.get("kind", "")).lower() in DETAIL_KINDS for row in failed) and \
                not (assembly_context and os.environ.get("FW_ASM_STRICT_TREE") != "0"):
            good = True
        if any(item.get("end") == "through_all" and item.get("end2") == "blind"
               for item in tree["features"]):
            good = good and not failed
        if delete_mode is not None:
            from .delete_patch import matches_result

            good = not failed and terminal["name"] in r.made and matches_result(final, ref, 2 if rollback else delete_mode)
        shells = [item for item in tree["features"] if item.get("kind") == "shell" and not item.get("suppressed")]
        # ... but not a shell whose open faces and thickness the file gives. The limits above are enough for it: inward and
        # outward walls have nothing in common (AX-122B: a fillet behind the shell is missing 13 of its 50 edges)
        named = {row["feature"] for row in r.log if row["status"] == "rebuilt" and row.get("kind") == "shell" and row.get("named")}
        # one with more than one thickness (D2 and so on: multi-thickness faces) is not made with them, so not that one
        if shells and all(item["name"] in named and item["name"] in r.made and len(item.get("dimensions") or ()) < 2
                          for item in shells):
            good = good and final is not None and final.isValid()
        elif any(not item.get("native_cylinder_shell") or item["name"] not in r.made for item in shells):
            # a shell OCC rebuilt (Thickness or tube bore) is kept only when the whole result is a strict match:
            # every shell made, nothing failed, valid, the same face count, volume within 1e-5 (drive shaft
            # plate, CrutchPart2: 0.0 % off but opened imported). FW_SHELL_STRICT=0: every such shell rejected
            strict = (os.environ.get("FW_SHELL_STRICT") != "0" and not failed and final is not None
                      and all(item["name"] in r.made for item in shells) and final.isValid()
                      and len(final.Faces) == len(ref.Faces) and err <= 1e-5 * r.ref_vol)
            if not strict:
                good = False
        if terminal.get("kind") in ("move_copy_body","body_mirror"):
            from .body_transform import matches_result

            good = (not failed and terminal["name"] in r.made
                    and matches_result(final,ref,terminal))
        if exact_configuration or any(key in terminal for key in (
                'native_counterbore_parameters', 'native_countersink_parameters', 'native_cylinder_shell')):
            modeling = [item for item in tree["features"] if item.get("kind") != "plane"]
            good = (good and not failed and err <= max(1e-8,1e-10*r.ref_vol) and final is not None
                    and len(final.Faces) == len(ref.Faces) and final.isValid()
                    and all(item["name"] in r.made for item in modeling))
            if good and modeling[-1]["type"] == "Cut":
                pad = r.made[modeling[1]["name"]]
                cut = r.made[modeling[-1]["name"]]
                good = cut.BaseFeature == pad and cut.TypeId == "PartDesign::Pocket"
                if good and modeling[-1].get("saved_configuration_suppression"):
                    good = cut.Suppressed and abs(pad.Shape.Volume-cut.Shape.Volume) <= 1e-8
                elif good:
                    good = not getattr(cut,"Suppressed",False) and pad.Shape.Volume-cut.Shape.Volume > 1e-8
        if terminal.get("native_shaft_dressup") == "chamfer":
            from .shaft_dressup import matches_boundary

            good = not failed and terminal["name"] in r.made and matches_boundary(final, ref)
        if not exact_configuration and (any(row.get("stock_boundary") for row in r.log)
                                        or any("end_cap_owner" in item for item in tree["features"])):
            from .shaft_dressup import matches_boundary

            # Nearly coincident Boolean operands can give a common volume larger than
            # either input. Verify trims and two-way boundary samples for these cuts.
            good = (not failed and terminal["name"] in r.made
                    and matches_boundary(final, ref, volume_tolerance=1e-4,
                                         area_tolerance=0.25, centroid_tolerance=0.002))
            if (not good and not failed and terminal["name"] in r.made and final is not None and final.isValid()
                    and not any("end_cap_owner" in item for item in tree["features"])):
                # A corner of fillets that is patched in another way has other faces than the file's (saddle: 94 for
                # 62, 0.003 % off). The measure along lines makes no boolean, so it can vouch for the solid as well.
                lined = r._lined_err(final)
                good = lined is not None and lined <= LINED_MATCH * r.ref_vol
        if tree.get("native_planar_split"):
            from .body_transform import matches_body_set

            good = not failed and matches_body_set(final, ref, 2)
        if tree.get("native_cylindrical_wrap") or tree.get("native_linear_grid"):
            from .body_transform import matches_solid

            good = not failed and terminal["name"] in r.made and matches_solid(final, ref)
        if good and (final is None or len(final.Solids) != len(ref.Solids)):
            mismatch_reason = "the saved part has a different number of solids"
        elif good and any(item.get("kind") == "wrap" and not item.get("suppressed")
                          and item["name"] not in r.made for item in tree["features"]):
            mismatch_reason = "an active wrap could not be rebuilt"
        good = good and mismatch_reason is None
        if good and rollback and assembly_context:
            # SOLIDWORKS resolves an assembly component through its complete timeline.
            # Validate the saved body at its original position before moving the local copy.
            tip.Visibility = False
            r.body.Tip = end
            end.Visibility = True
            doc.recompute()
        if good and not exact_configuration:
            from . import follow_faces
            follow_faces.attach(r, tree)
            from . import sketch_follow
            _loose[doc.Name] = sketch_follow.attach(r.body)
            try:
                from . import edge_ties
                edge_ties.tie(doc, tree, r)
            except Exception as exc:
                App.Console.PrintLog("Edge ties not made (%s)\n" % exc)
        if good and hasattr(r, "add_threads"):
            # threads go on last, once the check is done: a boolean of the modelled thread
            # against SolidWorks' own threaded shape can stall OpenCASCADE
            r.add_threads()
        failed = [row for row in r.log if row["status"] in ("failed", "not rebuilt", "deferred")]
    except Exception as exc:
        warn("%s: feature tree rebuild stopped: %s" % (base, exc))
        good, failed, r = False, [], None
    finally:
        App.newDocument = real_new
        doc.UndoMode = undo
    if good:
        r.body.Label = base if r.body.Label in ("Part", "Body") else r.body.Label
        if bodies and bodies[0][2]:
            doc.recompute()
            apply_appearance(r.body, bodies[0][2])
        _not_rebuilt[doc.Name] = list(failed)
        named = r.incomplete_fillets(err)
        if err > TOLERANCE * r.ref_vol:     # kept in spite of what is missing, so it is said
            named += [row["feature"] for row in short if row["feature"] not in named]
        _incomplete[doc.Name] = named
        msg("%s: opened with its feature tree (%d features%s)" % (
            base, len({row["feature"] for row in r.log}), ", %d not rebuilt" % len(failed) if failed else ""))
        for row in failed:
            msg("  %s: %s %s" % (row["feature"], row["status"], row.get("kind", "")))
        if not sheet and not failed and not _incomplete[doc.Name]:
            from . import shapecheck
            off = shapecheck.difference(
                final, r.ref, err, [o for o in r.body.Group if o.isDerivedFrom("PartDesign::Feature")])
            sharp = sorted({row["feature"] for row in r.log if row["status"] == "rebuilt" and row.get("partial")
                            and row.get("kind") == "fillet"})
            if off is not None:
                _incomplete[doc.Name] = sharp           # says more than a distance
                if not sharp or (off[1] and off[1] not in sharp):
                    _shape_off[doc.Name] = off
        for name in _incomplete[doc.Name]:
            msg("  %s: rounds fewer edges than in SOLIDWORKS" % name)
        if _shape_off.get(doc.Name) is not None:
            msg("  shape: not exactly as saved, %s" % how_far(_shape_off[doc.Name]))
        for row in r.log:
            if row["status"] == "kept suppressed":
                msg("  %s: kept suppressed, because %s" % (row["feature"], row["reason"]))
        return True
    for name in [o.Name for o in doc.Objects if o.Name not in before]:
        try:
            doc.removeObject(name)
        except Exception:
            pass
    pct = r.pct(err) if r is not None else None
    if r is not None and getattr(r.__dict__.get("_wait"), "stopped", False):
        _asked_plain.add(doc.Name)
        msg("%s: opened as an imported body, because building its features was stopped" % base)
    elif not quiet:             # quiet: the caller tries again against SolidWorks' own shape
        reason = mismatch_reason or ("rebuild stopped" if pct is None else "%s %% off" % pct)
        warn("%s: the feature tree did not rebuild to the file's shape (%s); "
             "opened as an imported body" % (base, reason))
    return False


def _hide_undisplayed(path, objects, base):
    """Hide the surface bodies SOLIDWORKS keeps hidden.

    A part stores its hidden bodies like the others, but its display mesh has no face on them.
    Trusted only when the bodies left over fill the box of that mesh, so an old mesh hides nothing."""
    sheets = [o for o in objects if not o.Shape.Solids]
    if not sheets or len(sheets) == len(objects):
        return []
    from .sw2fc.loader import display_mesh
    faces, box = display_mesh(path)
    if not faces:
        return []
    size = sum((box[i + 3] - box[i]) ** 2 for i in range(3)) ** 0.5
    near = 0.02 + 2e-4 * size

    def drawn(shape):
        around = App.BoundBox(shape.BoundBox)
        around.enlarge(near)
        for face in faces:
            step = max(1, len(face) // 3 // 8) * 3
            points = [App.Vector(*face[i:i + 3]) for i in range(0, len(face), step)]
            if (all(around.isInside(p) for p in points)
                    and all(Part.Vertex(p).distToShape(shape)[0] <= near for p in points)):
                return True
        return False

    if len(faces) == sum(len(o.Shape.Faces) for o in objects if o not in sheets):
        hidden = sheets                 # every face of the mesh is taken, also where a sheet lies on the solid
    else:
        hidden = [o for o in sheets if not drawn(o.Shape)]
    boxes = [o.Shape.optimalBoundingBox(False, False) for o in objects if o not in hidden]
    left = ([min(getattr(b, n) for b in boxes) for n in ("XMin", "YMin", "ZMin")]
            + [max(getattr(b, n) for b in boxes) for n in ("XMax", "YMax", "ZMax")])
    if not hidden or max(abs(a - b) for a, b in zip(left, box)) > 0.05 + 2e-3 * size:
        return []
    for o in hidden:
        o.Visibility = False
    msg("%s: %d surface bod%s hidden, as in the file" % (base, len(hidden), "y is" if len(hidden) == 1 else "ies are"))
    return hidden


def add_imported(doc, bodies, base):
    """Put closed solids in PartDesign bodies and keep open surfaces as Part features."""
    made = []
    for i, (label, shape, app) in enumerate(bodies, 1):
        open_shell = any(not shell.isClosed() for shell in shape.Shells)
        feat = doc.addObject("Part::Feature", "Imported%d" % i)
        from .djb_import import mark_incomplete
        mark_incomplete(feat, bodies)
        feat.Label = "Imported%d" % i
        feat.Shape = shape if open_shell else as_solid(shape)
        if open_shell or not feat.Shape.Solids:
            made.append((feat, feat, app))
            continue
        body = doc.addObject("PartDesign::Body", "Body")
        body.Label = base if len(bodies) == 1 else label
        mark_incomplete(body, bodies)
        body.BaseFeature = feat
        made.append((body, feat, app))
    doc.recompute()
    for body, feat, app in made:
        if App.GuiUp and body != feat:
            feat.ViewObject.Visibility = False
        apply_appearance(body, app)
    return [b for b, _f, _a in made]

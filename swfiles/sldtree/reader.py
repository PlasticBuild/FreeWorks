# SPDX-License-Identifier: LGPL-2.1-or-later
"""Standalone native-part feature-tree reader."""

from __future__ import annotations

import os
import re
from struct import error as StructError
from zlib import error as ZlibError

from .archive import read_names, read_scalars
from .blind_cut_suppression import annotate as annotate_blind_cut_suppression
from .body_operations import annotate_body_mirror, annotate_terminal_body_operation
from .composed_body import annotate_composed_body, decode_composed_body, has_composed_operations
from .container import find_stream, read_streams
from .extrude_draft import annotate as annotate_extrude_draft
from .config_sketches import annotate as annotate_config_sketches
from .config_sketches import annotate_legacy as annotate_legacy_config_sketches
from .config_sketches import annotate_legacy_features as annotate_legacy_config_features
from .features_2025 import annotate as annotate_features_2025
from .planes_2025 import face_sketches, fix_local_origins
from .frames import read_sketch_frames
from .held_records import with_held_records
from .keywords import read_history
from .native_kinds import to_english
from .ownership import AmbiguousOwnership, check_history, check_origins
from .later_mirrors import add_later_mirrors
from .legacy_markers import read_legacy_sketches
from .model import SketchRecord, error as diagnostic
from .normalize import build_tree
from .operations import read_operation_properties
from .raw_array_sketches import read_raw_array_sketches
from .selections import read_dressup_references
from .bodies_made import annotate_bodies_made, annotate_own_bodies
from .named_faces import annotate_named_faces
from .named_planes import annotate_named_planes
from .named_sketches import annotate_named_sketches
from .native_helix import annotate as annotate_helixes
from .native_thread import annotate as annotate_threads
from .stored_frames import annotate as annotate_stored_frames
from .open_faces import annotate_drafted_faces, annotate_open_faces
from .full_round import annotate_full_rounds
from .outside_edges import annotate as annotate_outside_edges
from .picked_areas import annotate_picked_areas
from .sketch_markers import read_marker_sketches
from .slot_bores import annotate_slot_bores
from .unused_segments import as_construction


MAX_FILE_SIZE = 512 * 1024 * 1024
_VERSION = re.compile(rb"\bswVersion=[\"'](\d+)[\"']")
_CONFIGURATION = re.compile(rb"\bswConfigurationId=[\"'](\d+)[\"']")


def _log(message: str) -> None:
    try:
        import FreeCAD
        FreeCAD.Console.PrintLog(f"sldtree: {message}\n")
    except Exception:
        pass


def _version(streams: dict[str, bytes]) -> int | None:
    manifest = find_stream(streams, "Features")
    if manifest is None:
        return None
    match = _VERSION.search(manifest[:65536])
    if match is None:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _resolved_features(streams: dict[str, bytes], configuration: int | None = None) -> tuple[str, bytes] | None:
    if configuration is not None:
        name = f"Contents/Config-{configuration}-ResolvedFeatures"
        return (name, streams[name]) if name in streams else None
    candidates = []
    manifest = find_stream(streams, "Features") or b""
    active = _CONFIGURATION.search(manifest[:65536])
    active_id = int(active.group(1)) if active is not None else 0
    for name, payload in streams.items():
        normalized = name.replace("\\", "/")
        if not normalized.endswith("ResolvedFeatures"):
            continue
        config = re.search(r"Config-(\d+)-ResolvedFeatures$", normalized)
        rank = 0 if config is not None and int(config.group(1)) == active_id else 1
        candidates.append((rank, name, payload))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, name, payload = candidates[0]
    return name, payload


def _body_version(streams):
    match = _VERSION.search(streams.get("swXmlContents/Features", b"")[:65536])
    return int(match[1]) if match else None


def decode_composed_body_streams(streams, *, allow_copy=False):
    """Qualify the measured active body history from expanded archive streams."""
    resolved = _resolved_features(streams)
    if resolved is None or resolved[0] != "Contents/Config-0-ResolvedFeatures":
        return None
    raw = read_history(streams, [])
    if not has_composed_operations(raw):
        return None
    payload = resolved[1]
    names = read_names(payload)
    scalars = read_scalars(payload, names)
    return decode_composed_body(raw, _body_version(streams), payload, names, scalars,
                                streams.get("Contents/CnfgObjs", b""), allow_copy=allow_copy)


def _segment_key(segment: dict) -> tuple:
    def canonical(value):
        if isinstance(value, dict):
            return tuple(sorted((key, canonical(item)) for key, item in value.items()
                                if key not in ("index", "native_id", "native_twins", "unused")))
        if isinstance(value, (list, tuple)):
            return tuple(canonical(item) for item in value)
        if isinstance(value, float):
            return 0.0 if abs(value) < 1.0e-12 else round(value, 12)
        return value
    return canonical(segment)


def _merge_sketches(*groups: list[SketchRecord]) -> list[SketchRecord]:
    """Coalesce independent marker families and deduplicate shared layouts."""

    merged: dict[int, SketchRecord] = {}
    for group_index, group in enumerate(groups):
        for source in group:
            target = merged.get(source.owner_offset)
            if target is None:
                target = SketchRecord(source.owner_offset, source.to_model)
                merged[source.owner_offset] = target
            seen = {_segment_key(segment): segment["index"] for segment in target.segments}
            index_map = {}
            slot_axes = {slot["axis"] for slot in source.slots}
            already_has_geometry = bool(target.segments)
            for point in source.points:
                item = dict(point)
                item["index"] = len(target.points)
                target.points.append(item)
            for segment in source.segments:
                if (group_index > 0 and already_has_geometry and (segment.get("construction") or segment.get("unused"))
                        and segment["index"] not in slot_axes):
                    continue
                key = _segment_key(segment)
                if key not in seen:
                    item = dict(segment)
                    item["index"] = len(target.segments)
                    target.segments.append(item)
                    seen[key] = item["index"]
                else:                                   # the same curve once more
                    twin = target.segments[seen[key]]
                    if segment.get("native_id"):        # keep its number too
                        twin.setdefault("native_twins", []).append(segment["native_id"])
                    if not segment.get("unused"):
                        twin.pop("unused", None)
                index_map[segment["index"]] = seen[key]
            for slot in source.slots:
                if all(i in index_map for i in slot["boundary"]):
                    rebound = {**slot, "boundary": [index_map[i] for i in slot["boundary"]],
                               "axis": index_map.get(slot["axis"])}
                    if rebound not in target.slots:
                        target.slots.append(rebound)
            for relation in source.relations:
                entities = []
                for entity in relation.get("entities", []):
                    if isinstance(entity, int) and entity not in index_map:
                        break
                    entities.append(index_map.get(entity, entity) if isinstance(entity, int) else entity)
                else:
                    item = dict(relation)
                    item["entities"] = entities
                    target.relations.append(item)
            target.dimensions.extend(source.dimensions)
            target.warnings.extend(source.warnings)
            target.corner_on_origin |= source.corner_on_origin
    for sketch in merged.values():
        as_construction(sketch.segments)
    return [merged[key] for key in sorted(merged)]


def _read(path: str, configuration: int | None = None) -> dict | None:
    source = os.fspath(path)
    size = os.path.getsize(source)
    if size <= 0 or size > MAX_FILE_SIZE:
        return None
    with open(source, "rb") as handle:
        data = handle.read(MAX_FILE_SIZE + 1)
    if len(data) != size:
        return None
    _, streams = read_streams(data)
    recipient_history = streams.get("Contents/Config-0-ResolvedFeatures", b"")
    if b"moFormToolInstance_c" in recipient_history:
        if configuration not in (None, 0):
            return None
        from hashlib import sha256
        from .. import native_forming_recipient

        tree = native_forming_recipient.tree(os.path.basename(source), native_forming_recipient.decode(streams))
        tree["forming_recipient_source_pin"] = sha256(data).hexdigest()
        return tree
    errors: list[dict] = []
    raw = read_history(streams, errors)
    claims = check_history(raw)
    if not raw:
        return None
    names = []
    scalars = []
    sketches = []
    raw_array_sketches = []
    frames = {}
    operations = {}
    dressups = {}
    version = _body_version(streams)
    resolved = _resolved_features(streams, configuration)
    held_names = []
    if resolved is not None:
        try:
            resolved, held_names = with_held_records(streams, resolved, raw)
            streams[resolved[0]] = resolved[1]
        except Exception as exc:            # without it those features have no records, as before
            _log(f"records of {os.path.basename(source)!r}: {type(exc).__name__}: {exc}")
    if resolved is None:
        errors.append(diagnostic("Contents", "no ResolvedFeatures stream is present"))
    else:
        stream_name, payload = resolved
        try:
            names = held_names or read_names(payload)
            to_english(raw, names, payload)
            if claims:
                check_origins(payload, names, claims)
            scalars = read_scalars(payload, names, sw_version=version)
            operation_errors = []
            operations = read_operation_properties(
                payload, names, operation_errors, sw_version=_version(streams)
            )
            add_later_mirrors(payload, names, raw, operations, scalars)
            axis_points = {point for operation in operations.values()
                           for point in operation.get("revolution_axis_points", ())}
            stock_axis_points = {point: coordinates for operation in operations.values()
                                 for point, coordinates in operation.get("stock_revolution_axis_points", {}).items()}
            raw_array_sketches = read_raw_array_sketches(payload, names, errors, scalars)
            decoded_ellipses = set()
            sketches = _merge_sketches(
                read_marker_sketches(payload, names, errors, axis_points=axis_points,
                                     stock_axis_points=stock_axis_points, decoded_ellipses=decoded_ellipses),
                read_legacy_sketches(payload, names, errors, feature_history=raw, decoded_ellipses=decoded_ellipses),
                raw_array_sketches,
            )
            frames = read_sketch_frames(payload, names, errors, version)
            if b"moBlend_c" in payload:
                from .loft_profiles import read_loft

                read_loft(payload, raw, names, scalars, sketches, frames, operations, release=version)
            errors.extend(operation_errors)
            dressups = read_dressup_references(
                streams, names, errors, resolved=resolved,
                kinds={item["name"]: item["kind"].lower() for item in raw if item.get("kind") in ("Fillet", "Chamfer")})
        except AmbiguousOwnership:
            raise
        except Exception as exc:
            errors.append(diagnostic(stream_name, f"native record decode stopped: {type(exc).__name__}: {exc}"))
    tree = build_tree(
        os.path.basename(source), raw, names, scalars, sketches, frames, operations, errors, dressups
    )
    # Normalization groups constant and variable fillets. Keep an explicit
    # veto until an editable radius law can be reconstructed and verified.
    if any(f.get("kind") == "VarFillet" and not f.get("suppressed") for f in raw):
        tree["unrepresented_variable_fillet"] = True
    annotate_blind_cut_suppression(tree, raw, streams, resolved, names, version)
    annotate_extrude_draft(tree, version)
    annotate_config_sketches(tree, streams, version)
    try:
        from . import configs_2025   # sw2025tree050-r49: 2025 configurations, global variables, equations
    except ImportError:
        configs_2025 = None
    if configs_2025 is not None:
        configs_2025.annotate(tree, streams, version)
    data = resolved[1] if resolved else b""
    for what, annotate, given in (("open faces", annotate_open_faces, (data, names, scalars)),
                                  ("drafted faces", annotate_drafted_faces, (names,)),
                                  ("full rounds", annotate_full_rounds, (data, names, scalars)),
                                  ("bodies made", annotate_bodies_made, (data, names)),
                                  ("mirror planes", annotate_named_planes, (data, names)),
                                  ("faces by their maker", annotate_named_faces, (data, names)),
                                  ("picked areas", annotate_picked_areas, (data, names)),
                                  ("outside edges", annotate_outside_edges, (data, names))):
        try:
            annotate(tree, *given)
        except Exception as exc:            # without one of them the old choice stays, never without the tree
            _log(f"{what} of {os.path.basename(source)!r}: {type(exc).__name__}: {exc}")
    annotate_legacy_config_sketches(tree, streams, version)
    annotate_legacy_config_features(tree, streams, version)
    annotate_features_2025(tree, raw, version)
    try:
        annotate_named_sketches(tree, data, names, raw)
    except Exception as exc:                # without it the profiles are guessed or missing, never without the tree
        _log(f"sketches named by lofts and sweeps of {os.path.basename(source)!r}: {type(exc).__name__}: {exc}")
    fix_local_origins(tree, version)
    face_sketches(tree, resolved[1] if resolved else None, names, version)
    if resolved:
        try:
            annotate_stored_frames(tree, resolved[1], names)
        except Exception as exc:            # without it a sketch stays where it was placed
            _log(f"places of sketches in {os.path.basename(source)!r}: {type(exc).__name__}: {exc}")
    try:
        annotate_helixes(tree, data, names, raw)
    except Exception as exc:                # without it such a sweep isn't rebuilt, never the tree
        _log(f"helixes of {os.path.basename(source)!r}: {type(exc).__name__}: {exc}")
    if version == 18000 and resolved:
        from .stored_relations import annotate as annotate_stored_relations
        annotate_stored_relations(tree, resolved[1], names)
    if version in (9000,17000) and resolved:
        from .configured_tube import annotate as annotate_configured_tube
        annotate_configured_tube(tree, resolved[1], names, scalars, version)
    if version in (9000, 17000) and resolved and resolved[0] == "Contents/Config-0-ResolvedFeatures":
        from .concentric_pads import annotate as annotate_concentric_pads
        annotate_concentric_pads(tree, resolved[1], names, scalars, streams.get("Contents/Config-0-Partition", b""), version)
        from .hex_standoff import annotate as annotate_hex_standoff
        annotate_hex_standoff(tree, resolved[1], names, scalars, version)
    if version in (11000, 17000) and resolved:
        from .equal_square import annotate as annotate_equal_square
        annotate_equal_square(tree, resolved[1], names, scalars, version)
    if version in (11000,17000) and resolved:
        from .camera_mount_profile import annotate as annotate_camera_mount
        annotate_camera_mount(tree, resolved[1], names, scalars)
        from .bearing_profile import annotate as annotate_bearing
        annotate_bearing(tree, resolved[1], names, scalars, version)
    if version == 17000 and resolved:
        from .named_rectangles import annotate as annotate_named_rectangles
        from .obround_drivers import annotate as annotate_obround_drivers
        from .obround_pocket_support import annotate as annotate_obround_pocket
        from .unconsumed_dimensions import annotate as annotate_unconsumed_dimensions
        from ..native_free_orientation_polyline import annotate_shared_joins

        annotate_named_rectangles(tree, resolved[1], names, scalars, streams.get("Contents/Config-0-Partition", b""))
        annotate_unconsumed_dimensions(tree, resolved[1], names, scalars)
        annotate_shared_joins(tree, streams)
        annotate_obround_drivers(tree, resolved[1], names, scalars, _segment_key)
        annotate_obround_pocket(tree, resolved[1], names, scalars, streams)
        if tree["features"] and tree["features"][-1].get("type") in ("LPattern", "MirrorPattern"):
            from .obround_pattern import annotate as annotate_obround_pattern
            annotate_obround_pattern(tree, resolved[1], names)
        if tree["features"] and tree["features"][-1].get("type") == "MirrorPattern":
            from .corner_pocket_mirror import annotate as annotate_corner_mirror
            annotate_corner_mirror(tree, resolved[1], names, scalars, streams.get("Contents/Config-0-Partition", b""))
            from .corner_pattern_mirror import annotate as annotate_pattern_mirror
            annotate_pattern_mirror(tree, resolved[1], names, scalars, streams.get("Contents/Config-0-Partition", b""))
        if tree["features"] and tree["features"][-1].get("type") == "LPattern":
            from ..native_corner_pattern_append import annotate as annotate_corner_pattern
            annotate_corner_pattern(tree, resolved[1], names, scalars, streams.get("Contents/Config-0-Partition", b""))
        grid = next((f for f in tree["features"] if f.get("type") == "LPattern"
                     and f.get("D2TotalInstances", 1) > 1), None)
        if grid is not None:
            from .corner_two_direction_pattern import annotate as annotate_corner_grid
            from ..native_counterbore_pmi import PMI
            partition = streams.get("Contents/Config-0-Partition", b"")
            pmi = streams.get(PMI, b"")
            annotate_corner_grid(tree, resolved[1], names, scalars, partition, pmi, streams.get("Contents/CMgr", b""))
            if grid.get("kind") == "LPattern":
                from .corner_two_direction_omissions import annotate as annotate_corner_omissions
                annotate_corner_omissions(tree, resolved[1], names, scalars, partition, pmi)
    if (version in (14000, 17000) and resolved and resolved[0] == "Contents/Config-0-ResolvedFeatures"
            and tree["features"] and tree["features"][-1].get("end") == "up_to_vertex"):
        from .vertex_termination import annotate as annotate_vertex
        annotate_vertex(tree, resolved[1], names, streams.get("Contents/Config-0-Partition", b""))
    if resolved is not None and any(feature.get("thin") for feature in tree["features"]):
        from .rounded_thin import annotate as annotate_rounded_thin

        annotate_rounded_thin(tree, streams, resolved, names, scalars)
    if resolved is not None and resolved[0] == "Contents/Config-42-ResolvedFeatures":
        from .shaft_dressup import annotate as annotate_shaft_dressup

        annotate_shaft_dressup(tree, streams, resolved, names)
    if resolved is not None and resolved[0] == "Contents/Config-54-ResolvedFeatures":
        from .yoke_slot import annotate as annotate_yoke_slot

        annotate_yoke_slot(tree, resolved[1], names, scalars)
    if version in (15000, 16000):
        from .compact_cylinder import annotate as annotate_compact_cylinder

        if annotate_compact_cylinder(tree, streams, resolved, names, scalars, version):
            tree["native_compact_cylinder_release"] = version
    history = resolved[1] if resolved else None
    from .body_combine import annotate as annotate_body_combine
    from .cylindrical_wrap import annotate as annotate_cylindrical_wrap
    from .linear_grid import annotate as annotate_linear_grid
    from .planar_split import annotate as annotate_planar_split

    if not annotate_planar_split(tree, raw, version, history, names, frames):
        return None
    if not annotate_body_combine(tree, raw, history, names, version):
        return None
    if history:
        try:
            annotate_own_bodies(tree, history, names)
        except Exception as exc:            # without it the Combine may lack a body, never the tree
            _log(f"own bodies of {os.path.basename(source)!r}: {type(exc).__name__}: {exc}")
    annotate_cylindrical_wrap(tree, raw, history, names, raw_array_sketches, version)
    annotate_linear_grid(tree, raw, history, names, version)
    config_objects = streams.get("Contents/CnfgObjs", b"")
    if has_composed_operations(raw):
        if resolved is None or resolved[0] != "Contents/Config-0-ResolvedFeatures":
            return None
        composed = decode_composed_body(raw, version, history, names, scalars, config_objects, allow_copy=True)
        if composed is None or not annotate_composed_body(tree, raw, composed):
            return None
    else:
        if not annotate_terminal_body_operation(tree, raw, history, names, scalars, version, config_objects):
            return None
        annotate_body_mirror(tree, raw, history, names, version)
        terminal = tree["features"][-1] if tree["features"] else {}
        if (terminal.get("kind") == "delete_patch" and resolved is not None
                and resolved[0] == "Contents/Config-0-ResolvedFeatures"):
            from .delete_patch_history import rollback_tip

            identifier = rollback_tip(streams.get("Contents/Config-0", b""),
                                      streams.get("Contents/CMgr", b""), terminal["delete_face_mode"])
            if identifier is not None:
                matches = [item["name"] for item in raw if item["source_id"] == identifier and not item["suppressed"]]
                if len(matches) != 1 or not any(item["name"] == matches[0] and item.get("kind") == "extrude"
                                                for item in tree["features"]):
                    return None
                tree["native_rollback_tip"] = matches[0]
    if resolved is not None:
        annotate_slot_bores(tree, resolved[1], names, scalars, raw_array_sketches)
        from .lateral_slot_bores import annotate_lateral_stack, is_lateral_stack
        from .selected_slot_bores import annotate_center_stack, annotate_selected_slot_bores, is_center_stack
        if is_lateral_stack(tree):
            if not annotate_lateral_stack(tree,resolved[1],names,scalars):
                return None
        elif is_center_stack(tree):
            if not annotate_center_stack(tree, resolved[1], names, scalars):
                return None
        else:
            annotate_selected_slot_bores(tree, resolved[1], names, scalars)
            from .counterbore_history import annotate_counterbore
            from .countersink_history import annotate_countersink

            if not annotate_counterbore(tree, resolved[1], names, scalars):
                annotate_countersink(tree, resolved[1], names, scalars)
    shells = [feature for feature in tree["features"] if feature.get("kind") == "shell"]
    if shells:
        from . import cylinder_shell

        try:
            cylinder_shell.annotate(tree, raw, streams, resolved, names, scalars, version)
        except (ValueError, KeyError, StructError, ZlibError) as exc:
            tree["errors"].append(diagnostic(shells[0]["name"], f"native Shell qualification declined: {exc}"))
    if resolved is not None and os.environ.get("FW_STORED_REF_PLANES", "1") != "0":
        from .ref_plane_records import annotate as annotate_ref_plane_records, annotate_mirror_planes

        annotate_ref_plane_records(tree, resolved[1], names)
        annotate_mirror_planes(tree, resolved[1], names)
    if resolved is not None and os.environ.get("FW_STORED_SKETCH_TURN", "1") != "0":
        from .sketch_half_turn import annotate as annotate_sketch_half_turn

        annotate_sketch_half_turn(tree, resolved[1], names)
    if resolved is not None:
        from . import stored_sketch_frames

        if stored_sketch_frames.enabled():
            stored_sketch_frames.annotate(tree, resolved[1], names)
        stored_sketch_frames.annotate_faces(tree, resolved[1], names)
        from . import composed_sketch_frames

        if composed_sketch_frames.enabled():
            composed_sketch_frames.annotate(tree, resolved[1], names)
        composed_sketch_frames.annotate_shift(tree, resolved[1], names)
        from . import stored_planes

        if stored_planes.enabled():
            stored_planes.annotate(tree, resolved[1], names)
        try:
            annotate_threads(tree, resolved[1], names, raw)     # they need the places of their planes
        except Exception as exc:            # without it a Thread is missing in the tree, never the tree itself
            _log(f"threads of {os.path.basename(source)!r}: {type(exc).__name__}: {exc}")
        if b"moThicken_c" in resolved[1]:
            tree["needs_surfaces"] = True       # a Thicken stands on a surface body, which isn't rebuilt
        from . import sketch_text

        sketch_text.annotate(tree, resolved[1], names)
    from . import sketch_dim_axes

    if sketch_dim_axes.enabled():
        sketch_dim_axes.annotate(tree)
    if resolved is not None:
        from . import mirror_part

        mirror_part.annotate(tree, resolved[1], source)
    if resolved is not None:
        try:                               # cvsketch r1: sketches made only of converted entities
            from . import converted_sketches

            converted_sketches.annotate(tree, resolved[1], names)
        except Exception:                  # r2 (review S2): a failure here leaves those sketches empty, never the tree
            pass
    from .open_profile_parent import annotate as annotate_open_profile_parent

    if version == 17000 and resolved:
        from . import pattern_rim
        pattern_rim.annotate(tree,resolved[1],names)
        from .. import annular_history
        annular_history.annotate(tree, streams)
        from . import converted_cap
        try:
            converted_cap.annotate(tree, resolved[1], names)
        except (KeyError, ValueError, IndexError, TypeError):
            pass
    annotate_open_profile_parent(tree)
    if version == 17000 and resolved and b"moCutThin_c" in resolved[1]:
        from .two_wall import annotate as annotate_two_wall
        annotate_two_wall(tree, raw, resolved[1], names, scalars, operations)
    if resolved:
        from . import stored_dims
        stored_dims.complete(tree, raw, resolved[1], names)
    return tree if tree["features"] else None


def _fillet_edges_on() -> bool:
    """filletedges r3: the file path goes into the tree only when FilletDecodedEdges is on."""
    try:
        from ..fwedges import enabled
        return enabled()
    except Exception:
        return False


def read_tree(path: str, *, configuration: int | None = None, ownership_issues=None) -> dict | None:
    """Read a FeatureManager tree from a .sldprt file's bytes alone.

    Bad and unsupported files return ``None``. Partially decoded files return a
    tree with an ``errors`` list. This function starts no processes, accesses no
    network, and writes no files.
    """

    try:
        tree = _read(path, configuration)
        if isinstance(tree, dict) and _fillet_edges_on():
            tree.setdefault("source_path", os.fspath(path))   # filletedges r1: stored faces for fwedges
        return tree
    except AmbiguousOwnership as exc:
        if ownership_issues is not None:
            ownership_issues.append(str(exc))
        _log(str(exc))
        return None
    except Exception as exc:
        _log(f"{os.fspath(path)!r}: {type(exc).__name__}: {exc}")
        return None


__all__ = ["read_tree"]

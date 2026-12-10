# SPDX-License-Identifier: LGPL-2.1-or-later
"""Public standalone Save As for the original and trimmed single-Revolution bearing."""
from hashlib import sha256
from math import degrees, isclose
from pathlib import PureWindowsPath
from xml.etree.ElementTree import fromstring

from .native_body_position import HISTORY, PARTITION, codecs, read_source, require
from .native_bearing_revolve_geometry import rewrite_partition
from .native_bearing_cap_attributes import supports_sector_angle
from .native_bearing_revolve_metadata import rewrite_metadata
from .native_grid_restored_rows import restored_display_rows
from .native_obround_origin_view import append_signature
from .native_pattern_mirror_save import _body_touched, _default_tree_rows, _origin_axis
from .native_revolve_archive import GRAPHICS_2024, without_graphics
from .native_revolution_angle_record import read_angle
from .native_ujoint_bundle import _model_state
from .part_save_version import format_from_streams
from .sldtree import read_tree

MARKER = "FreeWorksNativeBearingRevolution"
STATE = MARKER + "State"


def definition(tree):
    profile, turn = [f for f in tree["features"] if f.get("kind") != "plane"]
    axis = turn.get("revolution_axis", {})
    require(not tree["errors"] and profile.get("sketch",{}).get("native_bearing_profile") and
            turn.get("operation") == "join" and not turn["reverse"] and
            (axis.get("profile_id"),axis.get("entity_index")) == (24,1) and turn["parents"] == [profile["name"]],
            "Unrecognized bearing sketch, axis or Revolution")
    return degrees(turn["angle"])


def fingerprint(doc, body, expected=None):
    turn = body.Tip
    sketch = turn.Profile[0]
    require(turn.TypeId=="PartDesign::Revolution" and turn.Label=="Revolve2" and
            sketch.Label=="Sketch2" and turn.ReferenceAxis==(sketch,["Axis1"]) and
            sketch.FullyConstrained and not turn.Suppressed and not turn.Reversed and not turn.Midplane,
            "The original bearing feature, profile or selected construction axis changed")
    allowed = {body.Name:{"Shape"}, turn.Name:{"Angle","Shape","AddSubShape"}, sketch.Name:{"Shape"}}
    allowed.update((p.Name, {"Shape"}) for p in body.Group if p.TypeId=="PartDesign::Plane")
    def selected_axis(root):
        # FCStd restore re-evaluates the direction from Line3. Its stored length
        # can move by a few ULPs while the chosen sketch line is unchanged.
        vector = root.find(".//Property[@name='Axis']/PropertyVector")
        line = sketch.Geometry[1]
        length = (line.EndPoint - line.StartPoint).Length
        require(vector is not None and abs(float(vector.get("valueX"))-length)<1e-10 and
                all(abs(float(vector.get(field)))<1e-12 for field in ("valueY","valueZ")),
                "The Revolution direction differs from its original selected line")
        vector.set("valueX",format(length,".12g"))
    normalizers = {o.Name:_origin_axis for o in body.Origin.OriginFeatures if o.TypeId=="App::Line"}
    normalizers[turn.Name] = selected_axis
    normalizers[body.Name] = _body_touched
    omitted = (*_default_tree_rows(doc,body), *restored_display_rows(doc,body))
    options = dict(editable_properties=allowed, property_normalizers=normalizers, omitted_objects=omitted,
                   stable_body_link=True, stable_planar_attacher=True)
    return append_signature(doc,body,_model_state,options,expected)


def _close(a,b):
    return isclose(a,b,abs_tol=1e-10,rel_tol=0)


def rewrite(data, target_degrees, leaf):
    codec = codecs()[0]
    archive = codec["parse_archive"](data)
    streams = {key:value.expanded for key,value in archive.streams.items()}
    version = format_from_streams(streams)
    require(version in (11000,17000) and
            {k for k in streams if k.endswith(("-Partition","-ResolvedFeatures"))} == {HISTORY,PARTITION},
            "Expected a single native SOLIDWORKS 2018 or 2024 bearing configuration")
    index = fromstring(streams["swXmlContents/Features"])
    part, = index.findall("./{*}swHeader/{*}swFile")
    model, = index.findall("./{*}swModelList/{*}swModel")
    cfg, = index.findall("./{*}swConfigurationList/{*}swConfiguration")
    name = PureWindowsPath(part.get("swPath","")).name
    require(name.casefold()==leaf.casefold() and model.get("swName")==part.get("swPath") and
            cfg.get("swReference")==PureWindowsPath(name).stem and cfg.get("swID")=="0",
            "Keep the source bearing filename when saving this angle edit")
    owner = read_angle(streams[HISTORY],feature_id=75)
    previous = degrees(owner.radians)
    if _close(previous,360):
        from .native_bearing_full_parameter import _require_profile, parameter_views_and_profile
        from .native_bearing_full_rollback import verify_full_rollback
        from .native_bearing_full_selection import rewrite_face_selection
        from .native_bearing_restored_lineage import restored_walls
        from .native_bearing_sector_topology import make_sector
        lineage = restored_walls(streams[HISTORY], streams.get("Contents/DisplayLists"), owner,
                                 partition=streams[PARTITION])
        mark = lineage.mark if lineage is not None else None
        if target_degrees == previous:
            _require_profile(streams[HISTORY], version)
            verify_full_rollback(streams[PARTITION], expected_current=mark)
            return data
        changes, profile = parameter_views_and_profile(streams, target_degrees)
        changes[HISTORY] = rewrite_face_selection(streams[HISTORY], changes[HISTORY], version, target_degrees,
                                                  restored=lineage)
        geometry = make_sector(streams[PARTITION], target_degrees, profile, expected_current=mark)
    elif target_degrees == 360:
        from .native_bearing_complete_metadata import complete_records
        from .native_bearing_complete_turn import complete_primary
        from .native_bearing_complete_rollback import close_journal
        primary, indices, handles, mark = complete_primary(streams[PARTITION], previous)
        changes = complete_records(streams, mark, handles)
        geometry = close_journal(streams[PARTITION], primary, indices)
    else:
        changes = rewrite_metadata(streams, target_degrees)
        # Use the actual stored D1 for material as well as drafting, including
        # unchanged native values that round-trip through the degree property.
        updated = read_angle(changes.get(HISTORY, streams[HISTORY]), feature_id=owner.feature_id)
        physical_target = previous if updated.radians == owner.radians else target_degrees
        geometry = rewrite_partition(streams[PARTITION], previous, physical_target)
    if geometry != streams[PARTITION]:
        changes[PARTITION] = geometry
    if not changes:
        return data
    graphics = {k.replace("17000",str(version)) for k in GRAPHICS_2024}
    present = graphics.intersection(streams)
    require(not present or present==graphics, "Unrecognized bearing display stream inventory")
    result = codec["rewrite_archive"](archive,changes,relocate=True)
    if present:
        result,_ = without_graphics(codec,codec["parse_archive"](result),present)
    return result


def remember(doc, body, source, tree):
    try:
        angle = definition(tree)
        require((supports_sector_angle(angle) or _close(angle,360)) and _close(body.Tip.Angle.Value,angle),
                "Unqualified bearing sweep angle")
        raw = read_source(source)
        require(rewrite(raw,angle,PureWindowsPath(source).name)==raw, "Bearing source disagrees with the edit tree")
        digest = fingerprint(doc,body)
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError, RuntimeError):
        return
    doc.Meta = {**doc.Meta,MARKER:sha256(raw).hexdigest(),STATE:digest}


def write(doc, body, source, target, version, same_solid):
    raw = read_source(source)
    from .part_save_version import read_format
    require(version==read_format(source) and sha256(raw).hexdigest()==doc.Meta[MARKER],
            "Reopen the original bearing and keep its source year")
    expected = doc.Meta[STATE]
    require(fingerprint(doc,body,expected)==expected,
            "Only the original bearing Revolution angle can be written for this part")
    angle = body.Tip.Angle.Value
    data = rewrite(raw,angle,target.name)
    with target.open("xb") as stream:
        stream.write(data)
    require(_close(definition(read_tree(str(target))),angle) and same_solid(body,target),
            "The saved bearing feature tree or exact solid disagrees with the edit")
    return sha256(data).hexdigest()


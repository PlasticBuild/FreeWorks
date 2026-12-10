# SPDX-License-Identifier: LGPL-2.1-or-later
"""Identify the original face-mounted Pocket and protect unrelated saved properties."""
from hashlib import sha256
from math import dist, isclose
from pathlib import Path

from .native_body_position import require
from .native_grid_restored_rows import restored_display_rows
from .native_obround_author_profile import Profile
from .native_obround_bore_save import bore_properties, definition as parent_definition, live_bore
from .native_obround_pocket_profile import PocketProfile, measure, stack
from .native_pattern_mirror_save import _body_touched, _default_tree_rows, _origin_axis
from .native_ujoint_bundle import _model_state


MARKER = "FreeWorksNativeObroundPocket"
STATE = MARKER + "State"


def definition(tree, *, expected_span_mm=None):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    require(not tree.get("errors") and [f.get("type") for f in features] ==
            ["ProfileFeature", "Extrusion", "ProfileFeature", "Cut"],
            "Expected the original obround Pad followed by one round blind Pocket")
    stock, pad, profile, cut = features
    base_name, pad_name, hole_name, bore, height = parent_definition({**tree, "features": features[:2]},
                                                                   expected_span_mm=expected_span_mm)
    sketch = stock["sketch"]
    drivers = {kind: name for name, kind, _, _ in sketch["native_obround_drivers"]}
    through, = [g for g in sketch["segments"] if g.get("full_circle")]
    parent = Profile(base_name, pad_name, drivers["Radius"], hole_name, drivers["Distance"],
                     tuple(through["center"][:2]), bore*1000, height*1000)
    child = profile["sketch"]
    require(child.get("native_pad_top_support") == pad_name and profile["parents"] == [pad_name]
            and cut["parents"] == [profile["name"]] and not profile.get("suppressed") and not cut.get("suppressed")
            and cut.get("operation") == "cut" and cut.get("end") == "blind" and 0 < cut["depth"] < parent.depth_mm
            and not any(cut.get(key) for key in ("reverse","both_directions","draft","thin","second_end","start")),
            "The circular Pocket lost its supporting face or its blind termination")
    dim_name, slot, kind, diameter = child["native_circle_drivers"][0]
    require(len(child["native_circle_drivers"]) == len(child["segments"]) == len(child["dimensions"]) == 1
            and kind == "Diameter" and slot == 0 and child["dimensions"][0].get("driving")
            and child["dimensions"][0]["name"] == dim_name + "@" + profile["name"],
            "The attached sketch lost its original driving diameter")
    circle = child["segments"][0]
    depths = cut["dimensions"]
    require(circle.get("full_circle") and len(depths) == 1 and depths[0]["name"] == "D1@" + cut["name"]
            and isclose(depths[0]["system_value"]*1000, cut["depth"], abs_tol=1e-8, rel_tol=0),
            "The Pocket floor and its driving dimension disagree")
    return parent, PocketProfile(profile["name"], cut["name"], dim_name, tuple(circle["center"][:2]),
                                 diameter, cut["depth"], pad_name)


def equivalent(actual, expected):
    return ((actual.sketch_name, actual.pocket_name, actual.diameter_name) ==
            (expected.sketch_name, expected.pocket_name, expected.diameter_name)
            and dist(actual.center_xy_mm, expected.center_xy_mm) < 1e-7
            and abs(actual.diameter_mm-expected.diameter_mm) < 1e-7
            and abs(actual.depth_mm-expected.depth_mm) < 1e-7)


def fingerprint(doc, body, *, original_height=None, bore_name=None, legacy_circle=None, following=()):
    child = measure(body, following=following)
    base, pad, sketch, pocket = stack(body)[:4]

    def circle_properties(root):
        circles = root.findall(".//Property[@name='Geometry']/GeometryList/Geometry/Circle")
        constraints = root.findall(".//Property[@name='Constraints']/ConstraintList/Constrain")
        require(len(circles) == len(constraints) == 1 and constraints[0].get("Type") == "18"
                and constraints[0].get("IsDriving") == "1" and constraints[0].get("First") == "0",
                "The Pocket sketch diameter no longer drives its original circle")
        for key in ("CenterX","CenterY","Radius"):
            require(key in circles[0].attrib, "The saved Pocket sketch lost its circle")
            circles[0].set(key, "editable")
        constraints[0].set("Value","editable")
        if original_height is not None:
            frame = root.find(".//Property[@name='Placement']/PropertyPlacement")
            require(frame is not None and abs(float(frame.get("Pz"))-pad.Length.Value) < 1e-7,
                    "The face-mounted sketch no longer follows the original Pad top")
            frame.set("Pz",format(original_height,".16f"))

    allow = {body.Name: {"Shape"}, base.Name: {"Shape"}, pad.Name: {"Shape", "AddSubShape"},
             sketch.Name: {"Shape"}, pocket.Name: {"Shape", "AddSubShape", "Length"}}
    allow.update({o.Name: {"Shape"} for o in body.Group if o.TypeId == "PartDesign::Plane"})
    normalize = {o.Name: _origin_axis for o in body.Origin.OriginFeatures if o.TypeId == "App::Line"}
    normalize.update({body.Name: _body_touched, sketch.Name: circle_properties})
    if bore_name is not None:
        index,slot,_,_ = live_bore(base,bore_name)
        def original_bore(root):
            bore_properties(root,bore_name,index,slot,
                            legacy_center=legacy_circle["center"][:2] if legacy_circle else None,
                            legacy_radius=legacy_circle["radius"] if legacy_circle else None)
        normalize[base.Name] = original_bore
    if original_height is not None:
        def original_pad_height(root):
            length = root.find(".//Property[@name='Length']/Float")
            require(length is not None and abs(float(length.get("value"))-pad.Length.Value) < 1e-7,
                    "The saved stock Pad has an inconsistent length")
            length.set("value",format(original_height,".16f"))
        normalize[pad.Name] = original_pad_height
    if following:
        from .native_obround_pocket_profile import project_appended
        project_appended(normalize,body,pocket,following)
    omit = (*_default_tree_rows(doc, body), *restored_display_rows(doc, body), *(o.Name for o in following))
    prefix = "C2:" if bore_name is not None and legacy_circle is None else "C1:"
    from .native_obround_origin_view import append_signature
    options = dict(editable_properties=allow, omitted_objects=omit, property_normalizers=normalize,
                   stable_body_link=True, stable_planar_attacher=True)
    original = doc.Meta.get(STATE, "") if following else ""
    signature = append_signature(doc, body, _model_state, options,
                                 original[len(prefix):] if original.startswith(prefix) else None)
    return prefix + signature, child


def remember(doc, body, path, tree):
    try:
        parent, native = definition(tree)
        state, live = fingerprint(doc, body,bore_name=parent.bore)
        _,_,diameter,xy = live_bore(stack(body)[0],parent.bore)
        require(stack(body)[0].Label == parent.sketch and stack(body)[1].Label == parent.pad
                and abs(diameter-parent.diameter_mm)<1e-7 and dist(xy,parent.center_mm)<1e-7
                and equivalent(native, live), "The rebuilt Pocket differs from its native feature")
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        return
    doc.Meta = {**doc.Meta, MARKER: sha256(Path(path).read_bytes()).hexdigest(), STATE: state}


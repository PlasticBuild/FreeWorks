# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the qualified U-Joint and its dependencies as a portable native bundle."""

from hashlib import sha256
from io import BytesIO
from itertools import combinations
from json import dumps, loads
from math import isclose
from pathlib import Path
from xml.etree.ElementTree import fromstring, tostring
from zipfile import ZipFile


MARKER = "FreeWorksNativeUJointBundle"


def _digest(data):
    return sha256(data).hexdigest()


def _sources(source):
    from .native_ujoint_paths import CHILD, PARTS, TOP

    if source.name != TOP:
        raise ValueError(f"Keep the native assembly filename {TOP}.")
    paths = {name: source.with_name(name) for name in (TOP, CHILD, *PARTS)}
    if not all(path.is_file() and not path.is_symlink() for path in paths.values()):
        raise ValueError("The portable assembly needs all ten original sibling CAD files.")
    return {name: path.read_bytes() for name, path in paths.items()}


def _model_properties(data, ignored, stable_refs=None, *, restored_grid=False, restored_attacher=False,
                      restored_view_scale=False, outline_dimensions=None, normalize_properties=None):
    root = fromstring(data)
    if outline_dimensions is not None:
        from .native_linear_grid_plate import normalize_outline

        normalize_outline(root, outline_dimensions)
    if normalize_properties is not None:
        normalize_properties(root)
    temporary = (prop for prop in root.iter("_Property") if prop.get("name") in ignored
                 or (restored_grid and prop.get("name") == "_Body"))
    for prop in (*root.iter("Property"), *temporary):
        property_name = prop.get("name")
        if property_name in ignored:
            prop[:] = []
        element = stable_refs.get(property_name) if stable_refs else None
        if element:
            for path, index in (("XLink/Sub", "value"), ("XLinkSubList/XLink", "sub")):
                for link in prop.findall(path):
                    name, shadow = link.get(index, ""), link.get("shadow", "")
                    if name.startswith(element) and name[len(element):].isdigit() and shadow.endswith("." + name):
                        link.set(index, element)
                        link.set("shadow", shadow[:-(len(name) + 1)])
        status = int(prop.get("status", "0")) & ~1  # FreeCAD's recompute-touched bit
        if restored_view_scale and property_name == "Scale" and status == 0:
            # FCStd restore clears the imported TechDraw property's read-only bit.
            # ScaleType is fingerprinted separately.
            status = 4
        if restored_attacher and property_name == "AttacherEngine":
            # FreeCAD restores planar sketches and datums from Engine 3D to
            # Engine Plane. Keep their support, mode and Placement checks.
            index = prop.find("Integer")
            if index is not None and index.get("value") == "1":
                index.set("value", "0")
        if status:
            prop.set("status", str(status))
        else:
            prop.attrib.pop("status", None)
    for placement in root.iter("PropertyPlacement"):
        quaternion = [f"Q{index}" for index in range(4)]
        if not all(field in placement.attrib for field in quaternion):
            continue
        # The serialized angle and axis duplicate the quaternion. Recomputing
        # equivalent frames can change both by a few floating point ULPs.
        for field in ("A", "Ox", "Oy", "Oz"):
            placement.attrib.pop(field, None)
        values = [float(placement.get(field)) for field in quaternion]
        sign = -1 if next((value for value in reversed(values) if abs(value) > 1e-10), 1) < 0 else 1
        for field, value in zip(quaternion, values, strict=True):
            placement.set(field, str(round(sign * value, 9) or 0))
        for field in ("Px", "Py", "Pz"):
            placement.set(field, str(round(float(placement.get(field)), 9) or 0))
    return tostring(root)


def _model_state(doc, knob=None, arm=None, shaft=None, yoke=None, slot=None, *, stable_mate_names=False,
                 editable_properties=None, stable_subelements=None, omitted_objects=(), restored_grid=False,
                 restored_drawing_view=None, stock_outline=None, stable_object_order=False, property_normalizers=None,
                 stable_planar_attacher=False, stable_body_link=False,
                 _snapshot=None):
    """Fingerprint saved model properties, excluding ZIP container timestamps."""
    if stable_mate_names:
        from .native_assembly_mate_restore import matches_original_reference

    records = []
    editable_properties = editable_properties or {}
    if shaft is not None and any("Radius" in allowed for allowed in editable_properties.values()):
        from .native_assembly_mate_restore import is_derived_connector_for

        shaft_with_fillets = shaft
    else:
        shaft_with_fillets = None
    stable_subelements = stable_subelements or {}
    property_normalizers = property_normalizers or {}
    slot_body = slot[1][0] if slot is not None else None
    edited = tuple(body for body in (knob, arm, shaft, yoke, slot_body) if body is not None)
    for obj in doc.Objects:
        if obj.Name in omitted_objects:
            continue
        allowed = set(editable_properties.get(obj.Name, ()))
        stable_refs = dict(stable_subelements.get(obj.Name, {}))
        restored_attacher = (
            (restored_grid or stable_planar_attacher) and obj.TypeId in ("Sketcher::SketchObject", "PartDesign::Plane")
        )
        restored_view_scale = restored_drawing_view is not None and obj == restored_drawing_view
        outline_dimensions = stock_outline[1] if stock_outline is not None and obj == stock_outline[0] else None
        normalize_properties = property_normalizers.get(obj.Name)
        if knob is not None:
            if obj == knob.Tip:
                allowed.update(("Shape", "AddSubShape", "Angle"))
            if obj in (knob, knob.Tip.Profile[0]):
                allowed.add("Shape")
        if arm is not None:
            if obj == arm.Tip:
                allowed.update(("Shape", "AddSubShape"))
            if obj == arm.Tip.Profile[0]:
                allowed.update(("Shape", "Geometry", "Constraints"))
        if shaft is not None:
            if obj == shaft:
                allowed.add("Shape")
            elif obj == shaft.Tip:
                allowed.update(("Shape", "AddSubShape", "Size"))
        if yoke is not None:
            if obj in (yoke, yoke.Tip.Profile[0]):
                allowed.add("Shape")
            elif obj == yoke.Tip:
                allowed.update(("Shape", "AddSubShape"))
            elif obj == yoke.Tip.BaseFeature:
                allowed.update(("Shape", "AddSubShape", "Size"))
        if slot is not None:
            profile, downstream = slot
            if obj == profile:
                allowed.update(("Shape", "Geometry", "Constraints"))
            elif obj in downstream:
                allowed.update(("Shape", "AddSubShape"))
        if edited and hasattr(obj, "FwNativeMateId"):
            for side, ref in enumerate((obj.Reference1, obj.Reference2), 1):
                if (ref and getattr(ref[0], "LinkedObject", None) in edited
                        and not getattr(obj, f"Detach{side}")):
                    allowed.add(f"Placement{side}")
                    if (stable_mate_names and ref[0].LinkedObject == slot_body
                            and matches_original_reference(obj, ref)):
                        stable_refs[f"Reference{side}"] = "Face"
                elif shaft_with_fillets is not None and is_derived_connector_for(obj, ref, side, shaft_with_fillets):
                    allowed.add(f"Placement{side}")
        if _snapshot is None:
            payload = obj.dumpContent()
        else:
            payloads, fingerprints = _snapshot
            key = (obj.Name, frozenset(allowed), frozenset(stable_refs.items()))
            if normalize_properties is not None:
                key += (normalize_properties,)
            if key in fingerprints:
                records.append(fingerprints[key])
                continue
            if obj.Name not in payloads:
                payloads[obj.Name] = obj.dumpContent()
            payload = payloads[obj.Name]
        with ZipFile(BytesIO(payload)) as archive:
            # A Body caches the shape of its tip. The tip and all its features
            # are fingerprinted independently with their actual shape data.
            cache = f"{obj.Name}.Shape.bin" if obj.TypeId == "PartDesign::Body" and obj.Tip else None
            members = []
            for name in archive.namelist():
                # List properties such as LinearPattern.Spacings have a standalone member named for the property.
                if name == cache or name in allowed or any(name.startswith(f"{obj.Name}.{shape}.")
                                        for shape in allowed & {"Shape", "AddSubShape", "Geometry", "Constraints", "SavedGeometry"}):
                    continue
                if name.startswith(f"{obj.Name}.InternalShape.") and obj.TypeId == "Sketcher::SketchObject":
                    # FreeCAD 26.3 saves a sketch's InternalShape B-rep, rebuilt from its geometry (which stays
                    # fingerprinted in Persistence.xml); 1.1 left it empty
                    continue
                data = archive.read(name)
                if name == "Persistence.xml":
                    data = _model_properties(data, allowed, stable_refs, restored_grid=restored_grid or stable_body_link,
                                             restored_attacher=restored_attacher, restored_view_scale=restored_view_scale,
                                             outline_dimensions=outline_dimensions,
                                             normalize_properties=normalize_properties)
                members.append((name, _digest(data)))
            record = (obj.Name, obj.TypeId, members)
        if _snapshot is not None:
            fingerprints[key] = record
        records.append(record)
    if stable_object_order:
        records.sort(key=lambda record: record[0])
    return _digest(dumps(records).encode("utf-8"))


def _knob(doc, source):
    from .native_ujoint_paths import KNOB

    models = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body" and obj.Tip is not None
              and obj.Tip.TypeId == "PartDesign::Revolution"
              and Path(getattr(obj, "FwSourceFile", "")).resolve() == source.with_name(KNOB)]
    return models[0] if len(models) == 1 else None


def _arm(doc, source):
    from . import native_ujoint_arm
    from .native_ujoint_paths import ARM

    models = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"
              and Path(getattr(obj, "FwSourceFile", "")).resolve() == source.with_name(ARM)]
    if len(models) != 1:
        return None, None
    body = models[0]
    try:
        _, diameter = native_ujoint_arm.live_driver(body)
    except (AttributeError, ValueError):
        return None, None
    return body, diameter


def _shaft(doc, source):
    from . import native_ujoint_shaft
    from .native_ujoint_paths import SHAFT

    models = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"
              and Path(getattr(obj, "FwSourceFile", "")).resolve() == source.with_name(SHAFT)]
    if len(models) != 1:
        return None, None
    body = models[0]
    try:
        size = native_ujoint_shaft.live_size(body)
    except (AttributeError, ValueError):
        return None, None
    return body, size


def _yoke_states(doc, source):
    from . import native_ujoint_female_yoke as female, native_ujoint_yoke as male

    for leaf, codec in (("Yoke_male.sldprt", male), ("Yoke_female.sldprt", female)):
        bodies = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"
                  and Path(getattr(obj, "FwSourceFile", "")).resolve() == source.with_name(leaf)]
        if len(bodies) != 1:
            continue
        body = bodies[0]
        try:
            if codec is male:
                shape_properties = {"yoke": body}
                drivers = {"setback": {"size": male.live_chamfer(body).Size.Value, "constraints": None}}
            else:
                profile, downstream, _ = female._live_slot(body, allow_width=True)
                shape_properties = {"slot": (profile, downstream)}
                centerline = round(profile.Geometry[3].EndPoint.y, 8)
                drivers = {
                    name: {"size": profile.getDatum(name).Value,
                           "constraints": {"constraints": female._constraint_state(profile, name),
                                           "centreline_mm": centerline}}
                    for name in ("D1", "D2")
                }
        except (AttributeError, KeyError, ValueError):
            continue
        yield leaf, codec, body, drivers, shape_properties


def _yoke_options(driver):
    return {} if driver == "setback" else {"dimension": driver}


def _bundle_model(doc, masks, *, snapshot=None):
    properties = {key: value for mask in masks for key, value in mask.items()}
    return _model_state(doc, **properties, stable_mate_names="slot" in properties, _snapshot=snapshot)


def remember(doc, path):
    """Pin the exact source bundle and live model returned by the importer."""
    from .native_ujoint_paths import ARM, KNOB, SHAFT, TOP

    source = Path(path).resolve()
    if source.name != TOP:
        return
    originals = _sources(source)
    pins = {name: _digest(data) for name, data in originals.items()}
    # Save As verifies the exact subset of edited parts. Reuse the same
    # serialized properties across masks while the imported model is unchanged.
    snapshot = ({}, {})
    masks = {}
    stamp = {"source": pins, "model": _model_state(doc, _snapshot=snapshot)}
    knob = _knob(doc, source)
    if knob is not None:
        from . import native_ujoint_knob

        try:
            angle = native_ujoint_knob.inspect(originals[KNOB])
        except ValueError:
            angle = None
        if angle is not None and isclose(angle, knob.Tip.Angle.Value, rel_tol=0, abs_tol=1e-8):
            stamp["knob_angle"] = angle
            masks[KNOB] = {"knob": knob}
            stamp["knob_model"] = _bundle_model(doc, (masks[KNOB],), snapshot=snapshot)
    arm, diameter = _arm(doc, source)
    if arm is not None:
        from . import native_ujoint_arm

        try:
            original = native_ujoint_arm.inspect(originals[ARM])
        except ValueError:
            original = None
        if original is not None and isclose(original, diameter, rel_tol=0, abs_tol=1e-8):
            stamp["arm_diameter"] = diameter
            masks[ARM] = {"arm": arm}
            stamp["arm_model"] = _bundle_model(doc, (masks[ARM],), snapshot=snapshot)
    shaft, size = _shaft(doc, source)
    if shaft is not None:
        from . import native_ujoint_shaft

        try:
            original = native_ujoint_shaft.inspect(originals[SHAFT])
        except ValueError:
            original = None
        if original is not None and isclose(original, size, rel_tol=0, abs_tol=1e-8):
            stamp["shaft_size"] = size
            masks[SHAFT] = {"shaft": shaft}
            try:
                radii = native_ujoint_shaft.inspect_radii(originals[SHAFT])
                rounds = native_ujoint_shaft._live_rounds(shaft)
                if all(isclose(radius, obj.Radius.Value, rel_tol=0, abs_tol=1e-8)
                       for radius, obj in zip(radii, rounds, strict=True)):
                    stamp["shaft_radii"] = radii
                    masks[SHAFT]["editable_properties"] = native_ujoint_shaft._fillet_properties(shaft, rounds)
            except (AttributeError, KeyError, ValueError):
                pass
            stamp["shaft_model"] = _bundle_model(doc, (masks[SHAFT],), snapshot=snapshot)
    yokes = {}
    for leaf, codec, _, live, shape_properties in _yoke_states(doc, source):
        drivers = {}
        for name, record in live.items():
            try:
                original = codec.inspect(originals[leaf], **_yoke_options(name))
            except (AttributeError, KeyError, ValueError):
                continue
            if isclose(original, record["size"], rel_tol=0, abs_tol=1e-8):
                drivers[name] = record
        if drivers:
            masks[leaf] = shape_properties
            stable_mate_names = "slot" in shape_properties
            yokes[leaf] = {"drivers": drivers, "stable_mate_names": stable_mate_names,
                          "model": _bundle_model(doc, (shape_properties,), snapshot=snapshot)}
    if yokes:
        stamp["yokes"] = yokes
    stamp["combined_models"] = {
        ",".join(names): _bundle_model(doc, (masks[name] for name in names), snapshot=snapshot)
        for count in range(2, len(masks) + 1)
        for names in combinations(sorted(masks), count)
    }
    doc.Meta = {**dict(doc.Meta), MARKER: dumps(stamp, sort_keys=True)}


def _changed_drivers(doc, source, stamp):
    from . import native_ujoint_arm, native_ujoint_knob, native_ujoint_shaft
    from .native_ujoint_paths import ARM, KNOB, SHAFT

    knob = _knob(doc, source)
    arm, diameter = _arm(doc, source)
    shaft, size = _shaft(doc, source)
    angle = knob.Tip.Angle.Value if knob is not None else None
    for leaf, body, value, driver, dimension, codec in (
        (KNOB, knob, angle, "knob", "knob_angle", native_ujoint_knob),
        (ARM, arm, diameter, "arm", "arm_diameter", native_ujoint_arm),
    ):
        model = stamp.get(driver + "_model")
        if body is not None and model and not isclose(value, stamp[dimension], rel_tol=0, abs_tol=1e-8):
            yield leaf, body, value, codec, {}, {driver: body}, model

    if shaft is not None and (model := stamp.get("shaft_model")):
        mask = {"shaft": shaft}
        options = {}
        changed = not isclose(size, stamp["shaft_size"], rel_tol=0, abs_tol=1e-8)
        if "shaft_radii" in stamp:
            rounds = native_ujoint_shaft._live_rounds(shaft)
            radii = tuple(obj.Radius.Value for obj in rounds)
            changed |= any(not isclose(value, original, rel_tol=0, abs_tol=1e-8)
                           for value, original in zip(radii, stamp["shaft_radii"], strict=True))
            mask["editable_properties"] = native_ujoint_shaft._fillet_properties(shaft, rounds)
            options["radii_mm"] = radii
        if changed:
            yield SHAFT, shaft, size, native_ujoint_shaft, options, mask, model

    for leaf, codec, body, live, mask in _yoke_states(doc, source):
        original = stamp.get("yokes", {}).get(leaf)
        if original is None:
            continue
        drivers = original.get("drivers")
        if drivers is None:
            # Preserve FCStd files saved with the original single-driver snapshot.
            name = "D1" if "D1" in live else "setback"
            drivers = {name: {"size": original["size"], "constraints": original["constraints"]}}
        changed = [name for name, record in drivers.items() if name in live
                   and not isclose(live[name]["size"], record["size"], rel_tol=0, abs_tol=1e-8)]
        if len(changed) != 1:
            continue
        name, = changed
        if live[name]["constraints"] == drivers[name]["constraints"]:
            yield leaf, body, live[name]["size"], codec, _yoke_options(name), mask, original["model"]


def stage(doc, folder, target, same_solid):
    """Compose the native siblings in the Save As staging directory."""
    from . import native_ujoint_shaft
    from .native_ujoint_paths import CHILD, SHAFT, TOP, relocate

    source = Path(doc.Meta["FreeWorksSource"]).resolve()
    if target.name != source.name or target.resolve().parent == source.parent:
        raise ValueError(f"Save the native assembly as {source.name} in another folder.")
    stamp = loads(doc.Meta[MARKER])
    originals = _sources(source)
    if {name: _digest(data) for name, data in originals.items()} != stamp["source"]:
        raise ValueError("A native source file changed after Open. Reopen the assembly before saving.")
    output = {**originals}
    edited = {}
    if _model_state(doc) != stamp["model"]:
        changes = list(_changed_drivers(doc, source, stamp))
        masks = [change[-2] for change in changes]
        if len(changes) == 1:
            expected = changes[0][-1]
            yoke = stamp.get("yokes", {}).get(changes[0][0], {})
            live = (_model_state(doc, **masks[0]) if "slot" in masks[0] and not yoke.get("stable_mate_names", False)
                    else _bundle_model(doc, masks))
        else:
            expected = stamp.get("combined_models", {}).get(",".join(sorted(change[0] for change in changes)))
            live = _bundle_model(doc, masks) if expected is not None else None
        if expected is None or live != expected:
            if Path(doc.FileName).suffix.casefold() == ".fcstd":
                from .native_ujoint_checkpoint import validate

                validate(doc, source, folder, changes)
            elif len(changes) > 1 and "combined_models" not in stamp:
                raise ValueError("To save several linked part edits together, reopen the original native assembly first.")
            else:
                raise ValueError("This native assembly supports only the qualified crank-knob angle, crank-arm bore, "
                                 "crankshaft dress-up and original yoke dimension edits.")
        for leaf, body, value, codec, options, _, _ in changes:
            output[leaf] = codec.rewrite(originals[leaf], value, **options)
            edited[leaf] = body
    for name in (TOP, CHILD):
        output[name] = relocate(originals[name], name)
        if relocate(output[name], name) != output[name]:
            raise ValueError(f"The relocated native paths in {name} do not pass readback.")
    for name, data in output.items():
        (folder / name).write_bytes(data)
    for name, body in edited.items():
        if name == "Yoke_male.sldprt":
            from .native_ujoint_yoke import verify_solid as verify
        elif name == "Yoke_female.sldprt":
            from .native_ujoint_female_yoke import verify_solid as verify
        else:
            verify = native_ujoint_shaft.verify_solid if name == SHAFT else same_solid
        if not verify(body, folder / name):
            raise ValueError(f"The written native {name} does not match the edited FreeCAD solid.")
    if _sources(source) != originals:
        raise ValueError("A native source file changed while composing Save As.")

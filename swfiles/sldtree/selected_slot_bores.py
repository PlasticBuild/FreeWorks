"""Recognize the controlled concentric slot and its selected blind-boss histories."""

from math import cos, dist, isclose, pi, sin
from struct import pack

from .center_contours import blind_depth, center_depth_offsets, read_center_contours, read_center_radius
from .selected_contour_records import explicit_outside, two_boss_contours


_NAMES = ("D1", "D2", "BoreRadius", "BoreCenterOffset", "BoreCenterAngle", "TrialInnerRadius")
_CENTER = "CenterBossRadius"


def _close(value, expected):
    return isclose(value, expected, rel_tol=0, abs_tol=1e-8)


def _second_blind_depth(payload, names, scalars):
    label = "Boss-Extrude2".encode("utf-16-le")
    marker = b"\xff\xff\x01\x00\x07\x00moICE_c\x04\x80\xff\xfe\xff" + bytes((len(label)//2,)) + label
    if payload.count(marker) != 1:
        return None
    start = payload.index(marker)
    dimensions = [item for item in scalars if item.object_id == 46 and start < item.offset < len(payload)-600]
    if len(dimensions) != 1:
        return None
    dimension = dimensions[0]
    if not any(name.offset == dimension.name_offset and name.value == "D1" for name in names):
        return None
    depth = dimension.value
    length = pack("<d", depth)
    positive_repeats = length + pack("<4I",8,16,1,1) + length
    end_records = payload[dimension.offset:]
    if depth <= 0 or end_records.count(positive_repeats) != 1 or end_records.count(pack("<d", -depth)) != 2:
        return None
    return depth * 1000


def _measure(sketch, center_radius=None):
    sketch_data = sketch.get("sketch") or {}
    slots = sketch_data.get("slots", ())
    if (sketch.get("type") != "ProfileFeature" or sketch.get("parents") != ["Front Plane"] or sketch.get("suppressed")
            or len(slots) != 1 or not slots[0].get("origin_midpoint")):
        return
    dimensions = {item["name"]: item["system_value"] for item in sketch.get("dimensions", ())}
    expected_names = _NAMES if center_radius is None else (*_NAMES, _CENTER)
    if set(dimensions) != {label + "@Sketch1" for label in expected_names}:
        return
    values = {key: dimensions[key + "@Sketch1"] * (1 if key == "BoreCenterAngle" else 1000) for key in expected_names}
    width, span, bore, offset, angle, inner = (values[key] for key in _NAMES)
    slot_dimensions = slots[0]["dimensions"]
    if (not _close(slot_dimensions.get("diameter", {}).get("system_value", 0) * 1000, width)
            or not _close(slot_dimensions.get("span", {}).get("system_value", 0) * 1000, span)
            or not 0 < angle < pi/2 or not 0 < inner < bore or not 0 < offset + bore < width/2):
        return
    x, y = span/2 + offset*cos(angle), offset*sin(angle)
    if not 0 < bore < min(x, y):
        return
    rings = [seg for seg in sketch_data.get("segments", ()) if seg.get("full_circle") and not seg["construction"]]
    centers = ((x,y,0), (x,-y,0), (-x,y,0), (-x,-y,0))
    if center_radius is not None:
        if (not _close(values[_CENTER], center_radius) or not 0 < center_radius < width/2 or
                dist((x, y), (0, 0)) <= center_radius + bore):
            return
        disks = [seg for seg in rings if dist(seg["center"], (0,0,0)) < 1e-8 and _close(seg["radius"], center_radius)]
        if len(disks) != 1:
            return
        rings.remove(disks[0])
    if len(rings) != 8 or any(sum(dist(seg["center"], center) < 1e-8 and _close(seg["radius"], radius)
                                   for seg in rings) != 1 for center in centers for radius in (bore,inner)):
        return
    return values


def _join_boss(boss):
    return (boss.get("kind") == "extrude" and boss.get("operation") == "join" and
            not (boss.get("reverse") or boss.get("both_directions") or boss.get("suppressed")))


def _apply_depth(boss, depth):
    boss.update(end="blind", depth=depth,
                dimensions=[dict(name=f"D1@{boss['name']}", system_value=depth/1000, type=2)])


def annotate_selected_slot_bores(tree, payload, native_names, native_scalars):
    if payload.count(b"moContourChooser_c") != 1:
        return
    modeling = [item for item in tree["features"] if item.get("kind") != "plane"]
    names = [item["name"] for item in modeling]
    alias = None
    if names == ["Sketch1", "Boss-Extrude1", "Boss-Extrude2", "Sketch1<3>"]:
        alias = modeling.pop()
    elif names != ["Sketch1", "Boss-Extrude1"]:
        return
    try:
        if alias is None:
            explicit_outside(payload)
        else:
            two_boss_contours(payload)
    except ValueError:
        return
    sketch, *bosses = modeling
    values = _measure(sketch)
    if values is None:
        return
    for boss in bosses:
        if not _join_boss(boss) or "Sketch1" not in boss.get("parents", ()):
            return
    first = bosses[0]
    if first.get("end") != "blind" or not 0 < first.get("depth", 0):
        return
    if alias is not None:
        if alias.get("type") != "ProfileFeature" or alias.get("sketch") or alias.get("suppressed"):
            return
        second = bosses[1]
        depth = _second_blind_depth(payload,native_names,native_scalars)
        if depth is None or depth >= first["depth"]:
            return
        _apply_depth(second, depth)
        tree["features"].remove(alias)
    sketch["sketch"]["slot_bores"] = values
    for index, boss in enumerate(bosses):
        boss["selected_slot_bores"] = (values["BoreRadius"], values["TrialInnerRadius"], index == 1)


def is_center_stack(tree):
    return any(item["name"] == "Boss-Extrude3" for item in tree["features"]) and any(
        item["name"] == "Sketch1" and any(dim["name"] == _CENTER + "@Sketch1" for dim in item.get("dimensions", ()))
        for item in tree["features"])


def annotate_center_stack(tree, payload, native_names, native_scalars):
    """Recover the one sketch and three Pads only after decoding every chooser boundary."""
    modeling = [item for item in tree["features"] if item.get("kind") != "plane"]
    if [item["name"] for item in modeling] != [
            "Sketch1", "Boss-Extrude1", "Boss-Extrude2", "Sketch1<5>", "Boss-Extrude3", "Sketch1<6>"]:
        return False
    sketch, first, second, shared_second, third, shared_third = modeling
    try:
        radius = read_center_radius(payload, native_names, native_scalars)
        read_center_contours(payload, radius)
        step_at, height_at = center_depth_offsets(payload)
        step = blind_depth(payload, native_names, native_scalars, step_at, 60)
        height = blind_depth(payload, native_names, native_scalars, height_at, 67)
    except ValueError:
        return False
    values = _measure(sketch, radius)
    if (values is None or not all(_join_boss(boss) and not boss.get("draft") for boss in (first, second, third)) or
            first.get("end") != "blind" or
            not step < first.get("depth", 0) < height or first.get("parents") != ["Sketch1"] or
            second.get("parents") != ["Sketch1", "Boss-Extrude1"] or
            third.get("parents") != ["Sketch1<5>", "Boss-Extrude2"] or
            any(alias.get("type") != "ProfileFeature" or alias.get("sketch") or alias.get("suppressed")
                for alias in (shared_second, shared_third))):
        return False

    _apply_depth(second, step)
    _apply_depth(third, height)
    third["parents"] = ["Sketch1", "Boss-Extrude2"]
    tree["features"].remove(shared_second)
    tree["features"].remove(shared_third)
    sketch["sketch"]["slot_bores"] = values
    for index, boss in enumerate((first, second, third)):
        boss["selected_slot_bores"] = (values["BoreRadius"], values["TrialInnerRadius"], index == 1, radius, index == 2)
    return True

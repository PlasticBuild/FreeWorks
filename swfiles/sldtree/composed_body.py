# SPDX-License-Identifier: LGPL-2.1-or-later
"""Decode the measured v17000 unmerged mirror, translation and origin scale."""

from dataclasses import dataclass
from math import isclose, isfinite
from struct import unpack_from

from .archive import read_classes
from .body_mirror import LABELS, MirrorReference, decode as decode_mirror
from .body_operations import IDENTITY, _upstream_owner


OPERATIONS = ("mirror", "body-move/copy", "scale")
CLASSES = ("moMirrorSolid_c", "moMoveCopyBody_c", "moScale_c")
TRACKING_MARKER = b"\x68\x42\x00\x00"


@dataclass(frozen=True)
class ComposedBodyHistory:
    source_feature_ids: tuple[int, int, int]
    feature_names: tuple[str, str, str]
    mirror: MirrorReference
    translation_si: tuple[float, float, float]
    uniform_factor: float
    move_selected_body_id: int
    scale_selected_body_ids: tuple[int, ...]
    scale_selected_body_roles: tuple[str, ...]
    move_translation_offsets: tuple[tuple[int, int, int], tuple[int, int, int]]
    move_scalar_offsets: tuple[int, int, int]
    move_presentation_offsets: tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]
    scale_history_offsets: tuple[int, int, int]
    scale_override_offsets: tuple[int, int, int]
    copy: bool = False

    @property
    def translation_mm(self):
        return tuple(value * 1000. for value in self.translation_si)


def has_composed_operations(raw):
    return set(OPERATIONS) <= {item["kind"].casefold() for item in raw}


def _triplet(start):
    return start, start + 8, start + 16


def _feature_start(classes, names, feature, class_name):
    owners = [row.offset for row in names
              if row.object_id == feature["source_id"] and row.value == feature["name"]]
    matches = [start for start, label in classes
               if label == class_name and start + 6 + len(label) in owners]
    return matches[0] if len(matches) == len(owners) == 1 else None


def _body_ref(payload, offset):
    object_class, owner_class, selection_kind = unpack_from("<HHI", payload, offset)
    selected, repeated = unpack_from("<II", payload, offset + 11)
    if (not (object_class & owner_class & 0x8000) or selection_kind != 2
            or payload[offset + 8:offset + 11] != bytes(3) or not selected or selected != repeated):
        return None
    return selected


def _read_move(payload, start, end, names, scalars, feature_id):
    if end - start < 650 or payload[start + 26:start + 42] != bytes(14) + b"\x01\x00":
        return None
    selected = _body_ref(payload, start + 42)
    if selected is None:
        return None
    tracking = start + 392
    if (payload[tracking:tracking + 12] != TRACKING_MARKER + bytes(8)
            or unpack_from("<IIi", payload, tracking + 12) != (1, selected, -1)
            or payload[tracking + 24:tracking + 32] != bytes(8)):
        return None
    matrix = start + 424
    present, x, y, z, uniform = unpack_from("<Q4d", payload, matrix + 72)
    xyz = (x, y, z)
    copy_mode = unpack_from("<III", payload, matrix + 196)
    if (unpack_from("<9d", payload, matrix) != IDENTITY or present != 1 or uniform != 1.
            or not all(map(isfinite, xyz)) or payload[matrix + 112:matrix + 172] != bytes(60)
            or unpack_from("<3d", payload, matrix + 172) != xyz
            or copy_mode not in ((0, 0, 0), (1, 1, 0))):
        return None

    labels = {row.offset: row.value for row in names}
    scalar_offsets = []
    presentation_offsets = []
    for axis, value in enumerate(xyz):
        records = [scalar for scalar in scalars if matrix + 208 < scalar.name_offset < end
                   and labels.get(scalar.name_offset) == f"D{axis + 1}"]
        if len(records) != 1 or records[0].object_id != feature_id - 3 + axis or records[0].value != value:
            return None
        anchor = records[0].offset
        copies = tuple(anchor + delta for delta in (389, 413, 559, 583))
        if copies[-1] + 8 > end or any(
                not isclose(unpack_from("<d", payload, at)[0], value, rel_tol=1e-13, abs_tol=1e-15)
                for at in copies):
            return None
        scalar_offsets.append(anchor)
        presentation_offsets.append(copies)
    if sorted(scalar_offsets) != scalar_offsets or len(set(scalar_offsets)) != 3:
        return None
    return (selected, xyz, (_triplet(matrix + 80), _triplet(matrix + 172)), tuple(scalar_offsets),
            tuple(presentation_offsets), copy_mode == (1, 1, 0))


def _tracking_pair(payload, at):
    if payload[at:at + 16] != TRACKING_MARKER + bytes(8) + b"\x02\x00\x00\x00":
        return None
    current, previous, sentinel = unpack_from("<IIi", payload, at + 16)
    if sentinel != -1 or not current or not previous or current == previous:
        return None
    return current, previous


def _scale_factor(payload, factor_offset, overrides, feature_id, body_count, tail):
    if len(payload) != factor_offset + tail or len(overrides) != 124:
        return None
    if payload[factor_offset - 16:factor_offset] != bytes(12) + b"\x01\x00\x00\x00":
        return None
    factors = unpack_from("<3d", payload, factor_offset)
    factor = factors[0]
    if not isfinite(factor) or factor <= 0 or factors != (factor,) * 3:
        return None
    if payload[factor_offset + 24:factor_offset + 32] != b"\x01\x00\x00\x00\x00\x00" + bytes((body_count,0)):
        return None
    if not overrides.startswith(b"\x01\x00\xff\xff\x01\x00\x14\x00moPartConfigObject_c"):
        return None
    if (unpack_from("<IIIH", overrides, 28) != (0, feature_id, 0, 0)
            or unpack_from("<H", overrides, 58) != (1,)
            or overrides[84:94] != bytes.fromhex("01000000 0100 ffffffff")
            or unpack_from("<3d", overrides, 60) != factors):
        return None
    return factor


def _mirror_seed_pair(payload, mirror):
    mirror_tail = mirror.matrix_offset + 149
    count, seed, previous, sentinel = unpack_from("<IIIi", payload, mirror_tail)
    if (count != 2 or seed != mirror.body_id or not previous or seed == previous
            or sentinel != -1 or payload[mirror_tail + 16:mirror.matrix_offset + 198]
            != bytes.fromhex("0000000000000000020000000000000000000101") + bytes(13)):
        return None
    return seed, previous


def _read_scale(payload, start, overrides, feature_id, mirror, move_body):
    factor_offset = start + 1328
    factor = _scale_factor(payload, factor_offset, overrides, feature_id, 2, 678)
    seed_pair = _mirror_seed_pair(payload, mirror)
    if factor is None or seed_pair is None:
        return None

    first = _body_ref(payload, factor_offset + 32)
    first_tail = factor_offset + (277 if first == mirror.body_id else 357)
    second_at = first_tail + 36
    if payload[second_at:second_at + 11] != payload[factor_offset + 32:factor_offset + 43]:
        return None
    second = _body_ref(payload, second_at)
    tracked = (_tracking_pair(payload, first_tail), _tracking_pair(payload, factor_offset + 638))
    seed, previous_seed = seed_pair
    if first is None or second is None or first == second or seed not in (first, second):
        return None
    reflected = second if first == seed else first
    if move_body in (seed, previous_seed, reflected) or reflected == previous_seed:
        return None
    lineage = {seed: ((seed, previous_seed), "seed"), reflected: ((reflected, move_body), "reflected")}
    if tracked != tuple(lineage[body][0] for body in (first, second)):
        return None
    return factor, (first, second), tuple(lineage[body][1] for body in (first, second)), _triplet(factor_offset)


def _tracking_single(payload, start, body):
    return (payload[start:start + 16] == TRACKING_MARKER + bytes(8) + b"\x01\x00\x00\x00"
            and unpack_from("<Ii", payload, start + 16) == (body, -1)
            and payload[start + 24:start + 32] == bytes(8))


def _read_copy_scale(payload, start, overrides, feature_id, mirror, reflected):
    factor_offset = start + 2125
    factor = _scale_factor(payload, factor_offset, overrides, feature_id, 3, 1131)
    seed_pair = _mirror_seed_pair(payload, mirror)
    if factor is None or seed_pair is None or reflected in seed_pair:
        return None
    seed, previous_seed = seed_pair
    selected = []
    roles = []
    offset = factor_offset + 32
    ref_header = payload[offset:offset + 11]
    last_tracking = offset
    for _ in range(3):
        if offset + 19 > len(payload) or payload[offset:offset + 11] != ref_header:
            return None
        body = _body_ref(payload, offset)
        if body is None or body in selected or body == previous_seed:
            return None
        if body == seed:
            role, tracking, size = "seed", offset + 245, 36
            if tracking + size > len(payload) or _tracking_pair(payload, tracking) != seed_pair:
                return None
        else:
            role = "reflected" if body == reflected else "reflected_copy"
            tracking = offset + (325 if body == reflected else 425)
            size = 32
            if tracking + size > len(payload) or not _tracking_single(payload, tracking, body):
                return None
        selected.append(body)
        roles.append(role)
        last_tracking = tracking
        offset = tracking + size
    if set(roles) != {"seed", "reflected", "reflected_copy"} or last_tracking + 36 != len(payload):
        return None
    return factor, tuple(selected), tuple(roles), _triplet(factor_offset)


def decode_composed_body(raw, version, payload, names, scalars, config_objects, *, allow_copy=False):
    """Return typed body selectors and stream-relative write offsets."""
    if version != 17000 or payload is None:
        return None
    features = [item for item in raw if item["kind"].casefold() in OPERATIONS]
    if len(features) != 3 or any(item["source_id"] is None or item["suppressed"] for item in features):
        return None
    features.sort(key=lambda item: item["source_id"])
    if tuple(item["kind"].casefold() for item in features) != OPERATIONS:
        return None
    ids = tuple(item["source_id"] for item in features)
    if not (ids[0] < ids[1] < ids[2]) or any(item not in features for item in raw if (item["source_id"] or 0) >= ids[0]):
        return None

    classes = read_classes(payload)
    starts = [_feature_start(classes, names, feature, label)
              for feature, label in zip(features, CLASSES)]
    if None in starts or not starts[0] < starts[1] < starts[2]:
        return None
    _, move_start, scale_start = starts
    move_data = [offset for offset, label in classes
                 if move_start < offset < scale_start and label == "moMoveCopyBodyData_c"]
    if len(move_data) != 1:
        return None
    mirror = decode_mirror(payload, names, following_operation=move_start)
    if mirror is None or mirror.axis != 0 or mirror.feature_name != features[0]["name"]:
        return None
    move = _read_move(payload, move_data[0], scale_start, names, scalars, ids[1])
    if move is None:
        return None
    moved, xyz, vectors, dimensions, presentations, copy = move
    if copy and not allow_copy:
        return None
    scale_reader = _read_copy_scale if copy else _read_scale
    scale = scale_reader(payload, scale_start, config_objects, ids[2], mirror, moved)
    if scale is None:
        return None
    factor, selected, roles, history_offsets = scale
    return ComposedBodyHistory(ids, tuple(item["name"] for item in features), mirror, xyz, factor,
                               moved, selected, roles, vectors, dimensions, presentations,
                               history_offsets, _triplet(60), copy=copy)


def annotate_composed_body(tree, raw, decoded):
    mirror_name, move_name, scale_name = decoded.feature_names
    mirror_id, move_id, scale_id = decoded.source_feature_ids
    filtered = [item for item in tree["features"] if item["name"] not in decoded.feature_names]
    seed = _upstream_owner({"features": filtered}, raw, mirror_id)
    plane = LABELS[decoded.mirror.axis]
    if seed is None or not any(item.get("kind") == "plane" and item["name"] == plane for item in filtered):
        return False
    tree["features"] = filtered + [
        {"name": mirror_name, "type": "MirrorSolid", "kind": "body_mirror", "suppressed": False,
         "parents": [seed, plane], "dimensions": [], "native_feature_id": mirror_id,
         "mirror_axis": decoded.mirror.axis, "native_seed_id": decoded.mirror.body_id, "copy": True},
        {"name": move_name, "type": "MoveCopyBody", "kind": "move_copy_body", "suppressed": False,
         "parents": [mirror_name], "dimensions": [], "native_feature_id": move_id,
         "translation_mm": decoded.translation_mm, "copy": decoded.copy,
         "selected_body_roles": ["reflected"], "native_selected_body_ids": [decoded.move_selected_body_id]},
        {"name": scale_name, "type": "Scale", "kind": "uniform_scale", "suppressed": False,
         "parents": [move_name], "dimensions": [], "native_feature_id": scale_id,
         "uniform_factor": decoded.uniform_factor, "selected_body_roles": list(decoded.scale_selected_body_roles),
         "native_selected_body_ids": list(decoded.scale_selected_body_ids)},
    ]
    return True

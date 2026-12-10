# SPDX-License-Identifier: LGPL-2.1-or-later
"""Validate and rebuild the measured rounded-revolve feature history."""

from dataclasses import dataclass
from hashlib import sha256
from math import hypot, isclose, pi, radians, sin, tau
from pathlib import PureWindowsPath
from struct import pack, pack_into, unpack_from

from .native_counterbore_pmi import PMI, caption_offset
from .native_partial_revolve_parameters import (
    HISTORY, KEYWORDS, PARTIAL_CLASSES, Sweep, edit_keywords, operands,
)
from .sldtree.archive import read_classes, read_names, read_scalars


FULL_DISPLAY = {
    1127: .5, 1135: 1., 1159: -.001, 1183: 0., 1231: 0., 1255: 0.,
    1872: 0., 1880: .001, 1888: 0., 1896: .001,
}
PARTIAL_DISPLAY = {
    1127: 1.5, 1135: .9999999999999999, 1159: 0., 1183: -.001, 1231: -.001, 1255: -.001,
    1872: -.001, 1880: 0., 1888: -.001, 1896: 0.,
}
STABLE_TRANSFORM = {1840: 0., 1848: -1., 1856: 0., 1864: 0.}
CHOOSER = "moPerBodyChooserData_c"
FACE = "moFaceRef_c"
BOX = "moBBoxCenterData_c"
AXIS = "moLineRef_w"
WALL = "moFromSktEntSurfIdRep_c"
CAP = "moEndFaceSurfIdRep_c"
OWNER = "moExtObject_c"
STRING = "moCStringHandle_c"
FACE_NAMESPACE = 0x54B249AD2594C37D
# Fixed, unchanged modeling records within the qualified rounded profile. The axis
# signature excludes the source producer and revision words checked by identity.
SKETCH_SIGNATURE = "b575132b8e25fd88fcf2f5c5c7d24567695ebff7f3f306f8e02c066eab5c97e9"
AXIS_SIGNATURE = "59e53a6a5202e9dd3f6ad26745235e6fd6add6e1bcecf59f8568bd4e81094724"
FULL_BOX_SIGNATURE = "0330a74f6e231f0d6e763d95b8cb592fe41d03e3c42c213c9cbeb59f8b47d9ce"


@dataclass(frozen=True)
class FullHistory:
    sweep: Sweep
    chooser: int
    box: int
    axis: int
    owner_path: str
    owner_title: str
    owner_record: bytes
    producer: tuple[int, int]


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def slots(angle):
    full = angle == tau
    require(full or pi < angle < 1.5 * pi, "Choose a full turn or a measured partial sweep")
    if full:
        angle_fields = {864: angle, 919: .001, 935: 0., 1207: -.001, 1215: 0., 1377: angle,
                        1401: angle, 1824: -1., 1832: 0.}
    else:
        angle_fields = operands(angle)
    angle_fields.update(FULL_DISPLAY if full else PARTIAL_DISPLAY)
    return angle_fields, 27 if full else 28


def inspect_turn(payload):
    classes = dict(read_classes(payload))
    selected = [offset for offset, kind in classes.items() if kind == "moRevEndSpec_c"]
    owner = [offset for offset, kind in classes.items() if kind == "moRevolution_c"]
    require(len(selected) == len(owner) == 1, "Expected one owning native revolution and end specification")
    end, = selected
    feature, = owner
    require(feature < end - 280 and len(payload) - end == 1919
            and all(classes.get(end + delta) == kind for delta, kind in PARTIAL_CLASSES.items())
            and payload[end + 20:end + 48] == b"\x01" + bytes(27)
            and payload[end + 1808:end + 1824] == bytes.fromhex("00000000000000fffeff000000010000"),
            "Unexpected measured native angular record framing")
    names = read_names(payload)
    feature_name = [item for item in names if item.offset == feature + 20 and item.object_id == 31]
    dimension_name = [item for item in names if item.offset == end + 832 and item.value == "D1"]
    require(len(feature_name) == len(dimension_name) == 1, "The native angular dimension lost its ownership")
    values = [cell for cell in read_scalars(payload, names) if cell.name_offset == dimension_name[0].offset]
    require(len(values) == 1 and values[0].offset == end + 864 and values[0].object_id == 27,
            "The native D1 is ambiguous or lacks its measured identity")
    angle = values[0].value
    fields, state_word = slots(angle)
    require(unpack_from("<I", payload, end + 1904)[0] == state_word,
            "The final angular record differs from the measured mode")
    for offset, expected in {**fields, **STABLE_TRANSFORM}.items():
        actual, = unpack_from("<d", payload, end + offset)
        require(isclose(actual, expected, rel_tol=0., abs_tol=2e-14),
                f"The measured angular operand at {offset} disagrees with the driving sweep")
    return Sweep(end, 31, feature_name[0].value, angle)


def transition_parameter_streams(streams, prior, target_degrees):
    """Return only qualified angular fields and annotations for a typed transition."""
    history, pmi, keywords = (streams[key] for key in (HISTORY, PMI, KEYWORDS))
    angle = radians(target_degrees)
    fields, state_word = slots(angle)
    caption = f"D1@{prior.feature_name}".encode("utf-8")
    require(len(pmi) == 12288 and pmi.startswith(b"unqlite\xdb|'\x12"), "Unexpected native PMI page framing")
    offset = caption_offset(pmi, caption, b"<DIM>", b"Angle", dimension_type=1)
    require(unpack_from(">d", pmi, offset)[0] == prior.radians,
            "The native PMI angle and resolved dimension disagree")
    changed_keywords = edit_keywords(keywords, prior, angle)
    if isclose(angle, prior.radians, rel_tol=0., abs_tol=1e-14):
        return {}
    changed_history = bytearray(history)
    for slot, number in fields.items():
        pack_into("<d", changed_history, prior.end_spec + slot, number)
    pack_into("<I", changed_history, prior.end_spec + 1904, state_word)
    require(inspect_turn(changed_history) == Sweep(prior.end_spec, prior.feature_id, prior.feature_name, angle),
            "The written native angular mode failed readback")
    changed_pmi = bytearray(pmi)
    pack_into(">d", changed_pmi, offset, angle)
    return {HISTORY: bytes(changed_history), PMI: bytes(changed_pmi), KEYWORDS: changed_keywords}


def _decl(name):
    return pack("<3H", 0xFFFF, 1, len(name)) + name.encode("ascii")


def _wide(text):
    value = text.encode("utf-16-le")
    return b"\xff\xfe\xff" + pack("B", len(value) // 2) + value


def _read_wide(payload, offset):
    require(payload[offset:offset + 3] == b"\xff\xfe\xff" and offset + 4 <= len(payload),
            "Unexpected native revolve owner string framing")
    end = offset + 4 + 2 * payload[offset + 3]
    require(end <= len(payload), "Truncated native revolve owner string")
    return payload[offset + 4:end].decode("utf-16-le"), end


def _face_header(slots, selector=0):
    return pack("<5I2QH", 1, 0, slots, 0x300, selector, FACE_NAMESPACE, FACE_NAMESPACE, 0)


def _face_end():
    return bytes(10) + pack("<3I", 17000, 0, 0)


def _inline_reference(segment, producer, klass=0x80DE, *, cap=False):
    fields = pack("<3H3I", 0, 0x80D7, 0x00DA, *producer, segment)
    return (pack("<H", klass) if klass is not None else b"") + fields + (bytes(4) if cap else b"")


def _wall_group(segments, producer, klass):
    a, b, c = (_inline_reference(segment, producer, klass) for segment in segments)
    return a + b + bytes(2) + c


def _read_owner(raw, start):
    offset = start + len(_decl(OWNER)) + len(_decl(STRING))
    path, offset = _read_wide(raw, offset)
    require(unpack_from("<H", raw, offset) == (0x80DB,), "Unexpected native revolve title alias")
    title, offset = _read_wide(raw, offset + 2)
    native_path = PureWindowsPath(path)
    require(native_path.is_absolute() and native_path.stem == title and title
            and native_path.suffix.casefold() == ".sldprt", "The native revolve owner path and title disagree")
    mode, reserved, document_stamp = unpack_from("<HBI", raw, offset)
    require((mode, reserved) == (2, 0) and document_stamp > 0, "Unexpected native revolve owner record")
    auxiliary = offset + 7 + 3 * len(_wide(""))
    owner_flags = raw[auxiliary:auxiliary + 18]
    require(owner_flags in (bytes(18), b"\x00\x08" + bytes(16)), "Unmeasured native revolve owner flags")
    record = (_decl(OWNER) + _decl(STRING) + _wide(path) + pack("<H", 0x80DB) + _wide(title)
              + pack("<HBI", 2, 0, document_stamp) + _wide("") * 3 + owner_flags
              + _wide("Default") + bytes(16))
    require(raw[start:start + len(record)] == record, "Unexpected native revolve owner configuration or trailer")
    return path, title, record


def inspect_full_history(raw):
    sweep = inspect_turn(raw)
    require(sweep.radians == tau and sweep.feature_name == "Revolve1", "Expected the measured full-turn source")
    declarations = read_classes(raw)
    required = (CHOOSER, BOX, AXIS, OWNER, FACE, WALL, STRING)
    locations = {name: [offset for offset, kind in declarations if kind == name] for name in required}
    require(all(len(offsets) == 1 for offsets in locations.values()), "Ambiguous full-turn history declaration")
    chooser, box, axis, owner_at, *_ = (locations[name][0] for name in required)
    require(chooser == 8725 and chooser < owner_at < box and axis - box == 397
            and sweep.end_spec - axis == 280 and unpack_from("<IH", raw) == (109, 19)
            and unpack_from("<HH", raw, 8490 + 68) == (1, 0xB6)
            and unpack_from("<3I", raw, 8490 + 211) == (1, 101, 3),
            "Unexpected full-turn sketch, solid atom or history framing")
    axis_frame = raw[axis:sweep.end_spec]
    axis_revision, = unpack_from("<I", axis_frame, 163)
    sketch, box_record = raw[6012:8474], raw[box:axis]
    selectors = (0x43F, 0x448)
    if axis_revision == 190:
        # The native rebuild of the actual sketch edit retains the framing
        # but advances the sketch/cache words and both face-selection tokens.
        require(unpack_from("<I", raw, 8111) == (9,) and unpack_from("<I", box_record, 310) == (16,),
                "Unexpected full-turn sketch or bounds revision after native edit")
        sketch = sketch[:8111-6012] + pack("<I", 7) + sketch[8115-6012:]
        box_record = box_record[:310] + pack("<I", 7) + box_record[314:]
        selectors = (0x8D2, 0x8DB)
    require(sha256(sketch).hexdigest() == SKETCH_SIGNATURE,
            "The full-turn sketch differs outside its measured native revision")
    path, title, owner_record = _read_owner(raw, owner_at)
    feature, stamp, _ = unpack_from("<3I", raw, owner_at + len(owner_record))
    require(feature == sweep.feature_id and stamp > 0, "The revolve chooser producer disagrees with the feature")
    producer = feature, stamp
    full_first = (_decl(FACE) + _face_header(5, selectors[0]) + _decl(WALL) + bytes(2) + _decl("moFR_c")
                  + owner_record + pack("<3I", *producer, 5)
                  + _inline_reference(4, producer, 0x80D5) + bytes(2) + _inline_reference(6, producer, 0x80D5))
    full_second = pack("<H", 0x80D3) + _face_header(5, selectors[1]) + _wall_group((4, 5, 3), producer, 0x80D5)
    full_chooser = _decl(CHOOSER) + pack("<H", 2) + full_first + _face_end() + full_second + _face_end() + pack("<2H", 0, 1)
    require(raw[chooser:box] == full_chooser and sha256(box_record).hexdigest() == FULL_BOX_SIGNATURE,
            "The full-turn face references or bounds differ from the measured structure")
    require(unpack_from("<IIHH", axis_frame, 131) == (26, stamp, 0x80B9, 4)
            and unpack_from("<I", axis_frame, 163)[0] + 1 == unpack_from("<I", raw, 8490 + 84)[0]
            and sha256(axis_frame[:131] + axis_frame[139:163] + axis_frame[167:]).hexdigest() == AXIS_SIGNATURE,
            "The native revolve axis differs from the bound sketch centerline")
    return FullHistory(sweep, chooser, box, axis, path, title, owner_record, producer)


def _partial_chooser(owner, producer):
    first = (_decl(FACE) + _face_header(7) + _decl(CAP) + bytes(2) + _decl("moFR_c")
             + owner + pack("<4I", *producer, 0, 0) + _decl(WALL) + _inline_reference(6, producer, None)
             + b"".join(_inline_reference(segment, producer) for segment in (2, 3, 4, 5)))
    second = (pack("<H", 0x80D3) + _face_header(7) + _inline_reference(1, producer, 0x80D5, cap=True)
              + b"".join(_inline_reference(segment, producer) for segment in (6, 5, 4, 3, 2)))
    return _decl(CHOOSER) + pack("<H", 2) + first + _face_end() + second + _face_end() + pack("<2H", 0, 1)


def _partial_box(full, producer, angle):
    # The first transition retains the preceding full bounds and wall selections.
    y, = unpack_from("<d", full, 36)
    zmax = -.009 * sin(radians(angle))
    zcenter, zhalf = (zmax - .009) / 2, (zmax + .009) / 2
    tight = pack("<I4d", 1, 0., y, zcenter, 2 * hypot(.009, y, zhalf))
    groups = b"".join(pack("<H", 0x80D3) + _face_header(5) + _wall_group(segments, producer, 0x80DE) + _face_end()
                      for segments in ((5, 4, 6), (4, 5, 3)))
    old_end = full[242:310] + pack("<I", 9) + full[314:]
    return _decl(BOX) + tight + full[60:68] + pack("<I", 1) + full[68:96] + groups + pack("<3H", 0, 1, 0x80F6) + old_end


def transition_history(raw, parameters, opening, target_degrees):
    end = opening.sweep.end_spec
    chooser = _partial_chooser(opening.owner_record, opening.producer)
    box = _partial_box(raw[opening.box:opening.axis], opening.producer, target_degrees)
    result = raw[:opening.chooser] + chooser + box + raw[opening.axis:end] + parameters[end:]
    expected = Sweep(opening.chooser + len(chooser) + len(box) + end - opening.axis,
                     opening.sweep.feature_id, opening.sweep.feature_name, radians(target_degrees))
    require(inspect_turn(result) == expected, "The generated full-to-partial history failed readback")
    return result

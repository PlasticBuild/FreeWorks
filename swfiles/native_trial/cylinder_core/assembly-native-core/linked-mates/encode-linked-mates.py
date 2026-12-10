"""Generate a right-plane coincident mate and driving front-plane angle mate."""

from pathlib import Path
from runpy import run_path
from struct import pack


HERE = Path(__file__).resolve().parent
CONFIG = run_path(str(HERE.parent / "linked-config/encode-linked-config.py"))
SCHEMA = run_path(str(HERE / "mate-fields.py"))
TAG, TEXT = CONFIG["TAG"], CONFIG["TEXT"]
RESAVE_30 = {
    "assembly": 107, "fixed_save": 162, "moving_save": 204, "fixed_component": 53,
    "moving_component": 20, "angle_display": 107, "attachment_primary": 120, "attachment_second": 150,
}
RESAVE_45 = {
    "assembly": 109, "fixed_save": 190, "moving_save": 232, "fixed_component": 167,
    "moving_component": 134, "angle_display": 106, "attachment_primary": 96, "attachment_second": 116,
}
SIZE = 8924
DEFAULT_MATE_LABELS = ("FreeWorks-Right-Plane-Coincident", "FreeWorks-Front-Plane-Angle")


def encode_mates(assembly_title, fixed_name, moving_name, angle_degrees, *,
                 revisions=None, mate_labels=DEFAULT_MATE_LABELS):
    weight = (angle_degrees - 30.0) / 15.0
    if not 0 <= weight <= 1:
        raise ValueError("The measured native angle range is 30 to 45 degrees")
    angle = CONFIG["radians"](angle_degrees)
    c, s = CONFIG["bearing"](angle)
    if revisions is None:
        revisions = RESAVE_45 if angle_degrees == 45 else RESAVE_30
    geometry = {
        "cos": c, "sin": s, "negative_cos": -c, "negative_sin": -s, "angle": angle,
        "cos_x_offset": c*.025, "negative_cos_x_offset": -c*.025, "negative_sin_x_offset": -s*.025,
    }
    fixed = fixed_name + "-1@" + assembly_title
    moving = moving_name + "-1@" + assembly_title
    labels = {
        "coincident_mate": mate_labels[0], "angle_mate": mate_labels[1],
        "dimension": "D1", "fixed_qualified": fixed, "moving_qualified": moving,
        "fixed_right": "Right Plane@"+fixed, "moving_right": "Right Plane@"+moving,
        "fixed_front": "Front Plane@"+fixed, "moving_front": "Front Plane@"+moving,
    }
    previous_end = 0
    data = bytearray()
    for offset, width, kind, value in SCHEMA["FIELDS"]:
        data.extend(bytes(offset-previous_end))
        if kind == "declaration":
            data.extend(TAG(value))
        elif kind == "text":
            data.extend(TEXT(labels[value]))
        elif kind == "empty":
            data.extend(TEXT(""))
        elif kind == "geometry":
            data.extend(pack("<d", geometry[value]))
        elif kind == "display":
            start, finish = SCHEMA["DISPLAY"][value]
            display = start if weight==0 else finish if weight==1 else start*(1-weight)+finish*weight
            data.extend(pack("<d",display))
        elif kind == "revision":
            data.append(revisions[value])
        else:
            data.append(value)
        previous_end = offset+width
    data.extend(bytes(SIZE-previous_end))
    return bytes(data)

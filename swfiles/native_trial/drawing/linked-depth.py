# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recompute the measured Front and Top drawing fields for an edited linked Pad."""

from math import hypot, isclose
from pathlib import Path
from runpy import run_path
from struct import pack_into, unpack_from


ROOT = Path(__file__).resolve().parent
FORMAT = run_path(str(ROOT.parent / "cylinder_core/drawing-native-records/front-top/projection-binding.py"))
DIAMETER = run_path(str(ROOT / "diameter-placement.py"))
ARCHIVE = run_path(str(ROOT.parent / "standalone-feature-writer.py"))
DEFINITION, DISPLAY = DIAMETER["DEFINITION"], DIAMETER["DISPLAY"]
TOP_LABEL = "FreeWorks-Top01"
REFERENCE_PLANE = .015


def near(actual, expected):
    return isclose(actual, expected, rel_tol=0, abs_tol=2e-13)


def apply_fields(data, fields):
    output = bytearray(data)
    for offsets, before, after in fields:
        for offset in offsets:
            old, = unpack_from("<d", data, offset)
            if not near(old, before):
                raise ValueError(f"Linked drawing depth field at {offset} disagrees with the saved geometry")
            pack_into("<d", output, offset, after)
    return bytes(output)


def patch(streams, front, old_mm, new_mm):
    old, new = old_mm/1000, new_mm/1000
    if not .012-1e-13 <= old <= .018+1e-13 or not .012 <= new <= .018 or near(old,new):
        raise ValueError("Use a different linked Pad depth from 12 to 18 mm")
    definition, display = [DIAMETER["stream_bytes"](streams, key) for key in (DEFINITION,DISPLAY)]
    radial, annotation = DIAMETER["inspect_definition"](streams, definition)
    DIAMETER["inspect_display"](display, annotation)
    child, = FORMAT["read"](definition, [front,TOP_LABEL]).values()
    start = child.label_at - 27
    center = unpack_from("<2d", definition, start + 1454)
    upper = center[1] + REFERENCE_PLANE
    if (child.mode != FORMAT["TOP"] or child.parent != 183 or not near(child.bounds[3],upper)
            or not near(child.bounds[1],upper-2*old)):
        raise ValueError("Expected the measured parent-bound Top projection")
    picture = FORMAT["view_display"](display, child, paper_center=center)
    front_axis = DIAMETER["unique"](definition, DIAMETER["FRONT_LABEL"])
    if picture.center_at != 6598:
        raise ValueError("Unmeasured native drawing display roster")

    old_light = 2*old-REFERENCE_PLANE
    new_light = 2*new-REFERENCE_PLANE
    diag_old, diag_new = hypot(.010,.010,old/2), hypot(.010,.010,new/2)
    low_old, low_new = upper-2*old, upper-2*new
    defined = (
        ((radial+1117,radial+3849,radial+4497,radial+4646,front_axis-370,start+726,start+4310), old,new),
        ((radial+1093,front_axis-394,start+702,start+4286), old/2,new/2),
        ((radial+3873,radial+4590,radial+4622), old_light,new_light),
        ((radial+4473,radial+5071), old_light/2,new_light/2),
        ((radial+1149,front_axis-338,start+758,start+4342), diag_old,diag_new),
        ((start+3990,), low_old-.0042,low_new-.0042),
        ((start+4022,start+4614), low_old,low_new),
    )
    shown = (
        ((6072,6773), old,new),
        ((6048,6749), old/2,new/2),
        ((6104,6805), diag_old,diag_new),
        ((picture.center_at+45,), low_old-.0042,low_new-.0042),
        ((picture.center_at+77,), low_old,low_new),
    )
    return {DEFINITION: apply_fields(definition, defined), DISPLAY: apply_fields(display, shown)}


def write(source, target, front, old_mm, new_mm):
    archive = ARCHIVE["read_archive"](source)
    replacements = patch(archive.streams, front, old_mm, new_mm)
    expanded = {name: replacements.get(name,entry.expanded) for name,entry in archive.streams.items()}
    data = ARCHIVE["rewrite_archive"](archive, replacements, relocate=True)
    parsed = ARCHIVE["parse_archive"](data)
    if {name: entry.expanded for name,entry in parsed.streams.items()} != expanded:
        raise ValueError("The linked drawing failed exact stream read-back")
    with target.open("xb") as output:
        output.write(data)

"""Serialize Config-0 for the two components in the measured plane-mate layout."""

from dataclasses import dataclass
from math import cos, isclose, radians, sin, sqrt
from pathlib import Path
from runpy import run_path
from struct import pack_into
from uuid import UUID


HERE = Path(__file__).resolve().parent
PREFIX = run_path(str(HERE.parent / "encode-config-prefix.py"))
TAIL = run_path(str(HERE.parent / "encode-config-tail.py"))
BODY = PREFIX["BODY"]
TAG, TEXT, le = (TAIL[key] for key in ("DECL", "WIDE", "le"))
FIELDS = run_path(str(HERE / "binding-fields.py"))["FIELDS"]
FIXTURE_TITLE = "FreeWorks-Angle-Oracle-Active"
FIXTURE_FIXED = "FreeWorks-Mate-Fixed-R10"
FIXTURE_MOVING = "FreeWorks-Mate-Moving-R12"
REFERENCE_SIZE = 1596


@dataclass(frozen=True)
class Revision:
    fixed_display_epoch: int
    fixed_last_saved: int
    fixed_reference_revision: int
    fixed_generation: int
    moving_display_epoch: int
    moving_last_saved: int
    moving_transform_revision: int
    moving_reference_revision: int
    moving_generation: int
    document_revision: int


RESAVE_30 = Revision(3814342705, 162, 1795860293, 106, 3814342705, 204, 102, 1795860293, 109, 103)
RESAVE_45 = Revision(3814342698, 190, 1795860294, 108, 3814342694, 232, 103, 1795860294, 111, 105)
CAMERA_30 = (-.002071572936469491, .02075540994774077, .029424118107714982)
CAMERA_45 = (-.002940031475427525, .020141640376918762, .028986826600038363)
LINKED_ENV_ID = UUID("f3b054f2-b335-49a7-b3f4-09afe28c85f6")


def bearing(angle):
    if isclose(angle, radians(45), rel_tol=0, abs_tol=1e-15):
        return sqrt(.5), sqrt(.5)
    return cos(angle), sin(angle)


def component_references(title, assembly_path, fixed_name, moving_name, angle, revision):
    names = {
        "fixed_alias": fixed_name + "-1", "moving_alias": moving_name + "-1",
        "configuration": "Default", "assembly_path": assembly_path, "assembly_title": title,
    }
    c, s = bearing(angle)
    moving_pose = (1,0,0,0,c,s,0,-s,c,0,0,.025,1)
    data = bytearray()
    original_end = 0
    for offset, size, kind, value in FIELDS:
        data.extend(bytes(offset-original_end))
        if kind == "text":
            data.extend(TEXT(names[value]))
        elif kind == "empty":
            data.extend(TEXT(""))
        elif kind == "declaration":
            data.extend(TAG(value))
        elif kind == "revision":
            data.extend(le("I", getattr(revision,value)))
        elif kind == "pose":
            data.extend(le("13d", *moving_pose))
        else:
            data.extend(le("B", value))
        original_end = offset+size
    data.extend(bytes(REFERENCE_SIZE-original_end))
    return data


def displayed_bounds(angle, diameter_fixed=.020, diameter_moving=.024, moving_depth=.015, camera=None):
    c, s = cos(angle), sin(angle)
    fixed_radius, moving_radius = diameter_fixed / 2, diameter_moving / 2
    max_x, max_y = max(fixed_radius,moving_radius),max(fixed_radius,moving_radius*c)
    min_y = min(-fixed_radius, -moving_radius*c-moving_depth*s)
    max_z = .025 + (moving_radius*s + moving_depth*c)
    if camera is None:
        camera = ((min_y+max_y)/2, max_z/2, sqrt(max_x**2+((max_y-min_y)/2)**2+(max_z/2)**2))
    pivot_y, pivot_z, radius = camera
    return pivot_y, pivot_z, max_x, max_y, max_z, -max_x, min_y, 0, radius


def linked_tail():
    data = bytearray(TAIL["encode"]())
    for position in (19, 111, 404, 725, 1046):
        data[position] = 6
    for position in (723, 1044, 1666, 1806, 2016, 2226, 2438, 2646, 2860, 3080, 3300, 3742, 3814):
        data[position] += 15
    data[3539] = 4
    pack_into("<Q", data, 3694, 0)
    data[3712:3728] = LINKED_ENV_ID.bytes_le
    data[3732] = 99
    pack_into("<II", data, 3838, 2, 3)
    pack_into("<II", data, 4012, 0x01dd7f1f, 0xe77e44d7)
    return data


def make(title, assembly_path, fixed_name, moving_name, degrees, *, revision=None, exact_camera=None,
         moving_depth=.015):
    angle = radians(degrees)
    if revision is None:
        revision = RESAVE_45 if degrees == 45 else RESAVE_30
    empty = PREFIX["encode_prefix"](title, 0)
    visuals = empty.index(TAG("moVisualProperties_c"))
    transform = empty.index(TAG("moTransRefPlaneData_c"))
    ending_pointer = len(empty)-30
    data = bytearray(empty[:visuals-24])
    data.extend(BODY["named_fields"](identifier=0, flags=256))
    data.extend(le("IH", 1, 2))
    data.extend(component_references(title, assembly_path, fixed_name, moving_name, angle, revision))
    appearance = bytearray(empty[visuals:transform])
    appearance[293] = 25
    data.extend(appearance)
    data.extend(empty[transform:ending_pointer-12])
    data.extend(le("I2xI5x", revision.document_revision, 1))
    bounds = displayed_bounds(angle, diameter_moving=.024000000000000004, moving_depth=moving_depth, camera=exact_camera)
    data.extend(le("9dI5x9d4x", *bounds, 1, *bounds))
    section_size = len(data)
    data.extend(empty[ending_pointer:])
    drafting = bytearray(PREFIX["drafting"]())
    for position in (1233, 2179, 2677, 3183, 3685, 4199, 4737, 5695):
        drafting[position] += 15
    data.extend(drafting)
    data.extend(linked_tail())
    pack_into("<I", data, 18, section_size-22)
    pack_into("<I", data, section_size, len(data)-section_size-4)
    return bytes(data)

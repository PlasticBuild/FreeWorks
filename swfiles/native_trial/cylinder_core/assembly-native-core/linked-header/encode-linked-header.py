"""Generate ModelHeader for the measured linked two-component native assembly."""

from argparse import ArgumentParser
from dataclasses import dataclass
from math import cos, nextafter, radians, sin
from pathlib import Path, PureWindowsPath
from runpy import run_path


HERE = Path(__file__).resolve().parent
WORK = HERE.parent.parent
ASSEMBLY = run_path(str(HERE.parent / "construction/assembly-records.py"))
ARCHIVE = ASSEMBLY["HEADER"]["Archive"]
STREAM = "Contents/Config-0-ModelHeader"
TEMPLATE_CREATED = 1792477984
ASSEMBLY_CREATED = 1795860289
PART_CREATED = 1795852175
DEFAULT_ROLES = (
    (0, "Assem2"), (2, "Annotations"), (3, "Front Plane"), (4, "Top Plane"),
    (5, "Right Plane"), (6, "Origin"), (7, "Lights and Cameras"),
    (8, "Design Binder"), (9, "Comments"), (10, "Live Section Planes"),
    (11, "Mates"), (12, "Ambient"), (13, "Directional1"), (14, "Directional2"),
    (15, "Directional3"), (16, "Equations"), (17, "Notes"), (18, "Notes1___EndTag___"),
    (19, "Markups"), (20, "Sensors"), (21, "Favorites"), (22, "History"), (23, "Selection Sets"),
)


@dataclass(frozen=True)
class ViewFit:
    target_y: float
    target_z: float
    radius: float


@dataclass(frozen=True)
class Revision:
    snapshot_delta: int
    document: int
    angle_edited: bool
    fit: ViewFit


RESAVE_30 = Revision(4, 107, False, ViewFit(-.002071572936469491, .02075540994774077, .029424118107714982))
RESAVE_45 = Revision(5, 109, True, ViewFit(-.002940031475427525, .020141640376918762, .028986826600038363))


def stamp(archive, action, when):
    archive.object("moStamp_c")
    archive.write("HII", int(action == "Modified"), 0, when)
    archive.string(action)


def write_log(archive, object_id, name, times):
    archive.object("moLogs_c")
    archive.write("H", len(times))
    for index, when in enumerate(times):
        stamp(archive, "Created" if index == 0 else "Modified", when)
    archive.write("I", object_id)
    archive.string(name)


def log_records(archive, author, fixed, moving, revision, *, template_created, created):
    archive.object("moHeader_c")
    archive.write("I", 1)
    for identity in (author, ""):
        archive.object("su_CStringArray", schema=0)
        archive.write("H", 1)
        archive.string(identity)
    archive.object("suObList")
    archive.write("H", len(DEFAULT_ROLES) + 4)
    for object_id, name in DEFAULT_ROLES:
        time = template_created if object_id <= 16 else created
        times = (time, time) if 3 <= object_id <= 6 else (time,)
        write_log(archive, object_id, name, times)
    for object_id, name in ((24, fixed + "-1"), (25, moving + "-1")):
        write_log(archive, object_id, name, (created + 1,))
    write_log(archive, 26, "FreeWorks-Right-Plane-Coincident", (created + 2,) * 2)
    angle_times = (created + 3,) * 2
    if revision.angle_edited:
        angle_times += (created + 4,)
    write_log(archive, 28, "FreeWorks-Front-Plane-Angle", angle_times)
    archive.write("II", template_created, 29)


def external_object(archive, path, doc_type, created):
    archive.object("moExtObject_c")
    for value in (str(path), path.stem):
        archive.object("moCStringHandle_c")
        archive.string(value)
    archive.write("HBI", doc_type, 0, created)
    for _ in range(3):
        archive.string("")


def part_record(archive, path, ordinal, part_created, snapshot):
    external_object(archive, path, 2, part_created)
    archive.write("BB4I", 0, 0, snapshot, 1, 0, ordinal)
    archive.string("")
    archive.write("iIII", -1, 0, snapshot, 0)


def model_bounds(angle_degrees, depth):
    phi = radians(angle_degrees)
    cosine, sine = cos(phi), sin(phi)
    radius = .012
    max_x = nextafter(radius, 1)
    max_y = max(.010, max_x * cosine)
    min_y = -radius * cosine - depth * sine
    max_z = (depth * cosine + radius * sine) + .025
    return (max_x, max_y, max_z, -max_x, min_y, 0)


def write_display(archive, fit, angle_degrees, mover_depth):
    archive.object("suObList")
    archive.write("10xI8x", 1)
    archive.write("9d", fit.target_y, fit.target_z, *model_bounds(angle_degrees, mover_depth), fit.radius)
    archive.write("I2iI60xI", 1, -1, -1, 2, 1)


def encode_model_header(assembly_path, fixed_path, moving_path, angle_degrees=30, *,
                        author="FWAuth", revision=None, template_created=TEMPLATE_CREATED,
                        assembly_created=ASSEMBLY_CREATED, part_created=PART_CREATED, mover_depth=.015):
    """Build the linked header from ordered log and external-document objects."""
    assembly, fixed, moving = map(PureWindowsPath, (assembly_path, fixed_path, moving_path))
    if assembly.suffix.casefold() != ".sldasm" or any(
            item.suffix.casefold() != ".sldprt" for item in (fixed, moving)) or fixed == moving:
        raise ValueError("Expected one assembly path and two distinct part paths")
    if not 30 <= angle_degrees <= 45 or not .015 <= mover_depth <= .020:
        raise ValueError("Angle or mover depth is outside the measured linked assembly layout")
    if revision is None:
        revision = {30: RESAVE_30, 45: RESAVE_45}.get(angle_degrees)
        if revision is None:
            raise ValueError("Supply a revision and measured display fit for a different angle")
    snapshot = assembly_created + revision.snapshot_delta
    out = ARCHIVE()
    log_records(out, author, fixed.stem, moving.stem, revision, template_created=template_created,
                created=assembly_created)
    out.object("moExtObjectList_c")
    out.write("H", 2)
    part_record(out, fixed, 0, part_created, snapshot)
    part_record(out, moving, 1, part_created, snapshot)
    out.write("I", revision.document)
    external_object(out, assembly, 3, assembly_created)
    out.write("BBIIIi", 0, 8, snapshot, 1, 0, -1)
    out.string("Default")
    out.write("16xI8xI14xIII", 101, assembly_created, 2, 4, snapshot)
    write_display(out, revision.fit, angle_degrees, mover_depth)
    return bytes(out.data)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("assembly_path", "fixed_path", "moving_path"):
        parser.add_argument(name)
    parser.add_argument("output", type=Path)
    parser.add_argument("--angle", type=int, choices=(30, 45), default=30)
    parser.add_argument("--author", default="FWAuth")
    args = vars(parser.parse_args())
    output = args.pop("output")
    args["angle_degrees"] = args.pop("angle")
    with output.open("xb") as file:
        file.write(encode_model_header(**args))

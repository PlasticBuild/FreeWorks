"""Write the driving angle in the guarded two-component native assembly layout."""

from argparse import ArgumentParser
from math import cos, isclose, radians, sin
from pathlib import Path
import re
from runpy import run_path
import struct
import sys
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape


MATES = "Contents/Config-0-MatesList"
CONFIG = "Contents/Config-0"
XML = "swXmlContents/COMPINSTANCETREE"
FIXED = "FreeWorks-Mate-Fixed-R10"
MOVING = "FreeWorks-Mate-Moving-R12"
MIN_DEPTH_M = .015
MAX_DEPTH_M = .020


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def same(a, b):
    return isclose(a, b, rel_tol=1e-12, abs_tol=1e-13)


def put_number(data, offset, old, new):
    require(same(struct.unpack_from("<d", data, offset)[0], old), f"Unexpected scalar at {offset}")
    struct.pack_into("<d", data, offset, new)


def move_pose(angle):
    c, s = cos(angle), sin(angle)
    return (1,0,0,0,c,s,0,-s,c,0,0,.025,1)


def assembly_bounds(angle, moving_depth):
    c, s = cos(angle), sin(angle)
    return (-.012, -.012*c-moving_depth*s, 0, .012, max(.010, .012*c),
            .025+.012*s+moving_depth*c)


def numbers(text):
    return tuple(map(float, text.split()))


def equal_fields(a, b):
    return len(a) == len(b) and all(same(x,y) for x,y in zip(a,b))


def formatted(values):
    return " ".join(f"{x:.16g}" for x in values)


def patch_xml(data, old, new, stamp, depth):
    xml = ET.fromstring(data)
    refs = [item for item in xml.iter() if item.tag.endswith("}swReference")]
    require(len(refs) == 2 and {item.get("swName") for item in refs} == {FIXED, MOVING}, "Unexpected component tree")
    fixed, moving = sorted(refs, key=lambda item: item.get("swName"))
    require(numbers(fixed.get("swTransform")) == (1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1), "Fixed component moved")
    old_transform = moving.get("swTransform")
    old_xml_pose = move_pose(old)
    require(equal_fields(numbers(old_transform), (*old_xml_pose[:3],0,*old_xml_pose[3:6],0,
                                                  *old_xml_pose[6:9],0,*old_xml_pose[9:])), "Moving component pose differs")
    require(moving.get("swTransformStamp") == str(stamp), "Transform stamp disagrees with configuration")
    models = [item for item in xml.iter() if item.tag.endswith("}swModel")]
    assembly, = [item for item in models if list(item) == refs]
    moving_model, = [item for item in models if item.get("id") == moving.get("swModelRef")]
    require(moving_model.get("swName") == MOVING, "Unexpected moving component model")
    moving_box = moving_model.get("swBoundingBox")
    moving_bounds = numbers(moving_box)
    require(len(moving_bounds) == 6 and equal_fields(moving_bounds[:5], (-.012,-.012,0,.012,.012))
            and MIN_DEPTH_M <= moving_bounds[5] <= MAX_DEPTH_M, "Unexpected moving component bounds")
    old_depth = moving_bounds[5]
    new_depth = old_depth if depth is None else depth
    require(MIN_DEPTH_M <= new_depth <= MAX_DEPTH_M, "Moving component depth must be between 15 and 20 mm")
    bbox = assembly.get("swBoundingBox")
    require(equal_fields(numbers(bbox), assembly_bounds(old, old_depth)), "Unexpected assembly bounds")
    new_pose = move_pose(new)
    new_transform = formatted((*new_pose[:3],0,*new_pose[3:6],0,*new_pose[6:9],0,*new_pose[9:]))
    old_span = f'swTransform="{old_transform}" swTransformStamp="{stamp}"'.encode("ascii")
    new_span = f'swTransform="{new_transform}" swTransformStamp="{stamp+1}"'.encode("ascii")
    old_box = f'swBoundingBox="{bbox}"'.encode("ascii")
    new_box = f'swBoundingBox="{formatted(assembly_bounds(new, new_depth))}"'.encode("ascii")
    require(data.count(old_span) == data.count(old_box) == 1, "Ambiguous placement or bounds")
    output = data.replace(old_span,new_span).replace(old_box,new_box)
    if not same(old_depth, new_depth):
        old_moving_box = f'swBoundingBox="{moving_box}"'.encode("ascii")
        new_moving_box = f'swBoundingBox="{formatted((*moving_bounds[:5], new_depth))}"'.encode("ascii")
        require(output.count(old_moving_box) == 1, "Ambiguous moving component bounds")
        output = output.replace(old_moving_box, new_moving_box)
        moving_file, = [item for item in xml.iter() if item.tag.endswith("}swFile")
                        and item.get("id") == moving_model.get("swFileRef")]
        old_path = moving_file.get("swPath")
        leaf = MOVING + ".SLDPRT"
        require(moving_file.get("swDocType") == "PART" and old_path.replace("\\", "/").split("/")[-1] == leaf,
                "Unexpected filename for moving component")
        old_reference = ('swPath="' + escape(old_path, {'"': '&quot;'}) + '"').encode("utf-8")
        require(output.count(old_reference) == 1, "Ambiguous moving component path")
        output = output.replace(old_reference, f'swPath="./{leaf}"'.encode("ascii"))
    return output


def class_position(data, name):
    marker = b"\xff\xff\x01\x00" + struct.pack("<H", len(name)) + name
    require(data.count(marker) == 1, f"Expected a unique native class {name!r}")
    return data.index(marker)


def angle_positions(mates):
    require(mates[4:6] == b"\x02\x00" and class_position(mates, b"moMateCoincident") == 6,
            "Unexpected angle mate layout")
    declaration, display, dimension, parameter, favorite = (
        class_position(mates, name) for name in (
            b"moMatePlanarAngleDim_c", b"moDisplayAngularDim_c", b"AngleDim_c",
            b"moAngleParameter_c", b"moFavoriteHandle_c"))
    require(declaration < display < dimension < parameter and favorite == parameter + 605,
            "Unexpected driving angle class order")
    parameter += 6
    require(mates[parameter+24:parameter+28] == b"D\x001\x00"
            and mates[parameter+42:parameter+50] == b"\0\0\xff\xfe\xff\0\0\0",
            "Missing driving D1 angle parameter")
    return parameter + 50, parameter + 587


def pose_position(config, angle):
    expected = move_pose(angle)
    z = re.escape(struct.pack("<d", expected[11]))
    candidates = []
    for hit in re.finditer(z, config):
        start = hit.start() - 88
        if 0 <= start and start + 104 <= len(config):
            fields = struct.unpack_from("<13d", config, start)
            if equal_fields(fields, expected):
                candidates.append(start)
    require(len(candidates) == 1, "Expected one exact moving component pose")
    pose = candidates[0]
    require(len(config) - pose == 23982 and class_position(config, b"moUnitComponent_c") == pose + 2112,
            "Unexpected configuration layout around the moving transform")
    return pose


def edit_streams(archive, new, depth=None):
    mates = bytearray(archive.streams[MATES].expanded)
    positions = angle_positions(mates)
    old, = struct.unpack_from("<d", mates, positions[0])
    require(radians(30)-1e-13 <= old <= radians(45)+1e-13 and radians(30) <= new <= radians(45),
            "The witnessed angular interval is 30 to 45 degrees")
    for offset in positions:
        put_number(mates,offset,old,new)
    config = bytearray(archive.streams[CONFIG].expanded)
    pose = pose_position(config, old)
    stamp_at = pose + 224
    stamp, = struct.unpack_from("<I", config, stamp_at)
    for index, (original, value) in enumerate(zip(move_pose(old), move_pose(new))):
        put_number(config, pose + 8*index, original, value)
    struct.pack_into("<I", config, stamp_at, stamp+1)
    xml = patch_xml(archive.streams[XML].expanded, old, new, stamp, depth)
    return {MATES: bytes(mates), CONFIG: bytes(config), XML: xml}


def write_assembly(source, target, degrees, *, moving_depth_mm=None):
    helper = Path(__file__).resolve().parents[1] / "standalone-feature-writer.py"
    api = run_path(str(helper))
    archive = api["read_archive"](source)
    depth = None if moving_depth_mm is None else moving_depth_mm / 1000
    streams = edit_streams(archive, radians(degrees), depth)
    data = api["rewrite_archive"](archive,streams,relocate=True)
    with target.open("xb") as destination:
        destination.write(data)
    return len(data)


def deny(event, _args):
    if event.startswith(("subprocess.", "socket.", "ctypes.", "winreg.", "os.exec", "os.spawn")):
        raise RuntimeError(f"External operation blocked: {event}")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("target",type=Path)
    parser.add_argument("degrees",type=float)
    args = parser.parse_args()
    sys.addaudithook(deny)
    print(write_assembly(args.source, args.target, args.degrees))

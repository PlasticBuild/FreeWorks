# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author a native grid assembly and its two editable parts from FreeCAD."""

from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re
from struct import pack_into, unpack_from

from . import native_assembly_mate_records as records, native_fresh_grid, native_grid_assembly_axis as axis
from .native_complex_assembly_records import CONFIG, HEADER, MANAGER, MATES, TREE, bindings, codecs, equal, require, wide, xml_attr
from .native_grid_assembly import _pattern_cell
from .native_linear_grid_save import Grid


_DATA = Path(__file__).with_name("native_trial") / "grid"
_ASSEMBLY = _DATA / "Notch-Mate.bin"
_PIN = _DATA / "mating-pin-partition.bin"
_ASSEMBLY_HASH = "72b1713750b2448e31ab904f6ae82f8178dccd4798fe0d60561791304722f7b1"
_PIN_HASH = "db784014f4a9b212eb7b005a53e51b15a76ac5cfd691a2d04ce066cc23263626"
_BASE = Grid((4, 3), (.026, .0145), .05625, False)
_ORIGINAL_ASSEMBLY, _ORIGINAL_GRID, _ORIGINAL_PIN = "Notch-Mate", "P05_patterns_mirror", "Count-Mate-Pin"


def candidate(doc):
    from swstyle import asmcore

    if doc.Meta.get("FreeWorksSourceKind"):
        return False
    assembly = asmcore.assembly_of(doc)
    return assembly is not None and any(
        native_fresh_grid.grid_body(link.LinkedObject)
        for link in asmcore.components(assembly) if link.TypeId == "App::Link" and link.LinkedObject is not None)


def _name(value):
    require(value and value.strip(" .") == value and value.isprintable()
            and not any(char in value for char in '\\/:*?"<>|@'),
            "Use a printable assembly, part or mate name without path or occurrence markers")
    return value


def _checked(path, digest):
    data = path.read_bytes()
    require(sha256(data).hexdigest() == digest, f"The packaged native layout failed validation in {path.name}")
    return data


@lru_cache(maxsize=1)
def _starter():
    from .assembly import read_tree
    from .sldtree.container import read_streams

    data = _checked(_ASSEMBLY, _ASSEMBLY_HASH)
    _, streams = read_streams(data)
    mate, = records.decode_single_concentric(streams[MATES], read_tree(str(_ASSEMBLY)))
    return data, mate


def _retitle(payload, leaf, grid_name, pin_name, mate_name):
    reader, build = codecs()
    streams = {name: item.expanded for name, item in reader["parse_archive"](payload).streams.items()}
    title = Path(leaf).stem
    strings = {_ORIGINAL_ASSEMBLY + ".SLDASM": leaf, _ORIGINAL_ASSEMBLY: title,
               "New-notch-concentric": mate_name}
    for original, chosen in ((_ORIGINAL_GRID, grid_name), (_ORIGINAL_PIN, pin_name)):
        strings.update({original: chosen, f"{original}-1": f"{chosen}-1",
                        f"{original}.SLDPRT": f"{chosen}.SLDPRT",
                        f"{original}-1@{_ORIGINAL_ASSEMBLY}": f"{chosen}-1@{title}"})
    words = {wide(old): wide(new) for old, new in strings.items()}
    records_to_rename = re.compile(b"|".join(map(re.escape, words)))
    for name in (MANAGER, HEADER, MATES, CONFIG):
        original = streams[name]
        renamed = records_to_rename.sub(lambda match: words[match[0]], original)
        if name == CONFIG:
            boundary = 22 + unpack_from("<I", original, 18)[0]
            require(unpack_from("<I", original, boundary)[0] == len(original) - boundary - 4
                    and not records_to_rename.search(original, boundary), "Unexpected native configuration name records")
            framed = bytearray(renamed)
            pack_into("<I", framed, 18, boundary - 22 + len(renamed) - len(original))
            renamed = bytes(framed)
        streams[name] = renamed

    xml = streams[TREE]
    for file_id, model_id, previous, chosen, ext in (
            ("3", "2", _ORIGINAL_ASSEMBLY, title, ".SLDASM"),
            ("6", "5", _ORIGINAL_GRID, grid_name, ".SLDPRT"),
            ("9", "8", _ORIGINAL_PIN, pin_name, ".SLDPRT")):
        name = leaf if file_id == "3" else chosen + ext
        xml = xml_attr(xml, b"swFile", file_id, b"swPath", previous + ext, name)
        xml = xml_attr(xml, b"swModel", model_id, b"swName", previous, chosen)
    for identity, previous, chosen in (("24", _ORIGINAL_GRID, grid_name), ("25", _ORIGINAL_PIN, pin_name)):
        for attr in (b"swName", b"swComponentName"):
            xml = xml_attr(xml, b"swReference", identity, attr, previous, chosen, identity_name=b"swID")
    streams[TREE] = xml_attr(xml, b"swConfiguration", "1", b"swReference", _ORIGINAL_ASSEMBLY, title)
    return build(streams)


def _face(reference, component, radius):
    from Part import Cylinder

    owner, subs = reference
    require(owner == component and bool(subs) and len(set(subs)) == 1 and subs[0].startswith("Face"),
            "Select one cylindrical face on each directly linked part")
    surface = component.LinkedObject.Shape.getElement(subs[0]).Surface
    require(isinstance(surface, Cylinder) and abs(surface.Radius - radius) < 1e-7
            and abs(abs(surface.Axis.z) - 1.) < 1e-9, "The mate must select the measured axial cylinder")
    return surface


def _live_assembly(doc, base_mate):
    from FreeCAD import Vector
    from swstyle import asmcore
    from .native_export import _cylinder_dimensions

    assembly = asmcore.assembly_of(doc)
    links = tuple(asmcore.components(assembly))
    require(len(links) == 2 and assembly.Placement.isIdentity() and not assembly.ExpressionEngine
            and all(link.TypeId == "App::Link" and link in assembly.Group and link.LinkedObject is not None
                    and link.ScaleVector == Vector(1, 1, 1) and not link.ExpressionEngine for link in links),
            "Use two direct unscaled links in an assembly at the origin")
    stock, = (item for item in links if native_fresh_grid.grid_body(item.LinkedObject))
    pin, = (item for item in links if item != stock)
    grid_name, pin_name = (_name(link.LinkedObject.Label) for link in (stock, pin))
    require(grid_name.casefold() != pin_name.casefold()
            and all(link.Label in (link.LinkedObject.Label + "<1>", link.Name) for link in links),
            "Keep one occurrence of each distinctly named native part")
    require(all(not getattr(link.LinkedObject, "FwSourceFile", "") and link.LinkedObject.Placement.isIdentity()
                for link in links)
            and stock.Placement.isIdentity() and set(asmcore.grounded(assembly)) == {stock},
            "Ground the new grid at the origin and link two locally modeled parts")
    group = asmcore.joint_group(assembly)
    mates = asmcore.mates(assembly)
    require(len(mates) == 1 and len(group.Group) == 2 and set(assembly.Group) <= {group, *links, *group.Group},
            "Use one active concentric mate with the grounded plate")
    joint, = mates
    require(asmcore.mate_type(joint) == "Concentric" and not joint.Suppressed
            and not getattr(joint, asmcore.LOCK_PROP, False) and not joint.ExpressionEngine
            and joint.Offset1.isIdentity() and joint.Offset2.isIdentity() and asmcore.satisfied(joint),
            "Use a solved unlocked concentric mate with zero connector offsets")
    refs = {ref[0]: ref for ref in (joint.Reference1, joint.Reference2)}
    require(refs.keys() == set(links), "The concentric mate must connect the two original parts")
    plate_face, pin_face = _face(refs[stock], stock, 4.), _face(refs[pin], pin, 3.)
    pin_body = pin.LinkedObject
    require(_cylinder_dimensions(pin_body) == (3., 15.) and pin_face.Center.cross(Vector(0, 0, 1)).Length < 1e-7,
            "Use a 3 mm radius by 15 mm driving pin centered on its body axis")
    grid_values = native_fresh_grid.measure_body(stock.LinkedObject)
    cell = _pattern_cell(_BASE, base_mate.references[0])
    centers = grid_values.centers()
    require(cell in centers, "Keep the mated pattern cell on the stock")
    xy = centers[cell]
    pose = pin.Placement
    require(all(abs(value * 1000 - measured) < 1e-7
                for coordinates in (plate_face.Center, pose.Base) for value, measured in zip(xy, (coordinates.x, coordinates.y)))
            and (pose.Rotation.multVec(Vector(0, 0, 1)) - Vector(0, 0, -1)).Length < 1e-9,
            "Mate the pin downward to the first copied row and column")
    rotation = tuple(round(value, 15) for direction in (Vector(1, 0, 0), Vector(0, 1, 0), Vector(0, 0, 1))
                     for value in (*pose.Rotation.multVec(direction), 0.))
    transform = (*rotation, *xy, pose.Base.z / 1000, 1.)
    return stock.LinkedObject, pin_body, grid_values, grid_name, pin_name, _name(joint.Label), xy, transform


def write(doc, staged, target):
    from .assembly import read_tree
    from .native_assembly_mate_restore import flat_grounding
    from .native_export import _author_cylinder
    from .native_linear_grid_save import verify_member
    from .sldtree.container import read_streams

    _name(target.stem)
    template, mate = _starter()
    stock, pin, values, grid_name, pin_name, label, xy, transform = _live_assembly(doc, mate)
    part = staged.with_name(grid_name + ".SLDPRT")
    part.write_bytes(native_fresh_grid.build_part(part.name, values))
    verify_member(stock, part, values)
    _author_cylinder(pin, staged.with_name(pin_name + ".SLDPRT"), partition=_checked(_PIN, _PIN_HASH))

    updated = axis.rewrite(template, mate, xy, stock_sizes=(_BASE.plate_size, values.plate_size), pin_pose=transform)
    staged.write_bytes(_retitle(updated, target.name, grid_name, pin_name, label))
    root = read_tree(str(staged))
    _, streams = read_streams(staged.read_bytes())
    bound, = records.decode_single_concentric(streams[MATES], root)
    _, _, occurrences = bindings(streams[TREE])
    require(flat_grounding(streams, root) == ((24, grid_name + "-1"),)
            and bound.name == label and bound.native_id == mate.native_id
            and tuple(item.part for item in bound.references) == (part.name, pin_name + ".SLDPRT")
            and all(equal(item.point_m[:2], xy) for item in bound.references)
            and equal(tuple(map(float, occurrences["25"].attrib["swTransform"].split())), transform),
            "The authored assembly failed grounding, placement or mate readback")

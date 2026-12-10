# SPDX-License-Identifier: LGPL-2.1-or-later
"""Standalone import/export of the measured empty and offset XY assembly layouts."""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from runpy import run_path
from struct import unpack_from

import FreeCAD as App

from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.container import read_streams


ROOT_NAMES = (
    ("Comments", 9), ("Favorites", 21), ("History", 22), ("Selection Sets", 23),
    ("Sensors", 20), ("Live Section Planes", 10), ("Design Binder", 8),
    ("Annotations", 2), ("Notes", 17), ("Notes1___EndTag___", 18),
    ("Markups", 19), ("Equations", 16), ("Front Plane", 3), ("Top Plane", 4),
    ("Right Plane", 5), ("Origin", 6),
)
CONFIG_PREFIX = "Contents/Config-"
CONFIG = CONFIG_PREFIX + "0"
MARKER = "FreeWorksNativeAssemblyLayout"


@dataclass(frozen=True)
class Layout:
    datum_name: str | None = None
    datum_mm: float | None = None


def read_layout(path):
    kind, streams = read_streams(Path(path).read_bytes())
    if not _has_assembly_history(kind, streams):
        return None
    layout = _read_layout(streams)
    if layout is None and _has_additional_history(streams):
        raise ValueError("This componentless SOLIDWORKS assembly contains unsupported editable features")
    return layout


def read_template(path):
    kind, streams = read_streams(Path(path).read_bytes())
    if not _has_assembly_history(kind, streams) or not _has_template_mode(streams):
        raise ValueError("Expected a genuine native SOLIDWORKS assembly template")
    layout = _read_layout(streams)
    if layout != Layout():
        raise ValueError("The standalone template reader supports the measured empty assembly template")
    return layout


def _has_assembly_history(kind, streams):
    return kind == "modern" and "_MO_VERSION_17000/History" in streams


def _has_template_mode(streams):
    definition = streams.get("Contents/Definition", b"")
    # In both native and generated Definition variants the template mode
    # field is in the record immediately before the BOM manager declaration.
    positions = [at for at, name in read_classes(definition) if name == "moBomInfoMgr_c"]
    mode_record = b"\0" * 6 + b"\1" + b"\0" * 15 + b"\xff" * 8 + b"\x35\x20\x01\0\0"
    return (len(positions) == 1 and positions[0] >= len(mode_record)
            and definition[positions[0] - len(mode_record):positions[0]] == mode_record)


def _has_additional_history(streams):
    config_classes = read_classes(streams.get(CONFIG, b""))
    if config_classes[:1] != [(0, "moAssembly_c")]:
        return False
    if any(name in {"moReference_c", "moCompInstance_c"} for _, name in config_classes):
        return False
    if _has_extra_configuration_or_geometry(streams):
        return True
    history = streams.get(CONFIG + "-ResolvedFeatures", b"")
    if len(history) >= 6 and unpack_from("<IH", history)[1] > 16:
        return True
    return any(name.object_id is not None and name.object_id >= 24 for name in read_names(history))


def _has_extra_configuration_or_geometry(streams):
    return any((name != CONFIG and name.startswith(CONFIG_PREFIX)
                and name[len(CONFIG_PREFIX):].isdigit())
               or (name.endswith("/Partition") and payload)
               for name, payload in streams.items())


def _read_layout(streams):
    if _has_extra_configuration_or_geometry(streams):
        return None
    config = streams.get(CONFIG, b"")
    classes = read_classes(config)
    if (classes[:2] != [(0, "moAssembly_c"), (30, "moNodeName_c")]
            or len(config) <= 51 or config[48:51] != b"\xff\xfe\xff" or any(
                name in {"moReference_c", "moCompInstance_c"} for _, name in classes)):
        return None
    config_size_without_title = len(config) - 2 * config[51]
    mates = streams.get(CONFIG + "-MatesList")
    if mates is not None and (len(mates) != 6 or mates[4:] != b"\0\0"):
        return None

    history = streams.get(CONFIG + "-ResolvedFeatures", b"")
    if len(history) < 5292:
        return None
    history_map = unpack_from("<IH", history)
    names = read_names(history)
    roster = [(name.value, name.object_id) for name in names]
    if tuple(roster[:len(ROOT_NAMES)]) != ROOT_NAMES or roster[-1] != ("Mates", 11):
        return None
    additional = roster[len(ROOT_NAMES):-1]
    if (not additional and history_map == (91, 16) and len(history) == 5292
            and config_size_without_title == 23455):
        return Layout()
    if (history_map != (93, 17) or config_size_without_title != 23733 or len(additional) != 2
            or additional[0][1] != 25 or additional[1] != ("D1", None)):
        return None
    return _read_datum(history, names, additional[0][0])


def _read_datum(history, names, label):
    feature, dimension = names[-3:-1]
    # Saving in SOLIDWORKS may discard entries from the History folder and
    # renumber subsequent CArchive classes. Both default planes reuse the
    # declaration for Front Plane, as does the supported offset plane.
    plane_tokens = [unpack_from("<H", history, named.offset - 2)[0]
                    for named in (names[13], names[14], feature)]
    if len(set(plane_tokens)) != 1 or not plane_tokens[0] & 0x8000:
        return None
    classes = read_classes(history)
    typed_fields = [name for at, name in classes if feature.offset < at < dimension.offset]
    if typed_fields != ["moFaceRefPlnData_c", "moDisplayDistanceDim_c", "moFeatureDimHandle_c",
                        "ParallelPlaneDistanceDim_c", "moLengthParameter_c"]:
        return None
    scalars = read_scalars(history, [dimension])
    if len(scalars) != 1 or scalars[0].object_id != 24:
        return None
    distance = scalars[0].value
    face = next(at for at, name in classes if at > feature.offset and name == typed_fields[0])
    if face + 260 >= len(history):
        return None
    if (not 0 < distance < .100
            or unpack_from("<6d", history, face + 24) != (0, 0, distance, 0, 0, 1)
            or unpack_from("<d", history, face - 22) != (distance,)
            or unpack_from("<d", history, face + 89) != (-distance,)
            or unpack_from("<I", history, face + 256) != (3,)):
        return None
    return Layout(label, distance * 1000)


def xy_plane(assembly):
    # Native SOLIDWORKS Front Plane and the FreeCAD XY datum occupy the same plane.
    return next(obj for obj in assembly.Origin.OriginFeatures
                if obj.TypeId == "App::Plane" and obj.Name.startswith("XY_Plane"))


def open_into(assembly, path, layout):
    doc = assembly.Document
    if layout.datum_mm is not None:
        datum = assembly.newObject("Part::DatumPlane", "Plane")
        datum.Label = layout.datum_name
        datum.AttachmentSupport = [(xy_plane(assembly), [""])]
        datum.MapMode = "ObjectXY"
        datum.AttachmentOffset = App.Placement(App.Vector(0, 0, layout.datum_mm), App.Rotation())
    if path is not None:
        doc.Meta = {**doc.Meta, "FreeWorksSource": str(Path(path).resolve()),
                    "FreeWorksSourceKind": Path(path).suffix.lower().lstrip("."),
                    MARKER: "empty-or-offset-xy-v17000"}
    doc.recompute()
    return doc


def layout_to_save(doc):
    assemblies = [obj for obj in doc.RootObjects if obj.TypeId == "Assembly::AssemblyObject"]
    if len(assemblies) != 1:
        return None
    assembly = assemblies[0]
    from swstyle import asmcore
    if asmcore.components(assembly):
        return None
    if doc.Meta.get("FreeWorksSourceKind") and doc.Meta.get(MARKER) != "empty-or-offset-xy-v17000":
        return None
    if doc.RootObjects != [assembly] or not _identity(assembly.Placement) or assembly.ExpressionEngine:
        raise ValueError("Expected one assembly at the origin with only its own history")
    group, = [obj for obj in assembly.Group if obj.TypeId == "Assembly::JointGroup"]
    if group.Group:
        raise ValueError("A componentless assembly may not contain mates")
    datum_objects = [obj for obj in assembly.Group if obj != group]
    if not datum_objects:
        return Layout()
    if len(datum_objects) != 1 or datum_objects[0].TypeId != "Part::DatumPlane":
        raise ValueError("Expected one editable reference plane")
    datum = datum_objects[0]
    attachment = datum.AttachmentSupport
    if (len(attachment) != 1 or attachment[0][0] != xy_plane(assembly)
            or any(attachment[0][1]) or datum.MapMode not in {"ObjectXY", "FlatFace"}
            or datum.MapReversed or datum.ExpressionEngine):
        raise ValueError("Expected a reference plane parallel to the assembly XY datum")
    offset = datum.AttachmentOffset
    if not _identity(offset, offset.Base.z) or not _identity(datum.Placement, offset.Base.z):
        raise ValueError("Expected an offset along the assembly's positive Z axis")
    if not isfinite(offset.Base.z) or not 0 < offset.Base.z < 100:
        raise ValueError("The datum offset must be positive and less than 100 mm")
    return Layout(datum.Label, offset.Base.z)


def _identity(placement, z=0):
    return ((placement.Base - App.Vector(0, 0, z)).Length < 1e-7
            and placement.Rotation.isSame(App.Rotation(), 1e-7))


def writer_path():
    packaged = Path(__file__).with_name("native_trial") / "cylinder_core" / "assembly-native-core" / "write-assembly.py"
    if packaged.is_file():
        return packaged
    return Path(__file__).resolve().parent.parent.parent.parent / "write-assembly.py"


def write_layout(target, layout):
    writer = run_path(str(writer_path()))
    writer["write_assembly"](target, datum_mm=layout.datum_mm, datum_name=layout.datum_name)

"""Generate COMPINSTANCETREE for the measured two-part native angle assembly."""

from argparse import ArgumentParser
from dataclasses import dataclass
from math import radians
from pathlib import Path, PureWindowsPath
from runpy import run_path
from xml.etree.ElementTree import Element, SubElement, tostring


HERE = Path(__file__).resolve().parent
ANGLE = run_path(str(HERE.parents[2] / "assembly" / "standalone-angle-mate-writer.py"))
INDEX = "swXmlContents/COMPINSTANCETREE"
NAMESPACE = "http://www.solidworks.com/sw2003/schema"
PART_CONFIGURATION_FLAGS = "-2143288960"
ASSEMBLY_CONFIGURATION_FLAGS = "-2147221120"
DEFAULT = "Default"
FIXED_TRANSFORM = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)


@dataclass(frozen=True)
class RevisionStamps:
    assembly: int
    fixed_model: int
    moving_model: int
    fixed_transform: int = 102
    moving_transform: int = 102


RESAVE_30 = RevisionStamps(107, 162, 204)
RESAVE_45 = RevisionStamps(109, 190, 232, moving_transform=103)


@dataclass(frozen=True)
class Component:
    path: PureWindowsPath
    ordinal: int
    object_id: int
    radius: float
    depth: float
    model_stamp: int
    transform_stamp: int
    transform: tuple[float, ...]

    @property
    def reference_id(self):
        return self.ordinal * 3 + 4

    @property
    def model_id(self):
        return self.reference_id + 1

    @property
    def file_id(self):
        return self.model_id + 1

    @property
    def title(self):
        return self.path.stem

    def bounds(self):
        return (-self.radius, -self.radius, 0, self.radius, self.radius, self.depth)


def number_list(values):
    return ANGLE["formatted"](values)


def file_record(parent, identifier, kind, timestamp, path):
    SubElement(parent, "swFile", id=str(identifier), swDocType=kind, swCreationTime=str(timestamp),
               swPath=str(path))


def model_record(parent, identifier, name, stamp, flags, file_id, bounds, **extra):
    return SubElement(parent, "swModel", id=str(identifier), swName=name, swConfigurationName=DEFAULT,
                      swConfigurationId="0", swLastModifiedStamp=str(stamp), swConfigurationFlags=flags,
                      swFileRef=str(file_id), swBoundingBox=number_list(bounds), **extra)


def instance_record(parent, item):
    SubElement(parent, "swReference", id=str(item.reference_id), swName=item.title, swReferenceNumber="1",
               swComponentReference="", swComponentName=item.title, swID=str(item.object_id),
               swIsVirtualComponent="NO", swConfigurationId="0", swConfigurationName=DEFAULT,
               swDisplayMode="6", swHlrDisplayQuality="1", swSuppressed="NO", swHidden="NO",
               swEdgesInShadedMode="NO", swFlexible="NO", swExcludeFromBOM="NO", swZone="NO",
               swModelRef=str(item.model_id), swTransform=number_list(item.transform),
               swTransformStamp=str(item.transform_stamp))


def encode_component_tree(assembly_path, fixed_path, moving_path, angle_degrees, *, stamps=RESAVE_30,
                          moving_depth=.015, assembly_created=1795860289, part_created=1795852175):
    """Build the component tree and matching default display state from native identities."""
    assembly, fixed, moving = map(PureWindowsPath, (assembly_path, fixed_path, moving_path))
    if assembly.suffix.casefold() != ".sldasm" or any(
            path.suffix.casefold() != ".sldprt" for path in (fixed, moving)) or fixed == moving:
        raise ValueError("Expected one assembly path and two distinct part paths")
    if not 30 <= angle_degrees <= 45 or not .015 <= moving_depth <= .020:
        raise ValueError("Angle or mover depth is outside the measured component layout")
    angle = radians(angle_degrees)
    compact = ANGLE["move_pose"](angle)
    moving_matrix = (*compact[:3], 0, *compact[3:6], 0, *compact[6:9], 0, *compact[9:])
    components = (
        Component(fixed, 0, 24, .010, .015, stamps.fixed_model, stamps.fixed_transform, FIXED_TRANSFORM),
        Component(moving, 1, 25, .012, moving_depth, stamps.moving_model, stamps.moving_transform, moving_matrix),
    )
    return build_component_tree(assembly, components, ANGLE["assembly_bounds"](angle, moving_depth), stamps.assembly,
                                assembly_created=assembly_created, part_creations=(part_created, part_created))


def build_component_tree(assembly, components, bounds, assembly_stamp, *, assembly_created, part_creations):
    """Serialize the configured assembly and its resolved component occurrences."""
    root = Element("swSolidWorks", xmlns=NAMESPACE, swObjCount="11", swVersion="17000")
    files = SubElement(root, "swHeader", swObjCount="3")
    file_record(files, 3, "ASSEMBLY", assembly_created, assembly)
    for item, created in zip(components, part_creations, strict=True):
        file_record(files, item.file_id, "PART", created, item.path)
    models = SubElement(root, "swModelList", swObjCount="3")
    for item in components:
        model_record(models, item.model_id, item.title, item.model_stamp, PART_CONFIGURATION_FLAGS,
                     item.file_id, item.bounds())
    assembly_model = model_record(models, 2, assembly.stem, assembly_stamp, ASSEMBLY_CONFIGURATION_FLAGS, 3, bounds,
                                  swAssemblyFeatureEffectedComponents="")
    for item in components:
        instance_record(assembly_model, item)
    configs = SubElement(root, "swConfigurationList", swObjCount="1")
    config = SubElement(configs, "swConfiguration", id="1", swName=DEFAULT, swID="0",
                        swReference=assembly.stem, swMostRecentConfiguration="YES",
                        swConfigurationNeedsUpdate="NO", swDefeatureConfiguration="NO", swModelRef="2")
    states = SubElement(config, "swDisplayStateList", id="10",
                        swCompNameList="".join(f"{item.object_id}," for item in components))
    SubElement(states, "swDisplayState", id="11", swDisplayStateName="Display State-1",
               swShowState="Yes," * len(components))
    SubElement(root, "swExtFeatureList", swObjCount="0")
    return (b'<?xml version="1.0" encoding="UTF-8"?>\r\n' +
            tostring(root, encoding="utf-8").replace(b" />", b"/>") + b"\r\n")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("assembly_path", "fixed_path", "moving_path"):
        parser.add_argument(name)
    parser.add_argument("output", type=Path)
    parser.add_argument("--angle", type=float, choices=(30,45), default=30)
    args = parser.parse_args()
    stamps = RESAVE_30 if args.angle == 30 else RESAVE_45
    generated = encode_component_tree(args.assembly_path, args.fixed_path, args.moving_path,
                                      args.angle, stamps=stamps)
    with args.output.open("xb") as file:
        file.write(generated)

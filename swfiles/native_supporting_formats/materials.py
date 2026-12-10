"""Read and edit scalar densities while retaining the native material database."""

from dataclasses import dataclass
from math import isfinite
from xml.etree import ElementTree

from . import xml_fields


LIMIT = 8*1024*1024
_ROOT = "http://www.solidworks.com/sldmaterials materials"
_SCALARS = {"DENS":0,"EX":1,"NUXY":2}


@dataclass(frozen=True)
class Material:
    name: str
    classification: tuple[str,...]
    density: float
    modulus: float | None
    poisson_ratio: float | None


def _parse(raw):
    stack,classes,entries,offsets = [],[],[],[]
    current = None

    def start(tag,attrs,offset):
        nonlocal current
        stack.append(tag)
        if len(stack) == 1:
            if tag != _ROOT or attrs.get("version") != "2008.03":
                raise ValueError("Expected a measured SOLIDWORKS 2008.03 material database")
            return
        if tag == "classification" and all(name == "classification" for name in stack[1:]):
            name = attrs.get("name")
            if not name:
                raise ValueError("Material classification must have a name")
            classes.append(name)
        elif tag == "material" and classes and len(stack) == len(classes)+2:
            name = attrs.get("name")
            if not name:
                raise ValueError("The material must have a name")
            current = [name,[None,None,None],None]
        elif current is not None and tag in _SCALARS and stack[-3:-1] == ["material","physicalproperties"]:
            where = _SCALARS[tag]
            value = float(attrs.get("value","nan"))
            if current[1][where] is not None or not isfinite(value) or (tag == "DENS" and value <= 0):
                raise ValueError("Expected one finite value for each scalar material field and positive density")
            current[1][where] = value
            if tag == "DENS":
                current[2] = offset

    def end(tag):
        nonlocal current
        if tag == "material" and current is not None and len(stack) == len(classes)+2:
            if current[2] is not None:
                entries.append(Material(current[0],tuple(classes),*current[1]))
                offsets.append(current[2])
            current = None
        elif tag == "classification" and len(stack) == len(classes)+1:
            classes.pop()
        stack.pop()

    xml_fields.parse(raw,start,end)
    keys = [(item.classification,item.name) for item in entries]
    if not entries or len(set(keys)) != len(keys):
        raise ValueError("Expected unique classified materials with editable mass density")
    return tuple(entries),offsets


def read(raw):
    return _parse(raw)[0]


def encode(entries):
    """Create a scalar material database from editable fields in SI units."""
    entries = tuple(entries)
    if not entries or len({entry.name.casefold() for entry in entries}) != len(entries):
        raise ValueError("Provide at least one material and use unique material names")
    root = ElementTree.Element("mstns:materials", {"xmlns:mstns": _ROOT.split()[0], "version": "2008.03"})
    # The stock schema requires a curve even when all materials use scalars.
    curve = ElementTree.SubElement(root, "curves", id="unused_curve")
    ElementTree.SubElement(curve, "point", x="0", y="0")
    ElementTree.SubElement(curve, "point", x="1", y="1")
    groups = {}
    ordered = {}
    for index, entry in enumerate(entries, 100001):
        if not entry.name.strip() or len(entry.classification) != 1 or not entry.classification[0].strip():
            raise ValueError("Each new material needs a name and one classification")
        modulus, poisson = entry.modulus, entry.poisson_ratio
        if not isfinite(entry.density) or entry.density <= 0:
            raise ValueError("Mass density must be finite and positive in kg/m³")
        if modulus is not None and (not isfinite(modulus) or modulus <= 0):
            raise ValueError("Young's modulus must be finite and positive in pascals")
        if poisson is not None and not -1 < poisson < .5:
            raise ValueError("Poisson's ratio must be between -1 and 0.5")
        shear = modulus / (2 * (1 + poisson)) if modulus is not None and poisson is not None else None
        if shear is not None and not isfinite(shear):
            raise ValueError("The calculated shear modulus is too large")
        category, = entry.classification
        if category not in groups:
            groups[category] = ElementTree.SubElement(root, "classification", name=category)
            ordered[category] = []
        ordered[category].append(entry)
        material = ElementTree.SubElement(groups[category], "material", name=entry.name, matid=str(index))
        properties = ElementTree.SubElement(material, "physicalproperties")
        for tag, label, value in (("EX", "Elastic modulus", modulus), ("NUXY", "Poisson's ratio", poisson),
                                  ("GXY", "Shear modulus", shear), ("DENS", "Mass density", entry.density)):
            if value is not None:
                ElementTree.SubElement(properties, tag, displayname=label, value=format(value, ".17g"))
    ElementTree.indent(root)
    data = ElementTree.tostring(root, encoding="utf-16", xml_declaration=True)
    if len(data) > LIMIT or read(data) != tuple(item for category in ordered.values() for item in category):
        raise ValueError("The new material database failed exact readback")
    return data


def update(raw,expected):
    original,offsets = _parse(raw)
    if len(expected) != len(original):
        raise ValueError("Native material Save As supports editing original density values only")
    changes = []
    for material,revised,offset in zip(original,expected,offsets,strict=True):
        if not isfinite(revised.density) or revised.density <= 0:
            raise ValueError("Mass density must be finite and positive in kg/m³")
        if revised.density != material.density:
            changes.append((*xml_fields.attribute_span(raw,offset,"value"),format(revised.density,".17g")))
    result = xml_fields.replace(raw,changes)
    if read(result) != expected:
        raise ValueError("The material save would change data outside the original mass densities")
    return result

# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the measured named native assembly configuration matrix."""

from dataclasses import asdict
from hashlib import sha256
from math import isfinite
from pathlib import Path, PureWindowsPath
import re
from struct import unpack_from
from xml.etree import ElementTree as ET

from .native_mates import decode_plane_mates
from .native_named_suppression_import import verify_suppression_claims
from .sldtree.archive import read_names, read_scalars
from .sldtree.container import ContainerError, read_streams
from .sldtree.reader import MAX_FILE_SIZE

NS = "{http://www.solidworks.com/sw2003/schema}"
XML_ASSEMBLY = "swXmlContents/COMPINSTANCETREE"
XML_PART = "swXmlContents/Features"


class ConfigurationHeaderNameMismatch(ValueError):
    """The indexed configuration name is absent or ambiguous in its model header."""


class UnresolvedPartConfiguration(ValueError):
    """Keep the exact inspected bytes available for a static default-open check."""
    def __init__(self, cause, data):
        super().__init__(f"Cannot identify the saved active part configuration. {cause}")
        self.data = data


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def source_bytes(path):
    size = path.stat().st_size
    require(0 < size <= MAX_FILE_SIZE, "Native configuration document exceeds the supported size")
    with open(path, 'rb') as source:
        data = source.read(MAX_FILE_SIZE + 1)
    require(len(data) == size, "Native configuration document changed while reading")
    return data


def streams(path):
    return read_streams(source_bytes(path))[1]


def config_records(data, member, kind, *, expected_slots=None):
    doc = ET.fromstring(data[member])
    require(doc.tag == NS + "swSolidWorks" and doc.get("swVersion") == "17000", "Unmeasured CAD index")
    model_rows = doc.findall(f"{NS}swModelList/{NS}swModel")
    file_rows = doc.findall(f"{NS}swHeader/{NS}swFile")
    models = {node.attrib["id"]: node for node in model_rows}
    files = {node.attrib["id"]: node for node in file_rows}
    require(len(models) == len(model_rows) and len(files) == len(file_rows),"Ambiguous configuration references")
    configs = {}
    active = []
    for config in doc.findall(f"{NS}swConfigurationList/{NS}swConfiguration"):
        index = int(config.attrib["swID"])
        name = config.attrib["swName"]
        model = models[config.attrib["swModelRef"]]
        file = files[model.attrib["swFileRef"]]
        require(index not in configs and model.attrib["swConfigurationName"] == name
                and int(model.attrib["swConfigurationId"]) == index and file.attrib["swDocType"] == kind,
                "Inconsistent configuration model or document binding")
        header = data[f"Contents/Config-{index}-ModelHeader"]
        encoded = name.encode("utf-16-le")
        require(0 < len(encoded)//2 < 255,"Unsupported configuration name length")
        cstring = b"\xff\xfe\xff" + bytes((len(encoded)//2,)) + encoded
        if header.count(cstring) != 1:
            raise ConfigurationHeaderNameMismatch("Configuration name disagrees with its indexed native model header")
        configs[index] = (name, model)
        flag = config.attrib["swMostRecentConfiguration"]
        require(flag in {"YES", "NO"}, "Unknown saved active marker")
        if flag == "YES":
            if expected_slots is not None:
                require(config.get("swConfigurationNeedsUpdate") == "NO" and config.get("swDefeatureConfiguration") == "NO",
                        "The active part configuration has stale or simplified geometry")
            active.append(index)
    slot_choices = ({(0,), (0,1)} if expected_slots is None else {tuple(sorted(expected_slots))})
    require(len(active) == 1 and tuple(sorted(configs)) in slot_choices and
            len({value[0] for value in configs.values()}) == len(configs), "Unmeasured or ambiguous native configuration roster")
    require(data["Header2"] == data[f"Contents/Config-{active[0]}-ModelHeader"], "Active XML and native Header2 disagree")
    return configs, active[0], models, files


def _part_configuration_index(path):
    try:
        data = streams(Path(path))
    except (ContainerError, OSError, ValueError):
        return None
    slots = {int(match[1]) for name in data
             if (match := re.fullmatch(r"Contents/Config-(\d+)-(?:ModelHeader|Partition|ResolvedFeatures)",name))}
    from .native_configured_part_index import configuration_count, saved_part_index
    count = configuration_count(data)
    if len(slots) < 2 and count < 2:
        return None
    try:
        if count > len(slots) or (count > 1 and not any(name.endswith("-ModelHeader") for name in data)):
            return saved_part_index(data, slots)
        try:
            configs, active, _, files = config_records(data,XML_PART,"PART",expected_slots=slots)
        except ConfigurationHeaderNameMismatch:
            return saved_part_index(data, slots)
        require(len(files) == 1 and f"Contents/Config-{active}-Partition" in data,
                "Active part configuration has no exact stored solid")
        return configs, active, data
    except (KeyError,ET.ParseError,ValueError) as error:
        raise UnresolvedPartConfiguration(error, data) from error


def part_configuration_choices(path):
    index = _part_configuration_index(path)
    if index is None:
        return (), None
    configs, active, _data = index
    return tuple(configs[slot][0] for slot in sorted(configs)), configs[active][0]


def active_part_scope(path, name=None):
    """Resolve the selected or saved active configuration's exact streams."""
    index = _part_configuration_index(path)
    if index is None:
        require(name is None or name == "Default", f"Native part has no configuration named {name!r}")
        return None
    configs, active, data = index
    if name is None:
        return active, configs[active][0], data
    selected = [slot for slot, (label, _model) in configs.items() if label == name]
    require(len(selected) == 1, f"Native part has no configuration named {name!r}")
    slot, = selected
    require(f"Contents/Config-{slot}-Partition" in data, "Selected part configuration has no exact stored solid")
    return slot, name, data


def cylinder_parameters(history):
    names = read_names(history)
    owned = {record.object_id: record for record in names if record.object_id is not None}
    labels = {record.offset: record.value for record in names}
    dimensions = {record.object_id: record for record in read_scalars(history, names)}
    radius, depth = dimensions[27], dimensions[28]
    require(owned[26].value == "Sketch1" and owned[33].value == "Boss-Extrude1"
            and labels[radius.name_offset] == labels[depth.name_offset] == "D1"
            and owned[26].offset < radius.offset < owned[33].offset < depth.offset,
            "Unmeasured editable linked cylinder history")
    require(all(isfinite(record.value) and record.value > 0 for record in (radius, depth)),
            "Invalid native cylinder values")
    copies = ((71, 1), (397, -1), (421, -1), (559, 1), (583, 1))
    require(all(unpack_from("<d", history, depth.offset + delta)[0] == sign * depth.value for delta, sign in copies),
            "Native pad dimension disagrees with its repeated blind end specifications")
    return {"radius_mm": radius.value*1000, "pad_mm": depth.value*1000,
            "radius_history_offset": radius.offset, "pad_history_offset": depth.offset}


def decode_part(path):
    raw = source_bytes(path)
    data = read_streams(raw)[1]
    configs, active, _, _ = config_records(data, XML_PART, "PART")
    result = {}
    for index, (name, _) in configs.items():
        prefix = f"Contents/Config-{index}"
        require(prefix+"-Partition" in data, "Linked part configuration lacks its solid partition")
        result[index] = {"name": name, **cylinder_parameters(data[prefix+"-ResolvedFeatures"])}
    return {"active": active, "configurations": result, "source_pin": sha256(raw).hexdigest()}


def decode_assembly(assembly, data):
    folder = assembly.parent
    configs, active, models, files = config_records(data, XML_ASSEMBLY, "ASSEMBLY")
    verify_suppression_claims(data, configs, active, models, files, NS)
    parts = {}
    assemblies = {}
    for index, (name, model) in configs.items():
        components = {}
        mate_records = data[f"Contents/Config-{index}-MatesList"]
        mates = decode_plane_mates(mate_records)
        require(mates is not None and len(mates) == 2 and {mate.kind for mate in mates} == {"Coincident", "Angle"},
                "Unmeasured mate set for assembly configuration")
        mate_names = {mate.name for mate in mates}
        identities = [record for record in read_names(mate_records)
                      if record.value in mate_names and record.object_id is not None]
        require(len(identities) == len(mate_names) and {row.value for row in identities} == mate_names
                and len({row.object_id for row in identities}) == len(mate_names), "Ambiguous native mate identities")
        for reference in model.findall(NS+"swReference"):
            component = models[reference.attrib["swModelRef"]]
            file = files[component.attrib["swFileRef"]]
            leaf = PureWindowsPath(file.attrib["swPath"]).name
            part_index = int(reference.attrib["swConfigurationId"])
            part_name = reference.attrib["swConfigurationName"]
            occurrence = int(reference.attrib["swID"])
            suppression = reference.attrib["swSuppressed"]
            display = reference.attrib["swHidden"]
            require(file.attrib["swDocType"] == "PART" and leaf.casefold().endswith(".sldprt")
                    and occurrence not in components and suppression in {"YES", "NO"} and display in {"YES", "NO"}
                    and int(component.attrib["swConfigurationId"]) == part_index
                    and component.attrib["swConfigurationName"] == part_name,
                    "Invalid named component occurrence binding")
            if leaf not in parts:
                parts[leaf] = decode_part(folder/leaf)
            part = parts[leaf]["configurations"][part_index]
            require(part["name"] == part_name, "Assembly selection does not match its linked part configuration")
            transform = tuple(map(float, reference.attrib["swTransform"].split()))
            require(len(transform) == 16 and all(map(isfinite, transform)), "Invalid occurrence transform")
            bounds = tuple(map(float, component.get("swBoundingBox", "").split()))
            suppressed = suppression == "YES"
            require((not bounds and suppressed) or (len(bounds) == 6 and all(map(isfinite, bounds))),
                    "Invalid cached occurrence bounds")
            components[occurrence] = {"file": leaf, "configuration": part_index, "configuration_name": part_name,
                                      "pad_mm": part["pad_mm"], "radius_mm": part["radius_mm"],
                                      "cached_pad_extent_mm": (bounds[5]-bounds[2])*1000 if bounds else None,
                                      "transform": transform, "suppressed": suppressed, "hidden": display == "YES"}
        require(set(components) == {24, 25}, "Expected the two measured native component IDs")
        assemblies[index] = {"name": name, "components": components, "mates": [asdict(mate) for mate in mates],
                             "mate_ids": {row.value: row.object_id for row in identities}}
    return {"as_saved_active": active, "configurations": assemblies, "sidecars": parts}



# SPDX-License-Identifier: LGPL-2.1-or-later
"""Open the measured named two-cylinder assembly configurations."""

from hashlib import sha256
from math import isclose
from pathlib import PureWindowsPath
from xml.etree import ElementTree as ET

import FreeCAD as App

from . import doc_name, native_mates, part, sldtree
from .native_named_configuration_records import (
    NS, XML_ASSEMBLY, config_records, decode_assembly, require, source_bytes, streams
)
from .sldtree.container import read_streams
from .sw2fc import assembly as native_tree
from .sw2fc import partition, xt
from .sw2fc.build import Log, build_all

CONFIG_NAMES = {"Default", "LongMover"}
PART_NAMES = {"freeworks-mate-fixed-r10.sldprt", "freeworks-mate-moving-r12.sldprt"}
MARKER = "FreeWorksNamedAssemblyLayout"
SOURCE_PIN = "FreeWorksNamedAssemblySourcePin"


def sidecar_pin_key(leaf):
    return "FreeWorksNamedSidecarPin:" + leaf


def _measured_archive(path):
    try:
        raw = source_bytes(path)
        archive = read_streams(raw)[1]
        if XML_ASSEMBLY not in archive:
            return None
        xml = ET.fromstring(archive[XML_ASSEMBLY])
    except (OSError, ValueError, ET.ParseError):
        return None
    if xml.tag != NS + "swSolidWorks" or xml.get("swVersion") != "17000":
        return None
    names = {item.get("swName") for item in xml.findall(f"{NS}swConfigurationList/{NS}swConfiguration")}
    parts = {
        PureWindowsPath(item.get("swPath", "")).name.casefold()
        for item in xml.findall(f"{NS}swHeader/{NS}swFile")
        if item.get("swDocType") == "PART"
    }
    if names != CONFIG_NAMES or parts != PART_NAMES:
        return None
    return raw, archive


def measured_layout(path):
    source = _measured_archive(path)
    if source is None:
        return None
    raw, archive = source
    return {**decode_assembly(path, archive), "source_pin": sha256(raw).hexdigest()}


def configuration_choices(path):
    """Return the configuration names and saved default for the measured assembly."""
    source = _measured_archive(path)
    if source is None:
        return (), None
    _, archive = source
    configs, active, _, _ = config_records(archive, XML_ASSEMBLY, "ASSEMBLY")
    return tuple(configs[index][0] for index in sorted(configs)), configs[active][0]


def exact_configured_body(path, selected):
    name = f"Contents/Config-{selected['configuration']}-Partition"
    archive = streams(path)
    sections = partition.candidates({name: archive[name]})
    require(len(sections) == 1 and sections[0][1:3] == (0, "partition"), "Unmeasured native part geometry stream")
    native = xt.parse(sections[0][3], binary=True)
    converted, builder = build_all(native, log=Log(False))
    require(len(converted) == 1 and len(converted[0][0].Solids) == 1,
            "Selected linked part configuration is not one closed solid")
    shape = converted[0][0]
    bounds = shape.BoundBox
    require(shape.isValid() and len(shape.Faces) == 3 and isclose(bounds.XLength,2*selected["radius_mm"],abs_tol=1e-7)
            and isclose(bounds.ZLength,selected["pad_mm"],abs_tol=1e-7),
            "Selected native history conflicts with its configuration geometry stream")
    appearance = builder.appearances[0] if builder.appearances else None
    return (path.stem, shape, appearance)


def readonly_property(obj, kind, key, value, description):
    obj.addProperty(kind, key, "Source file configuration", description)
    setattr(obj, key, value)
    obj.setEditorMode(key, 1)


def open_layout(path, layout, *, configuration=None):
    from . import assembly as adapter
    from swstyle import asmcomp, asmcore

    active = layout["as_saved_active"]
    configurations = layout["configurations"]
    ordered = [configurations[index] for index in sorted(configurations)]
    selected = configurations[active]
    if configuration is not None:
        selected = next((row for row in ordered if row["name"] == configuration), None)
        require(selected is not None, f"Native assembly has no configuration named {configuration!r}")
    decoded = []
    for occurrence, data in sorted(selected["components"].items()):
        source = path.with_name(data["file"])
        tree = sldtree.read_tree(str(source), configuration=data["configuration"])
        require(tree is not None, "Could not read the selected linked part configuration's editable features")
        decoded.append((occurrence, source, data, tree, exact_configured_body(source, data)))

    doc = App.newDocument(doc_name(path.stem))
    try:
        doc.Label = path.stem
        assembly = adapter._make_assembly(doc, path.stem)
        readonly_property(assembly, "App::PropertyString", "FwNativeSavedConfiguration", configurations[active]["name"],
                          "Saved active SOLIDWORKS configuration")
        readonly_property(assembly, "App::PropertyString", "FwNativeActiveConfiguration", selected["name"],
                          "Selected SOLIDWORKS assembly configuration")
        readonly_property(assembly,"App::PropertyStringList","FwNativeConfigurations",[row["name"] for row in ordered],"Native configuration names in saved order")
        folder = doc.addObject("App::DocumentObjectGroup", "Parts")
        links = {}
        occurrence_links = {}
        for occurrence, source, data, tree, exact in decoded:
            before = {item.Name for item in doc.Objects}
            require(part.rebuild_tree(doc, tree, [exact], source.stem), "Could not reconstruct the selected linked part feature tree")
            body, = [item for item in doc.Objects if item.Name not in before and item.TypeId == "PartDesign::Body"]
            require(body.Tip.TypeId == "PartDesign::Pad", "Selected linked tree lost its parametric pad")
            sketch = body.Tip.Profile[0]
            readonly_property(body, "App::PropertyStringList", "FwNativeLocalFeatureLabels",
                              [sketch.Label, body.Tip.Label], "Feature labels assigned during native Open")
            folder.addObject(body)
            body.Visibility = False
            part.mark_source_body(body, str(source))
            link = assembly.newObject("App::Link", "Component")
            link.LinkedObject = body
            link.Label = f"{source.stem}<1>"
            link.Placement = adapter._placement(native_tree.parse_transform(" ".join(map(str, data["transform"]))))
            readonly_property(link, "App::PropertyInteger", "FwNativeOccurrenceId", occurrence,
                              "Native component occurrence identity")
            readonly_property(link, "App::PropertyString", "FwNativePartConfiguration", data["configuration_name"],
                              "Referenced part configuration of the selected assembly configuration")
            readonly_property(link,"App::PropertyStringList","FwNativeConfigurationReferences",
                              [row["components"][occurrence]["configuration_name"] for row in ordered],
                              "Referenced part configuration for each native assembly configuration")
            readonly_property(link, "App::PropertyStringList", "FwNativeSuppressedConfigurations",
                              [row["name"] for row in ordered if row["components"][occurrence]["suppressed"]],
                              "Configurations where the native occurrence was suppressed")
            links[f"{source.stem}-1"] = link
            occurrence_links[occurrence] = link
            if occurrence == 24:
                adapter._fix(assembly, link)
        doc.recompute()
        mates = [native_mates.PlaneMate(**entry) for entry in selected["mates"]]
        require(native_mates.make_plane_mates(assembly,links,mates) == 2, "Selected assembly configuration lost native mates")
        joints = {joint.Label: joint for joint in asmcore.mates(assembly)}
        require(joints.keys() == selected["mate_ids"].keys(), "Rebuilt mate names do not match the native identities")
        for label, identity in selected["mate_ids"].items():
            readonly_property(joints[label], "App::PropertyInteger", "FwNativeMateId", identity, "Native mate identity")
        for occurrence, link in occurrence_links.items():
            state = selected["components"][occurrence]
            if state["suppressed"]:
                asmcomp.suppress(link, True, solve=False)
            link.Visibility = not (state["suppressed"] or state["hidden"])
        pins = {sidecar_pin_key(leaf): data["source_pin"] for leaf, data in layout["sidecars"].items()}
        doc.Meta = {**dict(doc.Meta), **pins, "FreeWorksSource": str(path), "FreeWorksSourceKind": "sldasm",
                    MARKER: "measured-longtravel", SOURCE_PIN: layout["source_pin"]}
        doc.recompute()
        return doc
    except BaseException:
        App.closeDocument(doc.Name)
        raise

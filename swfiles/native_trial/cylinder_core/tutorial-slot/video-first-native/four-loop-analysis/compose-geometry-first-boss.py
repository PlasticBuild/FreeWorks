"""Generate and read back the Exercise 18 slot and four-bore native part."""

from argparse import ArgumentParser
from dataclasses import replace
from hashlib import sha256
from math import isclose
import os
from pathlib import Path
from runpy import run_path
from struct import pack
import sys
from xml.etree import ElementTree as XML
from zlib import compress

import FreeCAD as App
import Part


HERE = Path(__file__).resolve().parent
TUTORIAL = HERE.parents[1]
MATURE = run_path(str(TUTORIAL / "native-slot-qualification/write-mature-slot-control.py"))
GEOMETRY = run_path(str(HERE.parent / "generate-first-boss-geometry.py"))
BOSS = run_path(str(HERE / "relocate-boss-layout.py"))
BASE = TUTORIAL / "native-slot-top-release/entry-fw"
OVERLAY = TUTORIAL / "native-slot-qualification/mature-overlay"
CHECKPOINT, GRAPH = GEOMETRY["CHECKPOINT"], GEOMETRY["GRAPH"]
HISTORY = MATURE["RF"]
PARTITION = "Contents/Config-0-Partition"


def write(output, dimensions, schema, *, constrained=False, relative_owner=False):
    dims = dimensions
    centers = dims.centers()
    holes = tuple(GEOMETRY["Hole"](x, y, dims.bore) for x, y in centers)
    meters = tuple((x / 1000, y / 1000) for x, y in centers)
    outer = (dims.span, dims.radius, dims.depth)
    plain = MATURE["PREVIOUS"]
    streams = plain["assemble"](output.stem, *outer, schema)
    identity = {"author": "FWAuth", "model_path": output.name if relative_owner else str(output),
                "model_title": output.stem}
    streams.update(MATURE["records"](identity, outer))
    history = streams[HISTORY]
    if constrained:
        solver = run_path(str(HERE / "encode-constrained-sketch.py"))
        if (dims.span, dims.radius, dims.offset, dims.angle, dims.depth) == solver["CERTAIN_OUTER"]:
            sketch_prefix, boss_start = solver["replace_profile"](history, dims)
            boss_fields = BOSS["EXACT_CONSTRAINED_CASES"][1 if dims.bore == 9 else 0]
            if dims.bore not in (9, 10):
                boss_fields = dict(boss_fields, anchor_xy=((centers[0][0] + dims.bore) / 1000, centers[0][1] / 1000))
            suffix = BOSS["relocate"](history[boss_start:], **boss_fields)
        else:
            distant = run_path(str(HERE.parent / "drive-sketch-writer/encode-parameterized-sketch.py"))
            sketch_prefix, boss_start = distant["replace_profile"](history, dims)
            binding = run_path(str(HERE.parent / "drive-non-sketch/boss_dimension_binding.py"))
            suffix = binding["relocate"](history[boss_start:], dims)
    else:
        sketch = run_path(str(HERE.parent / "encode-first-boss-rows.py"))
        sketch_prefix, boss_start = sketch["extend_sketch"](history, meters, dims.bore / 1000)
        # The unconstrained R9 variant uses the same sketch roster as R10.
        boss_fields = dict(BOSS["EXACT_GEOMETRY_CASES"][0],
                           anchor_xy=((centers[0][0] + dims.bore) / 1000, centers[0][1] / 1000))
        suffix = BOSS["relocate"](history[boss_start:], **boss_fields)
    streams[HISTORY] = sketch_prefix + suffix
    xt = GRAPH["load_xt"](schema)
    _graph, body = GEOMETRY["partition"](xt, *outer, holes)
    packed = compress(body, 9)
    streams[PARTITION] = (pack("<I", len(packed) + 32) + GRAPH["ZLB_GUID"]
                          + pack("<II", len(body), len(packed)) + packed + bytes(8))
    keywords = plain["ARCHIVE"]["keywords"](
        output.name, dims.span, 2 * dims.radius, dims.depth, 26, 34)
    if constrained:
        catalogue = XML.fromstring(keywords[1:])
        sketch = catalogue.find("Sketch[@Name='Sketch1']")
        for name, value in (("BoreRadius", dims.bore / 25.4), ("BoreCenterOffset", dims.offset / 25.4),
                            ("BoreCenterAngle", dims.angle)):
            XML.SubElement(sketch, "Dimension", Name=name).text = f"{value:.2f}"
        keywords = plain["ARCHIVE"]["XML_CARRIER"]["xml_stream"](catalogue, b"\x86")
    streams["swXmlContents/KeyWords"] = keywords
    if len(streams) != 12:
        raise ValueError(f"Unexpected generated archive size ({len(streams)} streams)")
    plain["ARCHIVE"]["emit"](output, streams)
    return holes


def write_bore(output, radius, schema):
    dimensions = replace(CHECKPOINT["CHECKPOINT"], bore=radius)
    write(output, dimensions, schema, constrained=True, relative_owner=True)


def write_drives(output, schema, span, radius, bore, offset, angle, depth):
    dimensions = CHECKPOINT["Dimensions"](span, radius, bore, offset, angle, depth)
    write(output, dimensions, schema, constrained=True, relative_owner=True)


def read_back(output, dimensions, holes):
    sys.path[:0] = [str(OVERLAY), str(BASE)]
    import swfiles
    swfiles.__path__.insert(0, str(OVERLAY / "swfiles"))
    from swfiles import part, swapp
    from swfiles.sw2fc.convert import convert

    if sys.platform == "win32":
        swapp.solidworks_installed = lambda: False
        swapp.use_solidworks = lambda: False
    assert not swapp.solidworks_installed() and not swapp.use_solidworks()
    independent = CHECKPOINT["create"]()
    doc = None
    try:
        sketch = independent.Sketch1
        index = CHECKPOINT["_named"](sketch)["BoreRadius"]
        sketch.setDatum(index, App.Units.Quantity(f"{dimensions.bore} mm"))
        independent.recompute()
        CHECKPOINT["validate"](independent, dimensions)
        native_bodies, _ = convert(str(output))
        (_, native, _), = native_bodies
        expected = independent.BossExtrude1.Shape
        delta = GEOMETRY["compare"](expected, native, dimensions, holes)
        print(f"Exact partition read-back: valid solid, ten faces, four bore loops per cap, "
              f"volume {native.Volume:.9f} mm³, symmetric difference {delta:.9g} mm³.", flush=True)
        doc, mode = part.open_part(str(output), read_tree=True)
        if mode != "tree":
            raise ValueError("The registered FreeWorks reader fell back to the exact solid for this feature history")
        body, = (item for item in doc.Objects if item.TypeId == "PartDesign::Body")
        pad = body.Tip
        sketch = pad.Profile[0]
        if pad.TypeId != "PartDesign::Pad" or sketch.TypeId != "Sketcher::SketchObject":
            raise ValueError("Expected an editable sketch and dependent blind pad")
        solid_geometry = [curve for i, curve in enumerate(sketch.Geometry) if not sketch.getConstruction(i)]
        if sum(type(curve) is Part.Circle for curve in solid_geometry) != 4 or len(solid_geometry) != 8:
            raise ValueError("The editable sketch lost the four bores or the outer slot")
        if not isclose(pad.Length.Value, dimensions.depth, abs_tol=1e-8):
            raise ValueError("Incorrect editable blind pad depth")
        matching = GEOMETRY["compare"](expected, pad.Shape, dimensions, holes)
        print(f"Editable FreeWorks Sketch1 and Boss-Extrude1 read-back matched the exact geometry; "
              f"symmetric difference {matching:.9g} mm³.", flush=True)
    finally:
        if doc is not None:
            App.closeDocument(doc.Name)
        App.closeDocument(independent.Name)


def run(output, radius, constrained):
    if App.GuiUp or output.exists() or output.suffix.casefold() != ".sldprt":
        raise ValueError("Use the headless FreeCAD runtime and a new native part output")
    mode = {"writing": True}

    def audit(event, args):
        CHECKPOINT["_blocked"](event, args)
        if not mode["writing"] or event != "open" or isinstance(args[0], int):
            return
        path, access, flags = args
        read = "r" in access if access is not None else not flags & (os.O_WRONLY | os.O_RDWR)
        if read and Path(os.fsdecode(path)).suffix.casefold() in {".sldprt", ".x_b", ".x_t", ".fcstd"}:
            raise AssertionError("Generated native writing attempted a CAD donor read")

    sys.addaudithook(audit)
    dimensions = replace(CHECKPOINT["CHECKPOINT"], bore=radius)
    holes = write(output, dimensions, BASE / "swfiles/sw2fc/xt.py", constrained=constrained)
    mode["writing"] = False
    digest = sha256(output.read_bytes()).hexdigest()
    read_back(output, dimensions, holes)
    if sha256(output.read_bytes()).hexdigest() != digest:
        raise ValueError("The headless reader modified the generated file")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--radius", type=float, required=True)
    parser.add_argument("--constrained", action="store_true")
    args = parser.parse_args()
    run(args.output.resolve(), args.radius, args.constrained)

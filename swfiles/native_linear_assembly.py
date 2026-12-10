# SPDX-License-Identifier: LGPL-2.1-or-later
"""Standalone editable Open and pitch Save As for one measured embedded assembly."""

from hashlib import sha256
import json
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory

from . import native_linear_pattern_records as records, native_linear_pattern_write_records as writer


MARKER = "FreeWorksNativeLinearComponentPattern"
TITLE = "patterndrivencomponentpattern"
BODY_MEMBERS = {"5": "VirtualComp/Part1-sldprt", "8": "VirtualComp/Part2-sldprt"}
BODY_PINS = {
    ("e499226a3a729edfbbc8ca5ca3c833bf8f00823db90cd7bcdf52b61c73dc03bd",
     "c69f6b377c9fc046c4cf57e9666a348c2ef0fb910de971222f8b8fc6075f6fce"),
    ("ca1572103b183ab45253758e8a45a05e76cfc103e45a1b3f7a3b8b5679b49d37",
     "ca10f7350fcd8e4ac25717b5d607cdcab3db8a5775a487ec71d52b8d67a22f5d"),
    ("178a937c1f971bc0893e3b3a01dfd793ba951308314ae058363307048c7aea7e",
     "c977c5de9168d99d6761bfd483aeda7b135090974f0639d51b853553088cd80b"),
    ("9baf81727adf1161fe9b3d2de1aee2460d2c0c231552d684e70aab91ef7e9758",
     "4857f3f9b6a6768f4fc4170c82d6ac1a138d86dfddbfb7beef9fac3d10720c72"),
    ("d883a29b0980ab07709ac6782af45a9c4a432b95f78232467aa62d5e8107a6a7",
     "fdbdad39f77876c660fe282e6d8521cb107c6257b8d372f55e505d8af7f6f115"),
}
PLACED = {20, 21, *range(27, 46)}
INDEX_FEATURES = {
    ("", "Line"), ("", "Exploded Views"), ("Live Section Planes", "Live Section Planes"),
    ("Notes1___EndTag___", "Folder"), ("Markups", "Markups"), ("Tables", "Tables"),
    ("Configuration Table", "Configuration Table"), ("Mates", "Mates"), ("Ambient", "Ambient"),
    ("Directional1", "Directional"), ("Directional2", "Directional"), ("Directional3", "Directional"),
    ("Equations", "Equations"), ("Sensors", "Sensors"), ("Favorites", "Favorites"), ("History", "History"),
    ("Annotations", "Annotations"), ("LocalLPattern1", "LocalLPattern"), ("Front Plane", "PLANE"),
    ("Top Plane", "PLANE"), ("Right Plane", "PLANE"), ("Lights and Cameras", "Lights and Cameras"),
    ("Design Binder", "Design Binder"), ("Comments", "Comments"), ("Selection Sets", "Selection Sets"), ("Notes", "Notes"),
}


def digest(data):
    return sha256(data).hexdigest()


def _source(path):
    if path.name.casefold() != f"{TITLE}.sldasm":
        return None
    codec = run_path(str(writer.CODEC))
    raw = path.read_bytes()
    members = writer.raw_members(codec["parse_archive"](raw))
    if records.declaration("moLocalLPattern_c") not in members.get(records.RF, b""):
        return None
    notice = records.need
    notice({name for name in members if name.startswith("VirtualComp/")} == set(BODY_MEMBERS.values()) and
           members.get("Contents/Config-0-MatesList") == bytes.fromhex("890100000000"),
           "The measured pattern assembly requires its two original virtual parts and empty mate list")
    parts = {name: members[member] for name, member in BODY_MEMBERS.items()}
    notice(tuple(map(digest, parts.values())) in BODY_PINS, "Unsupported embedded virtual part history")
    pattern = records.inspect(members)
    notice(pattern and pattern["feature_id"] == 22 and pattern["label"] == "LocalLPattern1" and
           pattern["counts"] == (5, 4) and pattern["logical_seed_ids"] == (9,) and
           writer.near(pattern["pitches_m"][1], .130) and all(writer.near(a, b)
               for direction, expected in zip(pattern["directions"], ((-1, 0, 0), (0, 1, 0)), strict=True)
               for a, b in zip(direction, expected, strict=True)),
           "Unsupported native local linear pattern feature")
    xml = records.do_xml(members[records.KEYS][1:])
    features = [(row.get("Name"), row.get("Type")) for row in xml.findall("./Feature")]
    notice(len(features) == len(INDEX_FEATURES) and set(features) == INDEX_FEATURES,
           "Native assembly feature roster extends beyond this measured pattern")
    _, _, _, aliases = records.read_index(members[records.KEYS])
    poses = records.read_poses(members[records.TREE], aliases)
    by_id = {row.id: row for row in poses.values()}
    tree = records.do_xml(members[records.TREE])
    refs = tree.findall(".//{*}swReference")
    notice(len(by_id) == len(refs) == 21 and by_id.keys() == PLACED and
           all(row.get("swIsVirtualComponent") == "YES" and row.get("swConfigurationId") == "0" and
               row.get("swConfigurationName") == "Default" and
               all(row.get(attr) == "NO" for attr in ("swHidden", "swSuppressed", "swFlexible")) for row in refs),
           "Virtual occurrences have unmeasured configuration, visibility or placement")
    notice(all(row.model == ("8" if identifier == 21 else "5") for identifier, row in by_id.items()) and
           pattern["seeds"][9]["id"] == 20 and records.dist(by_id[20].pose, by_id[21].pose) < 1e-11 and
           by_id[20].pose == (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1),
           "Virtual pattern seed or secondary occurrence changed")
    return raw, codec, parts, pattern, by_id


def _placement(matrix, convert):
    return convert([[matrix[column*4+row] for column in range(4)] for row in range(4)])


def _part(doc, name, raw, temporary, codec):
    from . import part, sldtree

    path = temporary / f"{name}.SLDPRT"
    path.write_bytes(raw)
    bodies = part.configured_bodies(path, 0, data=writer.raw_members(codec["parse_archive"](raw)))
    tree = sldtree.read_tree(path)
    records.need(len(bodies) == 1 and tree and not tree["errors"] and
                 [row["name"] for row in tree["features"] if row.get("kind") != "plane"] == ["Sketch1", "Boss-Extrude1"],
                 f"Virtual part {name} lacks its editable native sketch and extrusion")
    earlier = set(doc.Objects)
    records.need(part.rebuild_tree(doc, tree, bodies, name, exact_configuration=True),
                 f"Virtual part {name} did not match its exact saved body")
    body, = [obj for obj in doc.Objects if obj not in earlier and obj.TypeId == "PartDesign::Body"]
    body.Label = name
    return body


def _tree_pin(body):
    from . import fctree

    data = fctree.body_data(body)
    return digest(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8"))


class PatternPitch:
    """A saved FCStd retains the recomputing pitch property and persistent links."""

    def execute(self, feature):
        from FreeCAD import Placement, Rotation, Vector

        values = json.loads(feature.FwCompPatternData)
        pitch = feature.Direction1Pitch.Value
        seed, = feature.FwPatternSeeds
        for link, index in zip(feature.FwPatternInstances, feature.NativeGrid, strict=True):
            i, j = (int(value) for value in index.split(","))
            move = Placement(Vector(-i * pitch, j * feature.Direction2Pitch.Value, 0), Rotation())
            if not link.FwPatternMove.isSame(move, 1e-10):
                link.FwPatternMove = move
            placed = move.multiply(seed.Placement)
            if not link.Placement.isSame(placed, 1e-10):
                link.Placement = placed
        if values["s1"] != pitch:
            values["s1"] = pitch
            feature.FwCompPatternData = json.dumps(values)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _drive_pattern(asm, links, pattern):
    from swstyle import asmcpattern

    seed = links[20]
    items = pattern["generated"]
    entries = [(seed, f"({row['index'][0]+1},{row['index'][1]+1})", links[row["occurrence"]["id"]], None)
               for row in items]
    one, two = [1000 * value for value in pattern["pitches_m"]]
    values = {"d1": [-1, 0, 0], "d2": [0, 1, 0], "s1": one, "s2": two, "n1": 5, "n2": 4,
              "seeds": [seed.Name], "skip": [], "sync_cfg": False, "seed_only": False}
    feature = asmcpattern.make_feature(asm, "linear", entries, values)
    feature.Label = "LocalLPattern1"
    for name, kind, value, editable in (
        ("Direction1Pitch", "Length", one, True), ("Direction2Pitch", "Length", two, False),
        ("Direction1Count", "Integer", 5, False), ("Direction2Count", "Integer", 4, False),
        ("NativeFeatureId", "Integer", 22, False),
        ("NativeGrid", "StringList", [f"{row['index'][0]},{row['index'][1]}" for row in items], False),
    ):
        feature.addProperty(f"App::Property{kind}", name, "Native component pattern")
        setattr(feature, name, value)
        if not editable:
            feature.setEditorMode(name, 1)
    feature.setEditorMode("Suppressed", 1)
    feature.Proxy = PatternPitch()
    return feature


def _mark(doc, asm, feature, bodies, links, path, raw):
    doc.Meta = {**doc.Meta, "FreeWorksSource": str(path), "FreeWorksSourceKind": "sldasm",
                MARKER: json.dumps({"sha": digest(raw), "assembly": asm.Name, "feature": feature.Name,
                                    "assembly_group": [obj.Name for obj in asm.Group],
                                    "pattern_data": json.loads(feature.FwCompPatternData),
                                    "bodies": {key: [body.Name, _tree_pin(body)] for key, body in bodies.items()},
                                    "links": {key: link.Name for key, link in links.items()},
                                    "objects": sorted(obj.Name for obj in doc.Objects)})}


def try_open(path):
    from FreeCAD import closeDocument, newDocument
    from . import assembly, doc_name

    path = Path(path).resolve()
    source = _source(path)
    if source is None:
        return None
    raw, codec, parts, pattern, by_id = source
    doc = newDocument(doc_name(path.stem))
    try:
        doc.Label = path.stem
        asm = assembly._make_assembly(doc, doc.Label)
        folder = doc.addObject("App::DocumentObjectGroup", "VirtualParts")
        folder.Label = "Embedded parts"
        with TemporaryDirectory(prefix="freeworks-native-virtual-") as temporary:
            bodies = {key: _part(doc, f"Part{index}", part, Path(temporary), codec)
                      for index, (key, part) in enumerate(parts.items(), 1)}
        for body in bodies.values():
            folder.addObject(body)
            body.Visibility = False
        links = {}
        for identifier, row in sorted(by_id.items()):
            link = asm.newObject("App::Link", f"Occurrence{identifier}")
            link.LinkedObject = bodies[row.model]
            link.Label = row.alias
            link.Placement = _placement(row.pose, assembly._placement)
            link.addProperty("App::PropertyInteger", "NativeOccurrenceId", "Native component pattern")
            link.NativeOccurrenceId = identifier
            link.setEditorMode("NativeOccurrenceId", 1)
            links[identifier] = link
        feature = _drive_pattern(asm, links, pattern)
        doc.recompute()
        _mark(doc, asm, feature, bodies, links, path, raw)
        return doc
    except Exception:
        closeDocument(doc.Name)
        raise


def write(doc, staged, published):
    from .assembly import _placement as convert

    need = records.need
    need(published.name.casefold() == f"{TITLE}.sldasm", "Use the original measured assembly filename in a new folder")
    path = Path(doc.Meta["FreeWorksSource"]).resolve()
    need(path != published.resolve() and (not published.exists() or not published.samefile(path)),
         "Save the edited pattern to a new location")
    marker = json.loads(doc.Meta[MARKER])
    raw, codec, parts, pattern, by_id = _source(path)
    need(digest(raw) == marker["sha"] and sorted(obj.Name for obj in doc.Objects) == marker["objects"],
         "The source file or assembly tree changed")
    doc.recompute()
    bodies = {key: doc.getObject(value[0]) for key, value in marker["bodies"].items()}
    need(all(_tree_pin(bodies[key]) == item[1] for key, item in marker["bodies"].items()),
         "Keep both embedded part feature trees unchanged during native assembly pitch export")
    asm, feature = (doc.getObject(marker[key]) for key in ("assembly", "feature"))
    links = {int(key): doc.getObject(name) for key, name in marker["links"].items()}
    need(asm.Placement.isSame(convert([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]), 1e-8) and
         [obj.Name for obj in asm.Group] == marker["assembly_group"] and not asm.ExpressionEngine and
         feature.FwCompPattern == "linear" and feature.Label == "LocalLPattern1" and
         feature in asm.Group and feature.NativeFeatureId == 22 and feature.FwPatternSeeds == [links[20]] and
         feature.Direction1Count == 5 and feature.Direction2Count == 4 and not feature.Suppressed and
         writer.near(feature.Direction2Pitch.Value, 130) and not feature.ExpressionEngine,
         "Keep the original seed, two-axis pattern and occurrence counts")
    rows = pattern["generated"]
    need(feature.FwPatternInstances == [links[item["occurrence"]["id"]] for item in rows] and
         feature.NativeGrid == [f"{row['index'][0]},{row['index'][1]}" for row in rows],
         "Keep all original persistent pattern occurrences")
    pitch = feature.Direction1Pitch.Value
    need(json.loads(feature.FwCompPatternData) == {**marker["pattern_data"], "s1": pitch},
         "Only the first direction pitch can change")
    original_pitch = pattern["pitches_m"][0] * 1000
    moving = {item["occurrence"]["id"]: item["index"][0] for item in rows}
    for identifier, row in by_id.items():
        link = links[identifier]
        pose = list(row.pose)
        pose[12] -= moving.get(identifier, 0) * (pitch - original_pitch) / 1000
        need(link in asm.Group and link.LinkedObject == bodies[row.model] and link.NativeOccurrenceId == identifier and
             link.Label == row.alias and link.Visibility and not link.ExpressionEngine and
             tuple(link.ScaleVector) == (1, 1, 1) and link.Placement.isSame(_placement(pose, convert), 1e-7),
             "An original occurrence was independently changed")
    if not writer.near(pitch, original_pitch):
        raw, _report = writer.build(path, pitch, codec=codec)
    with staged.open("xb") as output:
        output.write(raw)

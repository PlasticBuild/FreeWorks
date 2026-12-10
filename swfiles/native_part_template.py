# SPDX-License-Identifier: LGPL-2.1-or-later
"""Guarded version-17000 native part-template mode and editable history."""

from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re
from runpy import run_path

import FreeCAD as App

from .sldtree import read_tree
from .sldtree.archive import read_classes


DEFINITION = "Contents/Definition"
MODE_TRAILER = bytes.fromhex("ffffffffffffffff3520010000")
FLAG_PREFIXES = {
    bytes.fromhex("00000000000000c000000000000000"),
    bytes.fromhex("000000000080bf0000000000000000"),
}
FLAG_SUFFIXES = {bytes(15), bytes.fromhex("000000000000000000000002000000")}
DEFAULT_PLANES = ("Front Plane", "Top Plane", "Right Plane")
DEFAULT_NORMALS = dict(zip(DEFAULT_PLANES, ((0, 0, 1), (0, 1, 0), (1, 0, 0))))

GENERATED_STREAMS = {
    "Contents/CMgr", "Contents/CnfgObjs", "Contents/Config-0", "Contents/Config-0-ModelHeader",
    "Contents/Config-0-Partition", "Contents/Config-0-ResolvedFeatures", DEFINITION,
    "Contents/eModelLic", "_MO_VERSION_17000/Biography", "_MO_VERSION_17000/History",
    "swXmlContents/Features", "swXmlContents/KeyWords",
}
NATIVE_WITNESSES = {
    "9fd06fa70eb0d3381097010087ee433e49a015bbde24a002252bad4e94a4086a",
    "2908d1e2c16549abd9b76b752d9ec39195f10d8534db148bb09f484f6005d089",
}
FEATURE_TYPES = {
    "ProfileFeature": "Sketcher::SketchObject", "Extrusion": "PartDesign::Pad",
    "Cut": "PartDesign::Pocket", "LPattern": "PartDesign::LinearPattern",
    "MirrorPattern": "PartDesign::Mirrored", "Fillet": "PartDesign::Fillet",
}
BOSS = ("Sketcher::SketchObject", "PartDesign::Pad")
CUT = (*BOSS, "Sketcher::SketchObject", "PartDesign::Pocket")
PATTERN = (*CUT, "PartDesign::LinearPattern")
LAYOUTS = {BOSS, CUT, PATTERN, (*PATTERN, "PartDesign::Mirrored"), (*CUT, "PartDesign::Fillet")}


@lru_cache(maxsize=1)
def _archive():
    helper = Path(__file__).with_name("native_trial") / "cylinder_core" / "standalone-feature-writer.py"
    return run_path(str(helper))


def _mode_position(definition):
    if definition.count(MODE_TRAILER) != 1:
        raise ValueError("Unrecognized native part template mode anchor")
    trailer = definition.index(MODE_TRAILER)
    position = trailer - 16
    bom = [at for at, name in read_classes(definition) if name == "moBomInfoMgr_c"]
    if (bom != [position + 29] or position < 15
            or definition[position - 15:position] not in FLAG_PREFIXES
            or definition[position + 1:trailer] not in FLAG_SUFFIXES
            or definition[position] not in (0, 1)):
        raise ValueError("Unrecognized native part template mode fields")
    return position


def _feature_layout(path):
    tree = read_tree(path)
    if not tree:
        raise ValueError("A native part template requires a reconstructible editable history")
    features = tree["features"]
    if (tuple(obj.get("name") for obj in features[:3]) != DEFAULT_PLANES
            or any(obj.get("type") != "RefPlane" for obj in features[:3])
            or any(obj.get("suppressed", False) for obj in features)):
        raise ValueError("Unsupported datum or suppressed feature in native part template")
    layout = tuple(FEATURE_TYPES.get(feature.get("type")) for feature in features[3:])
    if layout not in LAYOUTS:
        raise ValueError("Unsupported editable feature history in native part template")
    return layout


def _default_plane_role(datum):
    if datum.TypeId != "PartDesign::Plane":
        return None
    # The GUI may add a numeric suffix to labels already used in another open document.
    label = re.sub(r"\d{3,}$", "", datum.Label)
    expected = DEFAULT_NORMALS.get(label)
    if expected is None or datum.Placement.Base.Length > 1e-8:
        return None
    normal = datum.Placement.Rotation.multVec(App.Vector(0, 0, 1))
    return label if abs(normal.dot(App.Vector(*expected))) > 1 - 1e-10 else None


def validate_document(doc, expected=None):
    bodies = [obj for obj in doc.RootObjects if obj.TypeId == "PartDesign::Body"]
    if len(bodies) != 1 or doc.RootObjects != bodies:
        raise ValueError("Native part templates require one standalone Part Design body")
    body = bodies[0]
    datums = [obj for obj in body.Group if obj.TypeId in {"PartDesign::Line", "PartDesign::Plane"}]
    operations = [obj for obj in body.Group if obj not in datums]
    layout = tuple(obj.TypeId for obj in operations)
    if layout not in LAYOUTS or (expected is not None and layout != expected):
        raise ValueError("Unsupported editable feature history in native part template")
    if body.Tip != operations[-1] or any(obj.ExpressionEngine for obj in (body, *body.Group)):
        raise ValueError("Native part templates require the last editable feature without expressions")
    standard = [(obj, role) for obj in datums if (role := _default_plane_role(obj)) is not None]
    if len(standard) != len({role for _, role in standard}):
        raise ValueError("Unsupported duplicate datum names in native part template")
    known = [obj for obj, _ in standard]
    if "PartDesign::LinearPattern" in layout:
        pattern = operations[layout.index("PartDesign::LinearPattern")]
        direction, _ = pattern.Direction
        if direction in datums and direction.Name == "PatternDirection":
            known.append(direction)
    if layout[-1] == "PartDesign::Mirrored":
        plane, _ = operations[-1].MirrorPlane
        if plane in datums and plane.Name == "MirrorPlane":
            known.append(plane)
    unused = [f"{obj.Label} ({obj.Name})" for obj in datums if obj not in known]
    if unused or len(known) != len(set(known)):
        raise ValueError("Unsupported reference geometry in native part template"
                         + (" (" + ", ".join(unused) + ")" if unused else ""))
    return body, operations


def open_template(path, *, new_name=None):
    from . import doc_name, part

    path = Path(path)
    archive = _archive()["read_archive"](path)
    streams = archive.streams
    definition = streams[DEFINITION].expanded
    if definition[_mode_position(definition)] != 1:
        raise ValueError("Expected genuine native SOLIDWORKS part template mode")
    if set(streams) != GENERATED_STREAMS and sha256(archive.data).hexdigest() not in NATIVE_WITNESSES:
        raise ValueError("Unsupported native part template members")
    if read_classes(streams["Contents/Config-0"].expanded)[:1] != [(0, "moPart_c")]:
        raise ValueError("Expected a single measured native part configuration")
    layout = _feature_layout(path)
    label = new_name or path.stem
    doc = App.newDocument(doc_name(label))
    try:
        doc.Label = label
        _, how = part.open_part(str(path), doc, read_tree=True)
        if how != "tree":
            raise ValueError("The native part template did not reconstruct as editable features")
        validate_document(doc, layout)
        meta = dict(doc.Meta)
        if new_name is None:
            meta["FreeWorksSourceKind"] = "prtdot"
        else:
            meta.pop("FreeWorksSource", None)
            meta.pop("FreeWorksSourceKind", None)
        doc.Meta = meta
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def write_from_generated_part(ordinary, template):
    api = _archive()
    archive = api["read_archive"](ordinary)
    if set(archive.streams) != GENERATED_STREAMS:
        raise ValueError("Unexpected streams in generated native part")
    definition = archive.streams[DEFINITION].expanded
    index = _mode_position(definition)
    if definition[index] != 0:
        raise ValueError("Expected ordinary mode on the generated native part")
    changed = definition[:index] + b"\x01" + definition[index + 1:]
    payload = api["rewrite_archive"](archive, {DEFINITION: changed}, relocate=True)
    recovered = api["parse_archive"](payload)
    contents = {name: entry.expanded for name, entry in archive.streams.items()}
    contents[DEFINITION] = changed
    if list(recovered.streams) != list(archive.streams) or {
            name: entry.expanded for name, entry in recovered.streams.items()} != contents:
        raise ValueError("Native template conversion changed other part records")
    with template.open("xb") as destination:
        destination.write(payload)

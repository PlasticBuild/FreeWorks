# SPDX-License-Identifier: LGPL-2.1-or-later
"""Create a native tapered Loft and circular through-all Cut from editable features."""

from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from struct import error as StructError, unpack_from
from xml.etree.ElementTree import Element, ParseError, SubElement, fromstring
from zipfile import ZipFile
from zlib import error as CompressionError

import Part

from . import native_bored_loft as model, native_bored_loft_records as bore_records
from . import native_loft_author as author, native_loft_bounds as bounds, native_loft_records as loft_records
from . import native_loft_save as common
from .native_archive_cache import omit_display
from .native_named_configuration_records import XML_PART, config_records
from .sldtree import read_tree
from .sldtree.archive import read_names


ASSET_SHA256 = "d878fbfbf002b0b49d4317fb4bdaa16d8f820f77120faf09590ae1d9e40687fc"
APPEND_PIN = "FreeWorksNativeLoftAppendSourcePin"
UPSTREAM_IDS = {"Sketch1": 26, "Plane1": 28, "Sketch2": 29, "Loft1": 30}
UPSTREAM_CONSTRAINTS = {name: (False, False) for name in ("Sketch1", "Sketch2")}
APPEND_STREAMS = (*sorted(author.RECORD_NAMES), "Header2", "Contents/CMgr", bounds.KEYWORDS, XML_PART)
DEFAULTS = (
    (loft_records.LoftSize(.022, .011, .045), (0., 0., .004), 37),
    (loft_records.LoftSize(.024, .012, .0475), (-.002, .0015, .00375), 39),
)
LABELS = (
    ("Sketch1", "Sketch"), ("Plane1", "DatumPlane", "Plane"), ("Sketch2", "Sketch001"),
    ("Loft1", "AdditiveLoft", "Loft"), ("Sketch3", "Sketch002"), ("Cut-Extrude1", "Pocket"),
)


def candidate(doc):
    if doc.Meta.get("FreeWorksSourceKind"):
        return False
    return _has_stack(doc)


def _has_stack(doc):
    return any(obj.TypeId == "PartDesign::Body" and tuple(o.TypeId for o in model.operations(obj)) == model.TYPES
               for obj in doc.RootObjects)


def append_candidate(doc):
    return (not doc.Meta.get(model.MARKER) and doc.Meta.get("FreeWorksSourceKind") == "sldprt"
            and bool(doc.Meta.get(APPEND_PIN) or doc.Meta.get(common.MARKER)) and _has_stack(doc))


def _measure(doc, body, *, appended=False, tip=None):
    features = model.operations(body)
    if tip is not None:
        common._require(features and features[-1] == tip)
        features = features[:-1]
    common._require(tuple(obj.TypeId for obj in features) == model.TYPES
                    and all(obj.Label in labels for obj, labels in zip(features, LABELS, strict=True))
                    and not body.BaseFeature, "Expected a centered Loft and one through-all Pocket")
    lower, datum, upper, loft, bore, _ = features
    for sketch in (lower, upper, bore):
        common._require(sketch.AttachmentOffset.isIdentity() and not sketch.ExternalGeometry,
                        "Use the original XY plane and offset datum for the Loft and Cut sketches")
    xy, = (obj for obj in body.Origin.OriginFeatures if obj.Role == "XY_Plane")
    for feature, parent in ((lower, xy), (datum, xy), (upper, datum), (bore, xy)):
        support = feature.AttachmentSupport
        if (feature in (lower, bore) or appended and feature == datum) and not support and feature.MapMode == "Deactivated":
            continue
        common._require(feature.MapMode in ("ObjectXY", "FlatFace") and len(support) == 1
                        and support[0][0] == parent and not any(support[0][1])
                        and not feature.MapReversed and feature.MapPathParameter == 0,
                        "Keep the Loft and Cut sketches on the XY plane or their offset datum")
    datum_expressions = [(".Placement.Base.z", "D1")] if appended else []
    common._require(datum.ExpressionEngine == datum_expressions and not loft.BaseFeature and not loft.Ruled and not loft.Reversed
                    and not loft.Midplane and not (loft.UpToFace or loft.UpToFace2 or loft.UpToShape or loft.UpToShape2),
                    "Use a single additive Loft with a fixed height datum")
    flags = tuple(common.profile_constraints(item) for item in (lower, upper, bore))
    common._require(flags[:2] == ((False, False), (False, False)) and not flags[2][0],
                    "This Loft and Cut layout supports a driving bore radius and freely sized Loft circles")
    height = datum.D1.Value if appended else datum.AttachmentOffset.Base.z
    size, opening = model.measure_stack(doc, body, features, height, tip=tip)
    return size, opening, flags[2][1]


@lru_cache(maxsize=2)
def _defaults(driven):
    try:
        data = (author.TRIAL / "bored-loft-records.zip").read_bytes()
    except OSError as exc:
        raise ValueError("The bundled Loft and Cut records are unavailable") from exc
    common._require(sha256(data).hexdigest() == ASSET_SHA256, "The bundled Loft and Cut records changed")
    with ZipFile(BytesIO(data)) as archive:
        return {name: archive.read(f"R{int(driven)}/{name}") for name in author.RECORD_NAMES}


def _indices(leaf, size, opening, driven, cut_id, codec, *, revision=142):
    extra = author._index_streams(leaf, size, codec, (False, False), revision=revision)
    keywords = fromstring(extra[bounds.KEYWORDS][1:])
    bore = SubElement(keywords, "Sketch", id="31", Name="Sketch3", Dissectable="true")
    if driven:
        SubElement(bore, "Dimension", Name="D1").text = f"R{opening[2] / .0254:.4f}"
    keywords.insert(0, Element("Extrusion", id=str(cut_id), Name="Cut-Extrude1", Type="Cut-Extrude",
                               Dissectable="true", DissectableChildren="31", DissectableRoot="true"))
    extra[bounds.KEYWORDS] = codec["index"]["xml_stream"](keywords, b"\x86")
    return extra


def streams(leaf, size, opening, driven):
    author._check_leaf(leaf)
    codec = author._encoders()
    defaults = _defaults(driven)
    original_size, original_opening, cut_id = DEFAULTS[driven]
    result = {**defaults, "Header2": defaults[bounds.HEADER]}
    result.update(bore_records.replacements(result, original_size, size, original_opening, opening, update_labels=False))
    result.update(_indices(leaf, size, opening, driven, cut_id, codec))
    result.update(author._envelope(codec))
    return result


def write(doc, body, staged):
    size, opening, driven = _measure(doc, body)
    content = streams(staged.name, size, opening, driven)
    data = author._encoders()["build"](dict(sorted(content.items())))
    with staged.open("xb") as output:
        output.write(data)
    expected = {**UPSTREAM_CONSTRAINTS, "Sketch3": (False, driven)}
    model.verify_staged(body, staged, (size, opening), expected)


def _upstream_ids(history):
    return {row.value: row.object_id for row in read_names(history)
            if row.object_id is not None and row.value in UPSTREAM_IDS}


def _qualify_prefix(payload, tree):
    common._require(tree is not None and [item["name"] for item in tree["features"]
                    if item["name"] not in model.ORIGIN_PLANES] == list(UPSTREAM_IDS)
                    and not any(row.get("suppressed") for row in tree["features"])
                    and common._tree_constraints(tree) == UPSTREAM_CONSTRAINTS,
                    "The original Loft has an unsupported tree or sketch constraint")
    size = common._values(tree)
    codec, archive, content = loft_records._inputs(payload, size, size)
    configs, active, _, files = config_records(content, XML_PART, "PART", expected_slots=(0,))
    manifest = fromstring(content[XML_PART])
    ext, = manifest.findall(".//{*}swExtFeatureList")
    common._require(configs[active][0] == "Default" and len(files) == 1 and ext.get("swObjCount") == "0" and not len(ext),
                    "Use the single Default configuration without external feature references")
    common._require(_upstream_ids(content[loft_records.HISTORY]) == UPSTREAM_IDS
                    and all(name in content for name in APPEND_STREAMS),
                    "The source has different native Loft feature identities")
    partition = content[loft_records.PARTITION]
    width, = unpack_from("<I", partition, 20)
    common._require(16000 <= width <= 32000, "Unmeasured original Loft geometry")
    raw, _ = loft_records._unframe(partition, 0, "partition", width)
    loft_records._replace_graph(raw, size, size)
    return codec, archive, content


def remember_prefix(doc, body, source, tree):
    """Pin a plain native Loft that can accept a local circular Pocket."""
    if doc.Meta.get(common.MARKER) or not tree["features"][-1].get("native_loft_profiles"):
        return
    try:
        payload = common._source(source)
        _qualify_prefix(payload, tree)
        common._require(loft_records.same_size(common._values(tree), common._measure(body)))
    except (ValueError, OSError, KeyError, AttributeError, StructError, CompressionError, ParseError, Part.OCCError):
        return
    doc.Meta = {**doc.Meta, APPEND_PIN: sha256(payload).hexdigest()}


def append(doc, body, source, staged):
    payload = common._source(source)
    pin = doc.Meta.get(APPEND_PIN) or doc.Meta.get(common.MARKER)
    common._require(sha256(payload).hexdigest() == pin, "The original Loft changed since Open")
    tree = read_tree(str(source))
    codec, archive, original = _qualify_prefix(payload, tree)
    size, opening, driven = _measure(doc, body, appended=True)
    content = streams(staged.name, size, opening, driven)
    # Preserve the source's non-model members, including its property bags.
    # Rebuild only the solid, feature history, configuration and feature indexes.
    replacements = {name: content[name] for name in APPEND_STREAMS}
    labels = bounds.dimension_labels(original[bounds.KEYWORDS], common._values(tree), size)
    keywords = fromstring(labels[1:])
    additions = fromstring(content[bounds.KEYWORDS][1:])
    keywords.insert(0, additions.find("Extrusion[@Name='Cut-Extrude1']"))
    keywords.append(additions.find("Sketch[@Name='Sketch3']"))
    replacements[bounds.KEYWORDS] = author._encoders()["index"]["xml_stream"](keywords, labels[:1])
    data = codec["rewrite_archive"](archive, replacements, relocate=True)
    data = omit_display(codec, codec["parse_archive"](data))
    updated = codec["parse_archive"](data).streams
    common._require(all(updated[name].expanded == member for name, member in original.items()
                        if name not in (*APPEND_STREAMS, "Contents/DisplayLists"))
                    and _upstream_ids(updated[loft_records.HISTORY].expanded) == UPSTREAM_IDS,
                    "Appending the cut changed unrelated native records")
    with staged.open("xb") as output:
        output.write(data)
    model.verify_staged(body, staged, (size, opening), {**UPSTREAM_CONSTRAINTS, "Sketch3": (False, driven)})
    common._require(common._source(source) == payload, "The original Loft changed during Save As")

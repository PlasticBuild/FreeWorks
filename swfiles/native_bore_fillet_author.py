# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author or append a constant-radius Fillet on the measured native Loft and Cut."""

from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from xml.etree.ElementTree import SubElement, fromstring
from zipfile import ZipFile

from . import native_bore_fillet as fillet, native_bore_fillet_records as records
from . import native_bored_loft as model, native_bored_loft_author as bore_author
from . import native_loft_author as author, native_loft_bounds as bounds, native_loft_records as loft
from . import native_loft_save as common
from .native_archive_cache import omit_display
from .native_bored_loft_records import BORE_LABEL, LABELS
from .native_named_configuration_records import XML_PART, config_records
from .sldtree import read_tree
from .sldtree.archive import read_names


RECORD_ASSETS = {
    True: ("bore-fillet-loft-records.zip", "dcf62a51104cc84d5495d87f43c26c6864ac631d54a155fa6c4cce3c69d5f2aa"),
    False: ("bore-fillet-lower-loft-records.zip", "8a87dd4c8992039b3a4ba532959165a6add163254552452e94f1d7f2347d97f4"),
}
DEFAULTS = (.00075, .000875)
IDS = (40, 41)


def _has_stack(doc):
    return any(obj.TypeId == "PartDesign::Body" and tuple(o.TypeId for o in model.operations(obj)) == fillet.TYPES
               for obj in doc.RootObjects)


def fresh_candidate(doc):
    return not doc.Meta.get("FreeWorksSourceKind") and _has_stack(doc)


def append_candidate(doc):
    return bool(doc.Meta.get(model.MARKER)) and _has_stack(doc)


@lru_cache(maxsize=4)
def _template(driven, upper):
    name, checksum = RECORD_ASSETS[upper]
    data = (author.TRIAL / name).read_bytes()
    common._require(sha256(data).hexdigest() == checksum, "The bundled bore Fillet records changed")
    with ZipFile(BytesIO(data)) as archive:
        return {name: archive.read(f"R{int(driven)}/{name}") for name in author.RECORD_NAMES}


def _feature_ids(history):
    return {row.value: row.object_id for row in read_names(history)
            if row.object_id is not None and row.value in (*LABELS, "Fillet1")}


def _entry(keywords, driven, radius):
    node = SubElement(keywords, "Feature", id=str(IDS[driven]), Name="Fillet1", Type="Fillet")
    SubElement(node, "Dimension", Name="D1").text = f"R{radius / .0254:.4f}"


def _replacements(leaf, size, opening, radius, driven, upper, *, labels=None):
    author._check_leaf(leaf)
    codec = author._encoders()
    default_size, default_bore, cut_id = bore_author.DEFAULTS[driven]
    changed = dict(_template(driven, upper))
    changed["Header2"] = changed[bounds.HEADER]
    changed.update(records.replacements(changed, default_size, size, default_bore, opening,
                                        DEFAULTS[driven], radius, upper=upper, update_labels=False))
    wide = codec["definition"]["wide"]
    for name in (bounds.HEADER, loft.HISTORY):
        common._require(changed[name].count(wide("Part1.SLDPRT")) == 1,
                        "The bore Fillet document reference is missing")
        changed[name] = changed[name].replace(wide("Part1.SLDPRT"), wide(leaf), 1)
    changed["Header2"] = changed[bounds.HEADER]
    indices = bore_author._indices(leaf, size, opening, driven, cut_id, codec, revision=163)
    changed[XML_PART] = indices[XML_PART]
    if labels is None:
        labels = indices[bounds.KEYWORDS]
    keywords = fromstring(labels[1:])
    _entry(keywords, driven, radius)
    changed[bounds.KEYWORDS] = codec["index"]["xml_stream"](keywords, labels[:1])
    return changed


def write(doc, body, staged):
    features = model.operations(body)
    common._require(tuple(obj.TypeId for obj in features) == fillet.TYPES and features[-1].Label in fillet.FILLET_LABELS,
                    "Expected a tapered Loft, a through-all Pocket and a single Fillet")
    sketch, cut, end = features[-3:]
    size, opening, driven = bore_author._measure(doc, body, tip=end)
    radius, upper = fillet.measure_radius(body, sketch, cut, end, size, opening)
    content = _replacements(staged.name, size, opening, radius, driven, upper)
    codec = author._encoders()
    content.update(author._envelope(codec))
    data = codec["build"](dict(sorted(content.items())))
    with staged.open("xb") as output:
        output.write(data)
    signature = {**bore_author.UPSTREAM_CONSTRAINTS, "Sketch3": (False, driven)}
    fillet.verify_staged(body, staged, (size, opening, radius), signature)


def _source_archive(payload, old_size, signature, *, existing=False):
    common._require(all(flags == (False, False) for label, flags in signature.items() if label != "Sketch3"),
                    "Changing the native Fillet edge requires freely sized Loft profiles")
    driven = signature["Sketch3"][1]
    codec, archive, original = loft._inputs(payload, old_size, old_size)
    configs, active, _, files = config_records(original, XML_PART, "PART", expected_slots=(0,))
    ext, = fromstring(original[XML_PART]).findall(".//{*}swExtFeatureList")
    cut_id = bore_author.DEFAULTS[driven][2]
    prefix = {**bore_author.UPSTREAM_IDS, "Sketch3": 31, "Cut-Extrude1": cut_id}
    expected = {**prefix, "Fillet1": IDS[driven]} if existing else prefix
    common._require(configs[active][0] == "Default" and len(files) == 1 and ext.get("swObjCount") == "0"
                    and not len(ext) and _feature_ids(original[loft.HISTORY]) == expected
                    and all(name in original for name in bore_author.APPEND_STREAMS),
                    "The original Loft and Cut have different native feature identities or external references")
    return codec, archive, original, {**prefix, "Fillet1": IDS[driven]}


def _labels(original, old_size, size, old_bore, opening, driven):
    labels = bounds.dimension_labels(original[bounds.KEYWORDS], old_size, size)
    if driven and not loft.near(old_bore[2], opening[2]):
        labels = bounds._dimension_label(labels, old_bore[2], opening[2], BORE_LABEL)
    return labels


def _apply(codec, archive, original, replacements, expected):
    common._require(_feature_ids(replacements[loft.HISTORY]) == expected,
                    "The changed Fillet records lost native feature identities")
    data = codec["rewrite_archive"](archive, replacements, relocate=True)
    data = omit_display(codec, codec["parse_archive"](data))
    updated = codec["parse_archive"](data).streams
    common._require(all(updated[name].expanded == content for name, content in original.items()
                        if name not in replacements and name != "Contents/DisplayLists"),
                    "Changing the Fillet altered unrelated native records")
    return data


def retarget(payload, leaf, former, live, signature):
    old_size, old_bore, old_radius = former
    size, opening, radius, upper = live
    driven = signature["Sketch3"][1]
    codec, archive, original, expected = _source_archive(payload, old_size, signature, existing=True)
    # Keep the selection, rollback, active headers and configuration index together.
    replacements = _replacements(leaf, size, opening, radius, driven, upper)
    replacements["Contents/CMgr"] = author._envelope(author._encoders())["Contents/CMgr"]
    labels = _labels(original, old_size, size, old_bore, opening, driven)
    if not loft.near(old_radius, radius):
        labels = bounds._dimension_label(labels, old_radius, radius, records.FILLET_LABEL)
    replacements[bounds.KEYWORDS] = labels
    replacements.update(records.retarget_pmi(original, old_radius, radius, size.height, opening[2], driven))
    return _apply(codec, archive, original, replacements, expected)


def append(doc, body, source, staged):
    payload = common._source(source)
    common._require(sha256(payload).hexdigest() == doc.Meta.get(model.MARKER),
                    "The original Loft and Cut changed after Open")
    tree = read_tree(str(source))
    old_size, old_bore = model._values(tree)
    signature = model._signatures(tree)
    driven = signature["Sketch3"][1]
    codec, archive, original, expected = _source_archive(payload, old_size, signature)
    size, opening, radius, upper = fillet.measure(doc, body, signature)
    labels = _labels(original, old_size, size, old_bore, opening, driven)
    replacements = _replacements(staged.name, size, opening, radius, driven, upper, labels=labels)
    replacements["Contents/CMgr"] = author._envelope(author._encoders())["Contents/CMgr"]
    common._require(set(replacements) == set(bore_author.APPEND_STREAMS),
                    "Appending the Fillet changed the modeled stream roster")
    data = _apply(codec, archive, original, replacements, expected)
    with staged.open("xb") as output:
        output.write(data)
    fillet.verify_staged(body, staged, (size, opening, radius), signature)
    common._require(common._source(source) == payload, "The original Loft and Cut changed during Save As")

# SPDX-License-Identifier: LGPL-2.1-or-later
"""Append an editable stock-corner Fillet to the measured imported Combine."""

from hashlib import sha256
import json
from xml.etree.ElementTree import fromstring

from . import native_body_combine_save as combine
from . import native_combine_fillet_save as fillet
from . import native_fresh_combine_fillet as author
from .body_combine import BodyCombine, stock_corner_edge
from .native_archive_cache import DISPLAY, omit_display

_INDEX = "swXmlContents/Features"
_COMBINE_KEYWORD = b'<Feature id="41" Name="Boolean result" Type="Combine"/>'
_REPLACED = (combine.HISTORY, combine.PARTITION, combine.PMI, combine.CONFIG)
_SOURCES = {
    "Add": {
        "32972af4dfe9296ed2a4fe25bd16dfe3a5c7dc44ee2e2c821fe1566e6f234590",
        "703ebd49c00fe07dfe4028f3b8f8f9f642bb27482de94cc0b5929c28d2a4cc02",
    },
    "Subtract": {
        "8aa8903390e7d17527dddd4803b7739e570198722eb865bb533b71beaad4b9a6",
        "c38b0ddb632740945a983df12cc12df54c9ab215ed9446cba444912e3a664288",
    },
}


def candidate(doc):
    return bool(doc.Meta.get(combine.MARKER)) and any(
        obj.TypeId == "PartDesign::Body" and obj.Tip is not None and obj.Tip.TypeId == "PartDesign::Fillet"
        for obj in doc.RootObjects)


def _expanded(archive):
    return {name: record.expanded for name, record in archive.streams.items()}


def _inspect_source(streams):
    """Normalize the supported upstream geometry before comparing replaced data."""
    history = streams[combine.HISTORY]
    roles, rows, depths, selection = combine._history_records(history)
    layout = combine._LAYOUTS[selection]
    stock = combine._read_stock(history, roles)
    inset = combine._read_inset(history, roles)
    outline = tuple(combine._read_sketch_edges(history, roles, rows, axis, inset, stock) for axis in (0, 1))
    seed_depths, seed_outline = combine._SEED_DEPTHS, combine._ORIGINAL_EDGES
    seed_stock, seed_inset = combine._STOCK_SEED, combine._INSERT_ORIGIN
    before = combine._bounds(layout, depths, outline, inset, stock)
    after = combine._bounds(layout, seed_depths, seed_outline, seed_inset, seed_stock)
    normalized = combine._write_history(history, roles, rows, depths, seed_depths, layout.upper_pad)
    for axis, (old, seed) in enumerate(zip(outline, seed_outline, strict=True)):
        normalized = combine._write_outline_history(normalized, roles, rows, axis, old, seed)
    normalized = combine._write_corner(normalized, roles[3].offset, combine._STOCK_START_FIELDS, stock, seed_stock)
    normalized = combine._write_corner(normalized, roles[5].offset, combine._INSERT_START_FIELDS, inset, seed_inset)
    normalized = combine._write_outline_centers(normalized, roles, before, after)
    _, pmi = combine._write_annotations(streams[combine.KEYWORDS], streams[combine.PMI], depths, seed_depths)
    config = streams[combine.CONFIG]
    slots = (row.end() for row in combine._CONFIG_BOX.finditer(config) if row.end() + 80 <= len(config))
    normalized_config = combine.write_bounds(config, slots, before, after)
    header = streams[combine.HEADER]
    combine.require(streams["Header2"] == header, "The native Combine has more than one model header")
    signature = sha256(b"".join(sha256(item).digest() for item in (normalized, pmi, normalized_config))).hexdigest()
    return selection, signature, depths, before


def _no_external_features(streams):
    root = fromstring(streams[_INDEX])
    configs = root.findall("./{*}swConfigurationList/{*}swConfiguration")
    ext = root.find("./{*}swExtFeatureList")
    return (len(configs) == 1 and configs[0].get("swID") == "0" and configs[0].get("swName") == "Default"
            and ext is not None and ext.get("swObjCount") == "0" and len(ext) == 0)


def _replace_feature_records(archive, original, streams, modeled, keywords, before, after):
    changes = {name: modeled[name] for name in _REPLACED}
    changes[combine.KEYWORDS] = keywords
    if before != after:
        header = streams[combine.HEADER]
        combine.require(header == streams["Header2"], "The native Combine has more than one model header")
        changes[combine.HEADER] = combine.write_bounds(header, (len(header) - 160,), before, after)
        changes["Header2"] = changes[combine.HEADER]
        changes[combine.LIGHTWEIGHT] = combine.write_bounds(streams[combine.LIGHTWEIGHT], (4,), before, after)
    parse = archive["parse_archive"]
    result = omit_display(archive, parse(archive["rewrite_archive"](original, changes, relocate=True)))
    checked = _expanded(parse(result))
    expected = streams | changes
    expected.pop(DISPLAY, None)
    combine.require(checked == expected, "Editing the Fillet changed unrelated native records")
    return result, checked


def append(data, leaf, *, depths, selection, outline, inset, stock, radius):
    archive, _ = combine.codecs()
    parse = archive["parse_archive"]
    original = parse(data)
    streams = _expanded(original)
    combine.require({name for name in streams if name.endswith("-ResolvedFeatures")} == {combine.HISTORY}
                    and _no_external_features(streams), "Use one Default Combine configuration with no external features")
    current, signature, original_depths, original_bounds = _inspect_source(streams)
    mode = selection[0]
    combine.require(current == selection and signature in _SOURCES.get(mode, ()),
                    "This source Combine has no verified native Fillet append layout")
    modeled = author.build(leaf, depths, mode, radius, outline=outline, inset=inset, stock=stock)
    modeled = _expanded(parse(modeled))
    combine.require(streams["ModelStamps"][:4] == modeled["ModelStamps"][:4],
                    "The native Fillet geometry does not match the source operand references")
    row = fillet._RADIUS_INDEX.search(modeled[combine.KEYWORDS])
    combine.require(row is not None, "The added native Fillet has no dimension index")
    keywords = streams[combine.KEYWORDS]
    combine.require(keywords.count(_COMBINE_KEYWORD) == 1 and b'<Feature id="43"' not in keywords,
                    "The original Combine feature does not have a free Fillet slot")
    if depths != original_depths:
        keywords, _ = combine._write_annotations(keywords, streams[combine.PMI], original_depths, depths)
    keywords = keywords.replace(_COMBINE_KEYWORD, _COMBINE_KEYWORD + row[0], 1)
    target_bounds = combine._bounds(combine._LAYOUTS[selection], depths, outline, inset, stock)
    result, checked = _replace_feature_records(archive, original, streams, modeled, keywords,
                                               original_bounds, target_bounds)
    info = fillet._read(checked)
    combine.require((info.depths, info.outline, info.inset, info.stock, info.mode) ==
                    (depths, outline, inset, stock, mode) and combine.near(info.radius, radius),
                    "The appended native Fillet failed archive readback")
    return result


def write(doc, body, source, target):
    stamp = json.loads(doc.Meta[combine.MARKER])
    data = source.read_bytes()
    combine.require(sha256(data).hexdigest() == stamp["source"], "The original native Combine changed after Open")
    feature = body.Tip
    combine.require(feature is not None and feature.TypeId == "PartDesign::Fillet" and feature.Base,
                    "Add one Fillet to the original Combine")
    base, edges = feature.Base
    combine.require(isinstance(getattr(base, "Proxy", None), BodyCombine) and feature.BaseFeature == base
                    and feature.Placement.isIdentity() and not feature.ExpressionEngine
                    and not getattr(feature, "Suppressed", False) and "Invalid" not in feature.State
                    and not getattr(feature, "UseAllEdges", False)
                    and edges == [stock_corner_edge(base.BaseFeature, base.Shape)],
                    "Select only the full-height vertical edge at the stock's lower-left corner")
    selection = tuple(stamp["selection"])
    combine.require(selection in (combine._ADD, combine._STOCK_SUBTRACT)
                    and stamp.get("stock_origin_edits") and stamp.get("insert_origin_edits")
                    and stamp.get("outline_axes") == 2,
                    "Use the measured Add or stock-retained Subtract with two free rectangle corners")
    model, depths, live, outline, inset, stock = combine._live(
        doc, body, mode_edits=stamp.get("mode_edits", False), outline_axes=2,
        inset_edits=True, stock_edits=True, appended_fillet=feature)
    combine.require(model == stamp["model"] and live == selection,
                    "Keep the original Combine inputs and operation when adding the Fillet")
    radius = feature.Radius.Value / 1000
    payload = append(data, target.name, depths=depths, selection=selection, outline=outline,
                     inset=inset, stock=stock, radius=radius)
    with target.open("xb") as output:
        output.write(payload)
    fillet.verify_saved(body, target, radius, depths, mode=selection[0])
    combine.require(source.read_bytes() == data, "The original native Combine changed during Save As")

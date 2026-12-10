# SPDX-License-Identifier: LGPL-2.1-or-later
"""Remove the final stock-corner Fillet from a measured native Combine."""

from hashlib import sha256
import json

from . import native_body_combine_save as combine
from . import native_combine_fillet_save as fillet
from . import native_fresh_combine as terminal
from .body_combine import BodyCombine
from .native_combine_fillet_append import _expanded, _no_external_features, _replace_feature_records

_SOURCES = {
    "Add": {
        "5415231df1b082739e71df12fdd1cc0c536eb1edcdc767cd508aed54a8966be9",
        "129435b17709290f8701a3edd3913154427fb40e48178c467140653b3407f0d0",
        "12d1f715c77bcb55635ee9370f8b4c168eebc03605dbe75448bad8f25450e776",
    },
    "Subtract": {
        "92afb1f540a109d62c3f521707e6cfb12752feca4f298d0b4e49bc89808c5502",
        "bc46780fbe3251372f078090a2c60b9e2fc6baecbbb768669e0c85923514831a",
        "646764d353b8ff05f0ab41ca72ef05ad71ce216a47c4b5d983d18c3bb76a2e4d",
    },
}


def candidate(doc):
    return bool(doc.Meta.get(fillet.MARKER)) and any(
        obj.TypeId == "PartDesign::Body" and isinstance(getattr(obj.Tip, "Proxy", None), BodyCombine)
        for obj in doc.RootObjects)


def _source_signature(parse, data):
    normalized = fillet.rewrite(data, .00175, depths=combine._SEED_DEPTHS, outline=combine._ORIGINAL_EDGES,
                                inset=combine._INSERT_ORIGIN, stock=combine._STOCK_SEED)
    streams = _expanded(parse(normalized))
    info = fillet._read(streams)
    # Preserve the guard even when SOLIDWORKS and a previous FreeWorks save
    # represented equivalent copies of the radius with different rounding.
    history = combine.set_words(streams[combine.HISTORY], fillet._history_edits(info, info))
    return sha256(b"".join(sha256(data).digest() for data in
                           (history, streams[combine.PMI], streams[combine.CONFIG]))).hexdigest()


def remove(data, leaf, *, depths, selection, outline, inset, stock):
    archive, _ = combine.codecs()
    parse = archive["parse_archive"]
    original = parse(data)
    streams = _expanded(original)
    combine.require({key for key in streams if key.endswith("-ResolvedFeatures")} == {combine.HISTORY}
                    and _no_external_features(streams), "Use one Default Combine configuration with no external features")
    info = fillet._read(streams)
    combine.require(selection == (info.mode, 101, 102), "Keep the original Combine operation when removing the Fillet")
    combine.require(_source_signature(parse, data) in _SOURCES[info.mode],
                    "This source has no verified native Fillet removal layout")
    built = terminal.build(leaf, depths, selection, outline, inset=inset, stock=stock)
    modeled = _expanded(parse(built))
    combine.require(streams["ModelStamps"][:4] == modeled["ModelStamps"][:4],
                    "The native Combine geometry does not match the source operand references")
    keywords, count = fillet._RADIUS_INDEX.subn(b"", streams[combine.KEYWORDS])
    combine.require(count == 1, "The original Fillet is missing its native dimension index")
    if depths != info.depths:
        keywords, _ = combine._write_annotations(keywords, streams[combine.PMI], info.depths, depths)
    bounds = combine._bounds(combine._LAYOUTS[selection], depths, outline, inset, stock)
    written, checked = _replace_feature_records(archive, original, streams, modeled, keywords,
                                                fillet._bounds(info), bounds)
    history = checked[combine.HISTORY]
    roles, rows, observed_depths, operation = combine._history_records(history)
    observed_stock, observed_inset = combine._read_stock(history, roles), combine._read_inset(history, roles)
    observed_outline = tuple(combine._read_sketch_edges(history, roles, rows, axis, observed_inset, observed_stock)
                             for axis in (0, 1))
    combine.require((observed_depths, operation, observed_outline, observed_inset, observed_stock)
                    == (depths, selection, outline, inset, stock), "The terminal Combine failed archive readback")
    return written


def write(doc, body, source, target):
    stamp = json.loads(doc.Meta[fillet.MARKER])
    data = source.read_bytes()
    combine.require(sha256(data).hexdigest() == stamp["source"], "The original native Combine changed after Open")
    model, depths, selection, outline, inset, stock = combine._live(
        doc, body, outline_axes=2, inset_edits=True, stock_edits=True)
    combine.require(model == stamp.get("without_fillet"),
                    "Keep the original Combine inputs and operation when removing the Fillet")
    payload = remove(data, target.name, depths=depths, selection=selection, outline=outline, inset=inset, stock=stock)
    with target.open("xb") as output:
        output.write(payload)
    combine.verify_saved(body, target, depths, selection)
    combine.require(source.read_bytes() == data, "The original native Combine changed during Save As")

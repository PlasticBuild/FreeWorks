# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate one native 2024 D-profile sketch and Pad from FreeCAD driving dimensions."""
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from math import isclose
from pathlib import PureWindowsPath
from struct import pack
from xml.etree.ElementTree import SubElement, fromstring
from zipfile import ZipFile

from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION, require
from .native_corner_mirror_labels import history_labels, model_leaf
from .native_corner_pattern_pitch_geometry import _decoded
from .native_corner_pocket_journal import Journal, _NEW
from .native_corner_pocket_labels import _located, _names, _replace
from .native_corner_replay_input import _keys, _name
from .native_counterbore_pmi import PMI
from .native_d_profile_partition import edit_partition
from .native_d_profile_records import edit_records
from .native_d_profile_save import definition, pad_depth
from .native_formed_recipient_metadata import DISPLAY_STAMP
from .native_grid_labels import _wide
from .native_loft_author import TRIAL, _check_leaf, _encoders, _envelope
from .native_mirror_body_names import set_active_name
from .native_obround_config import reframe_title
from .native_patterned_cut_radius_rollback import frame
from .native_patterned_pmi import _database, _record
from .sldtree import read_tree
from .sldtree.archive import read_names, read_scalars
from .sw2fc import xt


_BASE_NAMES = ("DProfileSketch", "DProfilePad", "D_ArcRadius", "D_LineHeight")
_MODEL = "FreeWorksDProfile"


@lru_cache(maxsize=1)
def _records():
    raw = (TRIAL / "d-profile-model-2024.bin").read_bytes()
    require(sha256(raw).hexdigest() == "2979e2465db857cf4543c901dfc92e4a804b1a9e8ad462b9b6ee36bc3e8029d4",
            "The bundled D-profile model records changed")
    with ZipFile(BytesIO(raw)) as archive:
        require(set(archive.namelist()) == {CONFIG, HEADER, HISTORY, LIGHTWEIGHT, PARTITION}
                and len(archive.namelist()) == 5, "Incomplete D-profile authoring resource")
        return {k: archive.read(k) for k in archive.namelist()}


def _body_name(partition, pad_name):
    graph, tail, delta = _decoded(partition)
    active, *previous = Journal(delta, _NEW, graph, expected_marks=3).replay()
    require(all(n.type != 98 for state in previous for n in state.values()),
            "Unexpected native D-profile body name before the Pad")
    keys = _keys(active)
    entry, = [n for n in active.values() if n.type == 98]
    body, = [n for n in active.values() if n.type == 12]
    owner, = [n for n in active.values() if n.type == 81 and n["fields"] == [entry.index, 0]]
    require(keys[entry.index] == (98, 83, 0) and _name(entry) == _BASE_NAMES[1]
            and owner["owner"] == body.index and keys[owner["definition"]] == (80, "SWIMPLICITBODYNAME_ID_U"),
            "The name does not belong to the native D-profile body")
    set_active_name(graph, entry.index, expected=_BASE_NAMES[1], name=pad_name)
    return frame(graph.encode(xt)) + tail


def _feature_names(streams, names):
    sketch, pad, radial, chord = names
    history = streams[HISTORY]
    rows = read_names(history)
    owners = {r.object_id: r for r in rows if r.object_id is not None}
    _names([sketch, pad, *(r.value for i, r in owners.items() if i not in (26, 34))])
    _names([radial, chord])
    require(set(owners) >= {26, 34}, "The native D-profile feature rows are missing")
    by_offset = {r.offset: r for r in rows}
    dims = [r for r in read_scalars(history, rows, sw_version=17000) if not r.retired]
    require([d.object_id for d in dims] == [27, 28, 29]
            and owners[26].offset < dims[0].name_offset < dims[1].name_offset < owners[34].offset
            and dims[2].name_offset > owners[34].offset, "Unexpected D-profile dimension owners")
    targets = {26: sketch, 34: pad, 27: radial, 28: chord}
    entries = {26: owners[26], 34: owners[34], 27: by_offset[dims[0].name_offset], 28: by_offset[dims[1].name_offset]}
    require(tuple(entries[k].value for k in targets) == _BASE_NAMES, "The bundled D-profile labels changed")
    streams[HISTORY] = history_labels(history, entries, targets)
    header = streams[HEADER]
    edits = []
    for owner in (26, 34):
        prefix = pack("<I", owner)
        edits.append(_located(header, prefix + _wide(owners[owner].value), prefix + _wide(targets[owner])))
    streams["Header2"] = streams[HEADER] = _replace(header, edits)
    if pad != _BASE_NAMES[1]:
        streams[PARTITION] = _body_name(streams[PARTITION], pad)


def build(leaf, names, radius_mm, chord_mm, depth_mm=8):
    _check_leaf(leaf)
    codec = _encoders()
    index, manager = codec["index"], codec["manager"]
    streams = {**_envelope(codec), **_records()}
    _feature_names(streams, names)
    sketch, pad, radial, chord = names
    streams["ModelStamps"] = pack("<III", index["CREATION_TIME"], 118, 105)
    streams[DISPLAY_STAMP] = pack("<IH", 118, 0)
    streams["Contents/CMgr"] = manager["encode"](manager["Configuration"](
        PureWindowsPath(leaf).stem, body_id=101, producer_id=34))
    streams["swXmlContents/Features"] = index["generate_index"](leaf, revision=118)
    keywords = fromstring(index["generate_keywords"](_MODEL + ".SLDPRT", 2.5, 8)[1:])
    pad_entry, = keywords.findall("Extrusion")
    pad_entry.set("id", "34")
    pad_entry.set("Name", pad)
    sk, = keywords.findall("Sketch[@id='26']")
    sk.set("Name", sketch)
    sk.remove(sk.find("Dimension"))
    for label, value in ((radial, "R0.39"), (chord, "0.79")):
        SubElement(sk, "Dimension", Name=label).text = value
    streams[KEYWORDS] = index["xml_stream"](keywords, b"\x86")
    original = streams[CONFIG]
    streams = model_leaf(streams, leaf)
    original_name, streams[CONFIG] = reframe_title(original, streams[CONFIG])
    require(original_name == _MODEL, "Unexpected D-profile authoring resource title")
    streams[PMI] = _database((
        _record(leaf, ("D1@" + pad).encode(), b"Linear", .008, b"<DIM>", 1, 0),
        _record(leaf, (chord + "@" + sketch).encode(), b"Linear", .020, b"<DIM>", 0, 11),
        _record(leaf, (radial + "@" + sketch).encode(), b"Radial", .010, b"R<DIM>", 0, 10)))
    sizes = (.010, .020, radius_mm / 1000, chord_mm / 1000)
    streams.update(edit_records(streams, *sizes, depth=depth_mm / 1000))
    streams[PARTITION] = edit_partition(streams[PARTITION], *sizes, depth=depth_mm / 1000)
    return codec["build"](dict(sorted(streams.items())))


def write(doc, body, target, same_solid):
    from .native_d_profile_author_profile import measure
    names, dimensions = measure(doc, body)
    depth = body.Tip.Length.Value
    with target.open("xb") as file:
        file.write(build(target.name, names, *dimensions, depth_mm=depth))
    tree = read_tree(str(target))
    written_names, saved = definition(tree)
    require(written_names == names and isclose(pad_depth(tree), depth, abs_tol=1e-8, rel_tol=0)
            and all(isclose(a,b,abs_tol=1e-8,rel_tol=0) for a,b in zip(saved, dimensions))
            and same_solid(body, target), "The authored D-profile sketch, Pad or solid differs from the FreeCAD model")


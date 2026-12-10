# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update native D3 and its presentation on a two-instance obround Pocket pattern."""
from hashlib import sha256
from math import isclose, isfinite
from struct import pack, pack_into, unpack_from

from .native_body_position import CONFIG, HISTORY, KEYWORDS, require
from .native_corner_mirror_labels import _declaration, _string
from .native_corner_pattern_pitch_records import _annotations, _D1_PREFIX
from .native_corner_pattern_pitch_xml import update_indexed_pitch
from .native_counterbore_pmi import PMI, caption_offset
from .native_cylinder_2024_records import _length_format
from .native_grid_labels import _wide
from .native_obround_pmi_identity import _CONFIG
from .sldtree.archive import read_classes, read_names, read_scalars


# An actual displayed D3 includes its copied attachment at +55. The three
# projection distances are obtained from the displayed endpoints by subtraction.
_D3_LAYOUT = {
    False: {
        "185e34d6fa37cf10115c39a4ed0989467633af9551f0d34707d3540860453959",
        # Four independent terminal-pattern native saves advanced only the
        # presentation flag at D3+538 from 0x80 to 0x82.
        "90fed443115dd655ca9dbe45426706fe23cdd087b21dbd5afb34915c2b773c79",
    },
    True: {"ad32b5b853bece3b0c09b0f246adee9a6c3078afb2c56b3a70000da6d7532850"},
}


def _distances(seed_x, pitch):
    end = seed_x + pitch
    projected = end - seed_x
    return ((0, pitch), (55, end), (389, projected), (413, projected),
            (559, projected), (583, pitch))


def _history(history, old, new):
    names = read_names(history)
    owners = [n for n in names if n.object_id is not None]
    mirrored = owners[-1].object_id == 52
    roster = [26, 35, 36, 44, 51] + ([52] if mirrored else [])
    features = owners[-len(roster):]
    require([n.object_id for n in features] == roster, "Expected the obround Pad, Pocket and linear pattern")
    pattern = features[4]
    stop = features[5].offset if mirrored else len(history)
    require(history[:pattern.offset].endswith(b"moLPattern_c") and
            (not mirrored or history[:stop].endswith(b"moMirrorPattern_c")),
            "Unexpected obround pattern or Mirror owner")
    dims = [n for n in names if pattern.offset < n.offset < stop and n.value in ("D1","D2","D3","D4","D5","D6")]
    require([n.value for n in dims] == ["D1", "D3", "D2", "D4", "D5", "D6"] and
            dims[1].offset - dims[0].offset == 1500, "Different pattern dimensions or direction")
    count_at = dims[0].offset + 2 + len(_wide(dims[0].value))
    require(history.startswith(_D1_PREFIX + pack("<I3xI", 2, 45), count_at),
            "The native pattern must have two instances in its first direction")
    start = next((n for n in names if features[1].offset < n.offset < features[2].offset and n.value == "D1"), None)
    require(start is not None, "Missing Pad datum")
    scalars = read_scalars(history, [start, dims[1]], sw_version=17000)
    require(len(scalars) == 2 and [r.object_id for r in scalars] == [30,46] and
            all(not r.retired for r in scalars), "Unrecognized Pad or pattern driving dimension")
    pad, pitch = scalars
    at = pitch.offset
    require(at == dims[1].offset + 32 and isclose(pitch.value, old, rel_tol=0, abs_tol=2e-15),
            "The pitch disagrees with its driving D3")
    # Validate the full measured dimension record after independently binding
    # the Pad height and native attachment points in model space.
    window = bytearray(history[at-42:at+604])
    require(len(window) == 646, "Truncated obround pattern dimension")
    seed_x, seed_y, height = unpack_from("<3d", history, at+31)
    require(seed_x == .003 and seed_y == .002125 and height == pad.value and
            isfinite(height) and height > 0, "Different seed position or invalid Pad height")
    previous = _distances(seed_x, pitch.value)
    for i, expected in (*previous, (47, height), (71, height), (236, -height)):
        require(isclose(unpack_from("<d", history, at+i)[0], expected, rel_tol=0, abs_tol=2e-15),
                "A stored D3 attachment or projection disagrees with the pattern")
        window[42+i:50+i] = bytes(8)
    require(sha256(window).hexdigest() in _D3_LAYOUT[mirrored], "Unknown obround pattern annotation layout")
    changed = bytearray(history)
    if old != new:
        for relative, value in _distances(seed_x, new):
            pack_into("<d", changed, at+relative, value)
    return bytes(changed), pattern.value


def rewrite_records(streams, *, before_mm, after_mm):
    """Return the changed source streams for an obround pattern pitch edit, in millimetres."""
    require(all(isfinite(v) and v > 0 for v in (before_mm, after_mm)), "Use a finite positive pattern pitch")
    old, new = before_mm / 1000, after_mm / 1000
    history, label = _history(streams[HISTORY], old, new)
    cfg = streams[CONFIG]
    require(_length_format(cfg, read_classes(cfg)) == (.0254, 2), "Unexpected units in the native pattern index")
    title, _ = _string(cfg, _declaration(cfg, b"moNodeName_c"))
    bare = b"<objID=0>"
    local = bare + _CONFIG + (title + ".SLDPRT>").encode("utf8")
    pmi = streams[PMI]
    for name, subtype in (("D1", b""), ("D3", b"Linear")):
        caption_offset(pmi, (name+"@"+label).encode("utf8"), b"<DIM>", subtype,
                       dimension_type=1, reference_owner=bare, qualified_owner=local)
    annotations = _annotations(pmi, label, 2, old, new)
    keywords = update_indexed_pitch(streams[KEYWORDS], label, 2, before_mm, after_mm)
    replacements = {HISTORY: history, PMI: annotations, KEYWORDS: keywords}
    return {key: data for key, data in replacements.items() if streams[key] != data}


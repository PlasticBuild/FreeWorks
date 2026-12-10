# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resolve the two distinct native seed selections for a 2024 Pocket array followed by a Mirror."""
from copy import deepcopy
from hashlib import sha256
from math import isclose
from struct import pack, unpack_from

from ..native_grid_labels import _wide
from .named_rectangles import annotate as annotate_rectangles


_TYPES = ["ProfileFeature", "Extrusion", "ProfileFeature", "Cut", "LPattern", "MirrorPattern"]
# Shaded/cache fields before offset 133 are outside the persistent selections.
# A native rebuild and resave advances both the pattern and Mirror reference
# sequences. Qualify each pattern record with its observed Mirror records.
_SELECTION_LAYOUTS = {
    "d5cbde7758af7e6df10ee922011f823f560b9edcc508801a1285c81f8ec1fd4f": {
        1: "15610c1dcb5262d7519cb475d61baff412e0035507fb431915c4374e88c2b9c7",
        2: "a2b56e298109e240ce9265d1365481859ccb95eaa9e69c227e32638e920fae90",
    },
    "0ffb92155418676f70dd561bf25d96a145ea2656c9a829cfc8a85ab9f2833766": {
        1: "d44c4673bf3bede93a30ae3e50835286feb5cee0dc988315d960f8508d4b4ce0",
        2: "0bf1aeb2beadad63a5fec8feff2c85df4fc15c2c811117c8b4e30f79df486557",
    },
    "c8a4cb5209ff06a72b1a5439541a8822876729d2444040a5660ac6d57c312690": {
        1: "48247908ef8e9731f94ccadfe969c73ecd4687369949bf7b7becb2c8dfadf8d8",
        2: "01c24569a8301f71524c9ad7e510c1cddd4989a28bf1e10edbb4ba60a1625b8c",
    },
}
_SELECT = 0x8055
_PATTERN_REF = 0x01b5
_POCKET_REF = 0x0177


def selections(array, mirror, instances):
    """Read the actual feature-reference list; both alternatives produce the same B-rep."""
    if len(array) != 940 or len(mirror) not in (1213, 1215) or instances not in (2, 3):
        return None
    layout = _SELECTION_LAYOUTS.get(sha256(array[133:]).hexdigest())
    if (not layout or unpack_from("<I", array, 8)[0] != 51 or unpack_from("<I", mirror, 8)[0] != 52
            or unpack_from("<3H", array, 676) != (_SELECT, 1, _POCKET_REF)
            or unpack_from("<I", array, 508)[0] != 44):
        return None
    tag, count = unpack_from("<HH", mirror, 676)
    if tag != _SELECT or count not in (1, 2) or len(mirror) != 1211+2*count:
        return None
    handles = unpack_from(f"<{count}H", mirror, 680)
    if handles != (_PATTERN_REF, _POCKET_REF)[:count]:
        return None
    # The plane object appears both in the initial selection and the trailing
    # ownership records. Its plane frame independently identifies Z=0.
    if (any(unpack_from("<I", mirror, offset)[0] != 2 for offset in (219, 912+2*count, 995+2*count))
            or unpack_from("<6d", mirror, len(mirror)-110) != (0., 0., 0., 0., 0., 1.)):
        return None
    if unpack_from("<I", mirror, 600)[0] != {2: 393, 3: 414}[instances]:
        return None
    if sha256(mirror[133:600]+bytes(2)+mirror[602:]).hexdigest() != layout[count]:
        return None
    return [51, 44][:count]


def replace_originals(history, mirror_name, *, old_ids, new_ids):
    """Rewrite only the selected feature-ref array of a qualified stacked Mirror."""
    from .archive import read_names
    old_ids, new_ids = list(old_ids), list(new_ids)
    if any(ids not in ([51], [51, 44]) for ids in (old_ids, new_ids)):
        raise ValueError("Select the original linear pattern, optionally followed by its Pocket")
    names = read_names(history)
    pat = [n for n in names if n.object_id == 51]
    tip = [n for n in names if n.object_id == 52 and n.value == mirror_name]
    if len(pat) != 1 or len(tip) != 1:
        raise ValueError("Ambiguous native pattern or terminal Mirror owner")
    pat, tip = pat[0], tip[0]
    if history[pat.offset-12:pat.offset] != b"moLPattern_c" or history[tip.offset-17:tip.offset] != b"moMirrorPattern_c":
        raise ValueError("The original linear pattern or Mirror record changed")
    start = pat.offset+2+len(_wide(pat.value))
    finish = tip.offset+2+len(_wide(tip.value))
    array, mirror = history[start:start+940], history[finish:]
    candidates = [n for n in (2, 3) if selections(array, mirror, n) == old_ids]
    if len(candidates) != 1:
        raise ValueError("Cannot identify the original feature selection of the native Mirror")
    handles = (_PATTERN_REF, _POCKET_REF)[:len(new_ids)]
    selected = pack("<H", len(handles)) + pack(f"<{len(handles)}H", *handles)
    result = mirror[:678] + selected + mirror[680+2*len(old_ids):]
    if selections(array, result, candidates[0]) != new_ids:
        raise ValueError("The new native Mirror selection disagrees with its owners")
    return history[:finish]+result


def annotate(tree, history, names, scalars, partition):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    if [f["type"] for f in features] != _TYPES:
        return
    owners = {r.object_id: r for r in names if r.object_id in (2, 26, 34, 35, 44, 51, 52)}
    ids = (26, 34, 35, 44, 51, 52)
    if set(owners) != {2, *ids} or any(owners[i].value != f["name"] for i, f in zip(ids, features)):
        return
    stock_sketch, pad, cut_sketch, cut, pattern, mirror = features
    plane = owners[2].value
    if (not any(f.get("kind") == "plane" and f["name"] == plane for f in tree["features"])
            or stock_sketch.get("parents") != [plane] or cut_sketch.get("parents") != [plane]
            or pattern.get("parents") != [cut["name"], pad["name"]]
            or mirror.get("parents") != [pattern["name"], cut["name"], pad["name"]]
            or not (pad.get("both_directions") and cut.get("both_directions"))
            or pattern.get("D2TotalInstances") != 1):
        return
    pat, tip = owners[51], owners[52]
    if history[pat.offset-12:pat.offset] != b"moLPattern_c" or history[tip.offset-17:tip.offset] != b"moMirrorPattern_c":
        return
    start = pat.offset+2+len(_wide(pat.value))
    finish = tip.offset+2+len(_wide(tip.value))
    n, pitch = pattern.get("D1TotalInstances"), pattern.get("D1Spacing")
    sources = selections(history[start:start+940], history[finish:], n)
    if sources is None or not pitch or not (10 < pitch and (n-1)*pitch+10 < 40):
        return
    ancestors = deepcopy(features[:4])
    annotate_rectangles({"features": ancestors}, history, names, scalars, partition, class_shift=8)
    for sketch, size in ((ancestors[0], .04), (ancestors[2], .01)):
        profile = sketch.get("sketch", {})
        dims = profile.get("dimensions", [])
        if (profile.get("rectangle_anchor", {}).get("kind") != "origin" or len(dims) != 2
                or not all(isclose(d["system_value"], size, abs_tol=1.e-10) for d in dims)):
            return
        profile["native_plane_support"] = plane
    stock_sketch.update(ancestors[0])
    cut_sketch.update(ancestors[2])
    pattern.update(kind="native_corner_linear_pattern", source_id=51)
    originals = [owners[i].value for i in sources]
    native_parents = [51, 2] if len(sources) == 1 else [2, 51, 44]
    mirror.update(kind="native_corner_pattern_mirror", source_id=52, geometry_pattern=False,
                  originals=originals, source_ids=sources, plane=plane, parents=[*originals, plane],
                  native_parent_ids=native_parents)
    mirror.pop("seed_candidates", None)

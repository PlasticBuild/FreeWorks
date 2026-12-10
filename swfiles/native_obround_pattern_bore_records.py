# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move or resize the obround stock sketch's through-hole beneath its patterned Pocket."""
from math import dist
from struct import pack_into, unpack_from

from .native_body_position import HISTORY, KEYWORDS, require
from .native_counterbore_pmi import PMI, caption_offset
from .native_obround_hole_position import inspect_history
from .native_obround_pattern_indices import _inspect
from .native_obround_pattern_pocket_depth import _index
from .native_obround_pmi_identity import _CONFIG
from .native_obround_pocket_parent_bore import rewrite_stock_profile
from .sldtree.archive import read_names, read_scalars


def _stock(history):
    names = read_names(history)
    owners = [n for n in names if n.object_id is not None]
    require(len(owners) >= 5, "Expected the original obround stock and patterned Pocket")
    count = 6 if owners[-1].object_id == 52 else 5
    features = owners[-count:]
    require([f.object_id for f in features] == [26,35,36,44,51,52][:count], "Different curved pattern ancestry")
    sketch, pad = features[:2]
    drivers = [d for d in read_scalars(history, names, sw_version=17000)
               if sketch.offset < d.name_offset < pad.offset and not d.retired]
    require([d.object_id for d in drivers] == [28,29,27], "The stock sketch lost one of its three driving dimensions")
    diameter = drivers[1]
    label = next(n.value for n in names if n.offset == diameter.name_offset)
    circle = inspect_history(history[:features[2].offset], sketch.value, pad.value, label, diameter.value,
                             attached_pocket=True, pattern_followers=count-4)
    return features, circle, diameter.value


def stock_bore(history):
    """Return the native original circle's sketch center, driving diameter and geometric radius, in metres."""
    _, circle, diameter = _stock(history)
    return circle.center, diameter, dist(circle.center, circle.radial)


def rewrite_bore_records(streams, *, old_center_m, old_diameter_m, new_center_m, new_diameter_m):
    """Update the original sketch, selected top face, named PMI and index without reconstructing the other features."""
    history = streams[HISTORY]
    features, _, _ = _stock(history)
    pattern = features[4]
    changed, sketch, label, diameter, resized = rewrite_stock_profile(
        history[:pattern.offset], old_center_m=old_center_m, old_diameter_m=old_diameter_m,
        new_center_m=new_center_m, new_diameter_m=new_diameter_m, pattern_followers=len(features)-4)
    title, nodes, _, _, _ = _inspect(streams)
    require(sketch == features[0].value == nodes["26"].get("Name"), "The native index belongs to another stock sketch")
    if changed == history[:pattern.offset]:
        return {}
    result = {HISTORY:changed + history[pattern.offset:]}
    if resized:
        pmi = bytearray(streams[PMI])
        bare = b"<objID=12>"
        local = bare + _CONFIG + (title+".SLDPRT>").encode()
        at = caption_offset(pmi, (label+"@"+sketch).encode(), b"<MOD-DIAM><DIM>", b"Diameter",
                            object_id=12, reference_owner=bare, qualified_owner=local)
        require(unpack_from(">d",pmi,at)[0] == diameter, "Original through-hole PMI differs from the sketch diameter")
        pack_into(">d",pmi,at,new_diameter_m)
        result[PMI] = bytes(pmi)
        result[KEYWORDS] = _index(streams[KEYWORDS], nodes["26"], diameter, new_diameter_m,
                                  diameter_name=label,stock_sketch=True)
    return result

# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rewrite stock D1 and D2 in an origin-anchored 2024 Pad/Pocket feature stack."""
from math import isclose
from struct import unpack_from

from . import corner_pocket_dual_depth
from .native_archive_cache import omit_display
from .native_body_position import CONFIG, HISTORY, KEYWORDS, PARTITION, codecs, require
from .native_corner_pocket_resize_extents import replace_bounds
from .native_corner_stock_depth_geometry import rewrite_partition
from .native_counterbore_pmi import PMI
from .native_cylinder_2024_records import _length_format
from .part_save_version import format_from_streams
from .sldtree.archive import read_classes, read_names


def resize_with_cut(part, *, pocket, before_stock_mm, after_stock_mm, after_cut_mm, sketch_sizes_mm):
    from .native_corner_pocket import _rewrite

    # Shorten a shrinking cut before changing its stock. Lengthen a growing
    # cut afterward so every intermediate file retains the same topology.
    interim = tuple(min(pocket[key], after) for key, after in zip(("depth", "depth2"), after_cut_mm, strict=True))
    working = _rewrite(part, pocket, *interim, original_xy=sketch_sizes_mm)
    working = resize(working, before_mm=before_stock_mm, after_mm=after_stock_mm, cut_depths_mm=interim,
                     sketch_sizes_mm=sketch_sizes_mm)
    intermediate_cut = {**pocket, "depth": interim[0], "depth2": interim[1]}
    return _rewrite(working, intermediate_cut, *after_cut_mm, original_xy=sketch_sizes_mm)


def resize(part, *, before_mm, after_mm, cut_depths_mm, sketch_sizes_mm):
    codec = codecs()[0]
    archive = codec["parse_archive"](part)
    streams = {key: entry.expanded for key, entry in archive.streams.items()}
    require(format_from_streams(streams) == 17000 and len(sketch_sizes_mm) == 4
            and [k for k in streams if k.endswith("-ResolvedFeatures")] == [HISTORY],
            "Edit stock depths only on the supported SOLIDWORKS 2024 corner Pocket")
    h = streams[HISTORY]
    names = {n.object_id: n for n in read_names(h) if n.object_id is not None}
    require(all(key in names for key in (26, 34, 35, 44)), "Unsupported stock/sketch feature identities")
    owner = names[34]
    rows = corner_pocket_dual_depth.owned_depth_rows(h, feature_id=34, name=owner.value,
                                                     version=17000, following_profile_id=35)
    for key, obj, depth, sign in zip(("D1", "D2"), (29, 30), before_mm, (1, -1), strict=True):
        offset, dim_id, length = rows[key]
        require(dim_id == obj and isclose(length*1000, depth, rel_tol=0, abs_tol=1e-8)
                and unpack_from("<d", h, offset+71)[0] == sign*length, "The original stock depths disagree")
    unit, places = _length_format(streams[CONFIG], read_classes(streams[CONFIG]))
    history, keywords, annotations = corner_pocket_dual_depth.rewrite_depths(
        h, streams[KEYWORDS], streams[PMI], feature_id=34, name=owner.value, rows=rows,
        new_mm=dict(zip(("D1", "D2"), after_mm, strict=True)), display_places=places, display_unit=unit,
        following_profile_id=35)
    partition = rewrite_partition(streams[PARTITION], before_stock_mm=before_mm, after_stock_mm=after_mm,
                                  cut_depths_mm=cut_depths_mm)
    updates = replace_bounds(streams, history, sketch_sizes_mm, sketch_sizes_mm,
                             before_stock_mm=before_mm, after_stock_mm=after_mm)
    updates.update({KEYWORDS: keywords, PMI: annotations, PARTITION: partition})
    if before_mm == after_mm:
        return part
    changed = {k: v for k, v in updates.items() if v != streams[k]}
    return omit_display(codec, codec["parse_archive"](codec["rewrite_archive"](archive, changed, relocate=True)))

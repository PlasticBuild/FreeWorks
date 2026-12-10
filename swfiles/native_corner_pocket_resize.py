# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the four named sketch driving sizes in the measured origin-anchored corner Pocket."""
from .native_archive_cache import omit_display
from .native_body_position import CONFIG, HISTORY, KEYWORDS, PARTITION, codecs, require
from .native_corner_pocket_resize_annotations import rewrite_annotations
from .native_corner_pocket_resize_extents import replace_bounds
from .native_corner_pocket_resize_geometry import rewrite_partition
from .native_corner_pocket_resize_history import rewrite_history
from .native_counterbore_pmi import PMI
from .part_save_version import format_from_streams


def resize_archive(part, *, before_mm, after_mm, cut_depths_mm, stock_depths_mm=(15., 15.)):
    """Change stock width/height and Pocket width/height, retaining the native driving links."""
    codec = codecs()[0]
    archive = codec["parse_archive"](part)
    streams = {name: stream.expanded for name, stream in archive.streams.items()}
    require(format_from_streams(streams) == 17000 and [k for k in streams if k.endswith("-ResolvedFeatures")] == [HISTORY],
            "Unknown native generation or configuration for rectangular sketch edits")
    before, after = tuple(before_mm), tuple(after_mm)
    limits = (-stock_depths_mm[1] / 1000, stock_depths_mm[0] / 1000)
    partition = rewrite_partition(streams[PARTITION], before_mm=before, after_mm=after, cut_depths_mm=cut_depths_mm,
                                  stock_limits=limits)
    history = rewrite_history(streams[HISTORY], before, after)
    index, pmi = rewrite_annotations(streams[HISTORY], streams[CONFIG], streams[KEYWORDS], streams[PMI], before, after)
    updates = replace_bounds(streams, history, before, after,
                             before_stock_mm=stock_depths_mm, after_stock_mm=stock_depths_mm)
    updates.update({PARTITION: partition, KEYWORDS: index, PMI: pmi})
    changed = {key: data for key, data in updates.items() if data != streams[key]}
    if not changed:
        return part
    rewritten = codec["rewrite_archive"](archive, changed, relocate=True)
    return omit_display(codec, codec["parse_archive"](rewritten))

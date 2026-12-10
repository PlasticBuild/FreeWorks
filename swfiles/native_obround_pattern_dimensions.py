# SPDX-License-Identifier: LGPL-2.1-or-later
"""Apply dependent dimensions to the same source-owned Pad, Pocket and pattern."""
from .native_body_position import CONFIG, HISTORY, PARTITION
from .native_obround_pattern_bore import rewrite_bore
from .native_obround_pattern_bore_records import rewrite_bore_records, stock_bore
from .native_obround_pattern_diameter_records import rewrite_diameter_records, sketch_radius_m
from .native_obround_pattern_height import rewrite_stock
from .native_obround_pattern_height_records import rewrite_height_records
from .native_obround_pattern_pocket_depth import rewrite_depth_records
from .native_obround_pattern_records import rewrite_records


def resize(streams, *, before_height_mm, after_height_mm, before_depth_mm, after_depth_mm,
           before_diameter_mm, after_diameter_mm, before_pitch_mm, after_pitch_mm, stock_hole=None):
    updated = {**streams, **rewrite_records(streams, before_mm=before_pitch_mm, after_mm=after_pitch_mm)}
    # Growing stock moves its support face first. When shrinking, shorten the
    # existing Pocket first so both intermediate states remain blind.
    if after_height_mm > before_height_mm:
        updated.update(rewrite_height_records(updated, before_mm=before_height_mm, after_mm=after_height_mm))
    if before_depth_mm != after_depth_mm:
        updated.update(rewrite_depth_records(updated, before_mm=before_depth_mm, after_mm=after_depth_mm))
    if after_height_mm < before_height_mm:
        updated.update(rewrite_height_records(updated, before_mm=before_height_mm, after_mm=after_height_mm))
    if before_diameter_mm != after_diameter_mm:
        updated.update(rewrite_diameter_records(updated, before_mm=before_diameter_mm, after_mm=after_diameter_mm))
    dimensions = dict(before_height_mm=before_height_mm, after_height_mm=after_height_mm,
        before_depth_mm=before_depth_mm, after_depth_mm=after_depth_mm,
        before_diameter_mm=before_diameter_mm, after_diameter_mm=after_diameter_mm,
        before_pitch_mm=before_pitch_mm, after_pitch_mm=after_pitch_mm,
        before_radius_m=sketch_radius_m(streams[HISTORY]), after_radius_m=sketch_radius_m(updated[HISTORY]),
        config=streams[CONFIG])
    if stock_hole is None:
        updated[PARTITION] = rewrite_stock(streams[PARTITION], **dimensions)
    else:
        source_center, source_diameter, source_radius = stock_bore(streams[HISTORY])
        center, diameter = stock_hole
        updated.update(rewrite_bore_records(updated, old_center_m=source_center, old_diameter_m=source_diameter,
                       new_center_m=tuple(v/1000 for v in center), new_diameter_m=diameter/1000))
        target_center, _, target_radius = stock_bore(updated[HISTORY])
        updated[PARTITION] = rewrite_bore(streams[PARTITION], before_center_m=source_center,
            after_center_m=target_center, before_bore_radius_m=source_radius, after_bore_radius_m=target_radius,
            **dimensions)
    return updated

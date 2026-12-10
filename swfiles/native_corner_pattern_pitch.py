# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep driving pitch, trimmed geometry and the editable native pattern in agreement."""
from .native_body_position import PARTITION
from .native_corner_pattern_pitch_geometry import rewrite_partition


def changes(streams, label, count, before_mm, after_mm):
    geometry = rewrite_partition(streams[PARTITION], count, before_mm, after_mm, label=label)
    from .native_corner_pattern_pitch_records import rewrite_records
    metadata = rewrite_records(streams, label=label, count=count, before_mm=before_mm, after_mm=after_mm)
    return {**metadata, PARTITION: geometry, "ModelStamps": streams["ModelStamps"]}

from __future__ import annotations

import math
from typing import Any

from .blind_cut_configuration_atoms import change_cut_configuration
from .blind_cut_packaged_stock import read_default_stock_layout
from .blind_cut_source_history import rewrite_active_history_for_suppression
from .blind_cut_stock_partition import stock_partition_from_frames
from .blind_cut_suppression_toggle import (
    PocketSuppressionState,
    toggle_blind_pocket_metadata,
)
from .native_body_position import CONFIG, HISTORY, KEYWORDS, PARTITION, codecs
from .native_double_bore_records import Model
from .native_patterned_cut_radius_rollback import HEADER, frames

CNFG_OBJS = "Contents/CnfgObjs"


def _read_stream_bytes(archive: Any, key: str) -> bytes:
    streams = getattr(archive, "streams", None)
    if streams is None or key not in streams:
        raise ValueError(f"Missing required archive stream {key!r}")
    entry = streams[key]
    data = getattr(entry, "expanded", None)
    if not isinstance(data, bytes):
        raise ValueError(
            f"Archive stream {key!r} expanded payload must be bytes, got {type(data).__name__}"
        )
    return data


def _validate_stock_size(stock_size: tuple[float, float]) -> None:
    if not isinstance(stock_size, tuple) or len(stock_size) != 2:
        raise ValueError("stock_size must be a (outer_radius, pad_depth) 2-tuple in meters")
    for label, value in zip(("outer_radius", "pad_depth"), stock_size, strict=True):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"stock_size {label} must be a real number, got {value!r}")
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"stock_size {label} must be finite and positive, got {value!r}")


def _extract_active_rollback(partition_bytes: bytes) -> bytes:
    parsed_frames = frames(partition_bytes, variable=True)
    if len(parsed_frames) < 2 or len(parsed_frames[1]) < 3:
        raise ValueError("Partition stream is missing the active rollback frame at index 1")
    active_rollback = parsed_frames[1][2]
    if not isinstance(active_rollback, bytes):
        raise ValueError(
            f"Active rollback frame must be bytes, got {type(active_rollback).__name__}"
        )
    if not active_rollback.startswith(HEADER):
        raise ValueError("Active rollback frame does not start with expected Parasolid HEADER")
    return active_rollback


def rewrite_edited_active_part(
    archive: Any,
    source: Model,
    stock_size: tuple[float, float],
) -> bytes:
    """Assemble and repack the five stream replacements for active-to-suppressed blind cut."""
    if archive is None:
        raise ValueError("archive must not be None")
    if source is None:
        raise ValueError("source model must not be None")
    if source.suppressed is not False:
        raise ValueError(
            f"source must be active (suppressed=False), got {source.suppressed!r}"
        )
    if source.blind_depth is None:
        raise ValueError("source.blind_depth must be present for blind-cut suppression")
    if len(source.bores) not in (1, 2):
        raise ValueError(f"Expected 1 or 2 bores, got {len(source.bores)}")
    if len(source.stock_owners) < 2:
        raise ValueError(
            f"Expected at least 2 stock_owners, got {len(source.stock_owners)}"
        )
    _validate_stock_size(stock_size)

    history_bytes = _read_stream_bytes(archive, HISTORY)
    partition_bytes = _read_stream_bytes(archive, PARTITION)
    config_bytes = _read_stream_bytes(archive, CONFIG)
    cnfg_bytes = _read_stream_bytes(archive, CNFG_OBJS)
    keywords_bytes = _read_stream_bytes(archive, KEYWORDS)

    active_rollback = _extract_active_rollback(partition_bytes)

    new_history = rewrite_active_history_for_suppression(
        history_bytes, active_rollback, source
    )
    new_config = change_cut_configuration(
        config_bytes,
        source.stock_owners[1].object_id,
        source.cut_id,
        False,
        True,
    )
    layout = read_default_stock_layout()
    new_partition = stock_partition_from_frames(
        archive,
        source,
        stock_size,
        layout.pad_id,
        layout.main_frame,
        layout.rollback_frame,
    )
    new_cnfg, new_keywords = toggle_blind_pocket_metadata(
        cnfg_bytes,
        keywords_bytes,
        source.cut_id,
        source.sketch_id,
        PocketSuppressionState.SUPPRESSED,
        expected_current_state=PocketSuppressionState.ACTIVE,
    )

    replacements = {
        HISTORY: new_history,
        CONFIG: new_config,
        PARTITION: new_partition,
        CNFG_OBJS: new_cnfg,
        KEYWORDS: new_keywords,
    }
    return codecs()[0]["rewrite_archive"](archive, replacements, relocate=True)



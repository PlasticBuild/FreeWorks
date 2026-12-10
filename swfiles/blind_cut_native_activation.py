from __future__ import annotations

from typing import Any

from .blind_cut_configuration_atoms import change_cut_configuration
from .blind_cut_source_history import rewrite_suppressed_history_for_activation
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


def _extract_candidate_active_rollback(candidate_active_partition: bytes) -> bytes:
    if not isinstance(candidate_active_partition, bytes) or not candidate_active_partition:
        raise ValueError("candidate_active_partition must be non-empty bytes")

    parsed_frames = frames(candidate_active_partition, variable=True)
    if len(parsed_frames) < 2 or len(parsed_frames[0]) < 3 or len(parsed_frames[1]) < 3:
        raise ValueError(
            "candidate_active_partition must contain at least a main frame (0) "
            "and an active rollback frame (1)"
        )

    main_frame = parsed_frames[0][2]
    if not isinstance(main_frame, bytes) or not main_frame:
        raise ValueError("Candidate active main frame at index 0 must be non-empty bytes")

    active_rollback = parsed_frames[1][2]
    if not isinstance(active_rollback, bytes):
        raise ValueError(
            f"Candidate active rollback frame must be bytes, got {type(active_rollback).__name__}"
        )
    if not active_rollback.startswith(HEADER):
        raise ValueError(
            "Candidate active rollback frame does not start with expected Parasolid HEADER"
        )
    return active_rollback


def rewrite_edited_suppressed_part(
    archive: Any,
    source: Model,
    *,
    candidate_active_partition: bytes,
) -> bytes:
    """Assemble and repack the five stream replacements for suppressed-to-active blind cut."""
    if archive is None:
        raise ValueError("archive must not be None")
    if source is None:
        raise ValueError("source model must not be None")
    if source.suppressed is not True:
        raise ValueError(
            f"source must be suppressed (suppressed=True), got {source.suppressed!r}"
        )
    if source.blind_depth is None:
        raise ValueError("source.blind_depth must be present for blind-cut activation")
    if len(source.bores) not in (1, 2):
        raise ValueError(f"Expected 1 or 2 bores, got {len(source.bores)}")
    if len(source.stock_owners) != 2:
        raise ValueError(
            f"Expected exactly 2 stock_owners, got {len(source.stock_owners)}"
        )

    history_bytes = _read_stream_bytes(archive, HISTORY)
    _read_stream_bytes(archive, PARTITION)
    config_bytes = _read_stream_bytes(archive, CONFIG)
    cnfg_bytes = _read_stream_bytes(archive, CNFG_OBJS)
    keywords_bytes = _read_stream_bytes(archive, KEYWORDS)

    candidate_active_rollback = _extract_candidate_active_rollback(
        candidate_active_partition
    )

    new_history = rewrite_suppressed_history_for_activation(
        history_bytes, candidate_active_rollback, source
    )
    new_config = change_cut_configuration(
        config_bytes,
        source.stock_owners[1].object_id,
        source.cut_id,
        True,
        False,
    )
    new_cnfg, new_keywords = toggle_blind_pocket_metadata(
        cnfg_bytes,
        keywords_bytes,
        source.cut_id,
        source.sketch_id,
        PocketSuppressionState.ACTIVE,
        expected_current_state=PocketSuppressionState.SUPPRESSED,
    )

    replacements = {
        HISTORY: new_history,
        CONFIG: new_config,
        PARTITION: candidate_active_partition,
        CNFG_OBJS: new_cnfg,
        KEYWORDS: new_keywords,
    }
    return codecs()[0]["rewrite_archive"](archive, replacements, relocate=True)



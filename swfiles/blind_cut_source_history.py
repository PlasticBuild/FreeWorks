from __future__ import annotations

from struct import unpack_from

from .blind_cut_early_history_refs import (
    BoreFamily,
    CutState as EarlyState,
    EarlyHistoryLaneBounds,
    rewrite_early_history_refs,
)
from .blind_cut_history_suffix import change_rollback_link as terminal_writer
from .blind_cut_pad_history_refs import (
    CutState as PadState,
    rewrite_pad_history_refs,
)
from .blind_cut_reference_prefix import patch_cut_reference_prefix
from .blind_cut_state_header import CutState, transform_terminal_trailer
from .native_double_bore_records import Model
from .native_patterned_cut_radius_rollback import HEADER
from .sldtree.archive import read_names
from .sldtree.operations import _name_trailer

ROLLBACK_SEQUENCE_OFFSET = 13
ROLLBACK_DUPLICATE_SEQUENCE_OFFSET = 140
_U32_SIZE = 4


def _require_nonzero_id(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive int, got {value!r}")
    return value


def _extract_active_rollback_sequence(active_rollback: bytes) -> int:
    if not isinstance(active_rollback, bytes):
        raise ValueError(
            f"active_rollback must be bytes, got {type(active_rollback).__name__}"
        )
    if not active_rollback.startswith(HEADER):
        raise ValueError("active_rollback does not start with expected Parasolid HEADER")

    seq_off = len(HEADER) + ROLLBACK_SEQUENCE_OFFSET
    dup_off = ROLLBACK_DUPLICATE_SEQUENCE_OFFSET
    min_len = max(seq_off, dup_off) + _U32_SIZE
    if len(active_rollback) < min_len:
        raise ValueError(
            f"active_rollback too short: {len(active_rollback)} < {min_len}"
        )

    (sequence,) = unpack_from(">I", active_rollback, seq_off)
    (duplicate_sequence,) = unpack_from(">I", active_rollback, dup_off)
    if sequence == 0:
        raise ValueError("active_rollback journal sequence must be nonzero")
    if sequence != duplicate_sequence:
        raise ValueError(
            f"active_rollback sequence mismatch: {sequence} != {duplicate_sequence}"
        )
    return sequence


def _rewrite_history_transition(
    history: bytes,
    active_rollback: bytes,
    source: Model,
    *,
    activate: bool,
) -> bytes:
    if not isinstance(history, bytes):
        raise ValueError(f"history must be bytes, got {type(history).__name__}")
    if source is None:
        raise ValueError("source model must not be None")

    if activate:
        if source.suppressed is not True:
            raise ValueError(
                f"source must be suppressed (suppressed=True), got {source.suppressed!r}"
            )
        action = "activation"
        early_current, early_target = EarlyState.SUPPRESSED, EarlyState.ACTIVE
        pad_current, pad_target = PadState.SUPPRESSED, PadState.ACTIVE
        target_cut_state = CutState.ACTIVE
    else:
        if source.suppressed is not False:
            raise ValueError(
                f"source must be active (suppressed=False), got {source.suppressed!r}"
            )
        action = "suppression"
        early_current, early_target = EarlyState.ACTIVE, EarlyState.SUPPRESSED
        pad_current, pad_target = PadState.ACTIVE, PadState.SUPPRESSED
        target_cut_state = CutState.SUPPRESSED

    if source.blind_depth is None:
        raise ValueError(f"source.blind_depth must be present for blind-cut {action}")

    bore_count = len(source.bores)
    if bore_count == 1:
        family = BoreFamily.ONE_BORE
    elif bore_count == 2:
        family = BoreFamily.TWO_BORE
    else:
        raise ValueError(f"Expected 1 or 2 bores, got {bore_count}")

    if len(source.stock_owners) != 2:
        raise ValueError(f"Expected 2 stock_owners, got {len(source.stock_owners)}")
    if len(source.labels) != 4:
        raise ValueError(f"Expected 4 labels, got {len(source.labels)}")

    ids = (
        _require_nonzero_id(source.stock_owners[0].object_id, "stock_owners[0].object_id"),
        _require_nonzero_id(source.stock_owners[1].object_id, "stock_owners[1].object_id"),
        _require_nonzero_id(source.sketch_id, "sketch_id"),
        _require_nonzero_id(source.cut_id, "cut_id"),
    )
    if len(set(ids)) != 4:
        raise ValueError(f"Expected 4 distinct object IDs, got {ids!r}")

    sequence = _extract_active_rollback_sequence(active_rollback)

    rows = read_names(history)
    matched = []
    for object_id, label in zip(ids, source.labels, strict=True):
        hits = [
            item for item in rows if item.object_id == object_id and item.value == label
        ]
        if len(hits) != 1:
            raise ValueError(
                f"Expected exactly 1 name row for id={object_id} label={label!r}, "
                f"found {len(hits)}"
            )
        matched.append(hits[0])

    stock_sketch, pad, sketch, owner = matched
    offsets = (stock_sketch.offset, pad.offset, sketch.offset, owner.offset)
    if any(isinstance(o, bool) or not isinstance(o, int) for o in offsets):
        raise ValueError(f"Name row offsets must be ints, got {offsets!r}")
    if not (0 < stock_sketch.offset < pad.offset < sketch.offset < owner.offset < len(history)):
        raise ValueError(
            f"Invalid increasing in-range name offsets {offsets!r} for history len {len(history)}"
        )

    rewritten_history, _ = rewrite_early_history_refs(
        history,
        bounds=EarlyHistoryLaneBounds(
            sketch.offset,
            owner.offset,
            0,
            stock_sketch.offset,
            stock_sketch.offset,
            pad.offset,
        ),
        family=family,
        current_state=early_current,
        target_state=early_target,
    )
    if len(rewritten_history) != len(history):
        raise ValueError(
            f"Early history rewrite changed length: {len(rewritten_history)} != {len(history)}"
        )

    pad_slice = rewritten_history[pad.offset : sketch.offset]
    pad_bytes, _ = rewrite_pad_history_refs(
        pad_slice,
        current_state=pad_current,
        target_state=pad_target,
    )
    if len(pad_bytes) != len(pad_slice):
        raise ValueError(
            f"Pad lane length changed: {len(pad_bytes)} != {len(pad_slice)}"
        )

    section = _name_trailer(rewritten_history, owner)
    if (
        section is None
        or isinstance(section, bool)
        or not isinstance(section, int)
        or not (owner.offset < section < len(rewritten_history))
    ):
        raise ValueError(
            f"Invalid Cut trailer section {section!r} for owner offset {owner.offset}"
        )

    local = transform_terminal_trailer(
        rewritten_history[section:], target_cut_state
    ).transformed_trailer
    referenced, _ = patch_cut_reference_prefix(
        local, expected_target_state=target_cut_state
    )
    terminal = terminal_writer(
        referenced, activate=activate, rollback_sequence=sequence
    )

    return (
        rewritten_history[: pad.offset]
        + pad_bytes
        + rewritten_history[sketch.offset : section]
        + terminal
    )


def rewrite_active_history_for_suppression(
    history: bytes,
    active_rollback: bytes,
    source: Model,
) -> bytes:
    """Splice an active one- or two-bore blind-cut history stream into suppressed state."""
    return _rewrite_history_transition(
        history, active_rollback, source, activate=False
    )


def rewrite_suppressed_history_for_activation(
    history: bytes,
    active_rollback: bytes,
    source: Model,
) -> bytes:
    """Splice a suppressed one- or two-bore blind-cut history stream into active state."""
    return _rewrite_history_transition(
        history, active_rollback, source, activate=True
    )



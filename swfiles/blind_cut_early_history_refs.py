"""
FreeWorks 0.5.0 — Early Expanded History Reversible Reference Rewriter (Repeat-Save R1).

Pure-stdlib reversible little-endian uint16 reference rewriter scoped strictly to
three non-overlapping pre-cut lanes in the expanded ResolvedFeatures CArchive:
  1. Root lane:        [0:6097]    (6097 bytes, full declaration anchor at +6)
  2. Stock sketch:     [6097:9119] (3022 bytes)
  3. Circular profile: length 2866 (one-bore) or 5020 (two-bore), caller-bounded

Supports the witnessed coherent active variant triplets:
  - V69: (0x0069, 0x0069, 0x0068)
  - V6A: (0x006a, 0x006a, 0x0069)
  - V6B: (0x006b, 0x006b, 0x006a)
  - V6C: (0x006c, 0x006c, 0x006b)
  - V6E: (0x006e, 0x006e, 0x006d)

Leaves the intervening Pad, timestamps, labels, and complete Cut trailer untouched.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import struct


class CutState(str, Enum):
    ACTIVE = "active"
    SUPPRESSED = "suppressed"


class BoreFamily(str, Enum):
    ONE_BORE = "one_bore"
    TWO_BORE = "two_bore"


class VariantTriplet(str, Enum):
    V69 = "0069_0069_0068"
    V6A = "006a_006a_0069"
    V6B = "006b_006b_006a"
    V6C = "006c_006c_006b"
    V6E = "006e_006e_006d"


class EarlyHistoryRefError(ValueError):
    """Raised when lane bounds, anchor text, source words, or variant coherence fail."""


ROOT_EXPECTED_START = 0
ROOT_EXPECTED_END = 6097
ROOT_EXPECTED_LEN = ROOT_EXPECTED_END - ROOT_EXPECTED_START  # 6097

STOCK_EXPECTED_START = 6097
STOCK_EXPECTED_END = 9119
STOCK_EXPECTED_LEN = STOCK_EXPECTED_END - STOCK_EXPECTED_START  # 3022

CUT_SKETCH_EXPECTED_LEN: dict[BoreFamily, int] = {
    BoreFamily.ONE_BORE: 2866,
    BoreFamily.TWO_BORE: 5020,
}

# Full class-declaration header at +6 (6-byte header + 18-byte ASCII name starting at +12)
ROOT_COMMENTS_ANCHOR_OFFSET = 6
ROOT_COMMENTS_ANCHOR_BYTES = b"\xff\xff\x01\x00\x12\x00moCommentsFolder_c"

# Explicit witnessed coherent ACTIVE variant triplets: (root+6057, stock+2987, cut+2837|4991)
VARIANT_ACTIVE_TRIPLETS: dict[VariantTriplet, tuple[int, int, int]] = {
    VariantTriplet.V69: (0x0069, 0x0069, 0x0068),
    VariantTriplet.V6A: (0x006A, 0x006A, 0x0069),
    VariantTriplet.V6B: (0x006B, 0x006B, 0x006A),
    VariantTriplet.V6C: (0x006C, 0x006C, 0x006B),
    VariantTriplet.V6E: (0x006E, 0x006E, 0x006D),
}

ROOT_VARIANT_OFFSET = 6057
STOCK_VARIANT_OFFSET = 2987
ONE_BORE_VARIANT_OFFSET = 2837
TWO_BORE_VARIANT_OFFSET = 4991

# Section-local offsets -> ACTIVE little-endian uint16 values (SUPPRESSED = ACTIVE - 1)
ROOT_FIXED_ACTIVE: tuple[tuple[int, int], ...] = (
    (0, 0x006F),
    (771, 0x8078),
    (795, 0x807A),
    (890, 0x8078),
    (914, 0x807A),
    (1009, 0x8078),
    (1033, 0x807A),
    (2017, 0x8092),
    (2212, 0x0093),
    (2246, 0x0095),
    (2837, 0x0047),
    (4005, 0x80A6),
    (4328, 0x80A9),
    (4571, 0x80A6),
    (4898, 0x80A9),
    (5649, 0x8053),
    (5823, 0x8053),
)

STOCK_FIXED_ACTIVE: tuple[tuple[int, int], ...] = (
    (209, 0x80B4),
    (807, 0x80C1),
    (904, 0x8053),
    (1624, 0x00C0),
    (2686, 0x8053),
    (2838, 0x80BA),
)

ONE_BORE_FIXED_ACTIVE: tuple[tuple[int, int], ...] = (
    (217, 0x80B4),
    (461, 0x80C1),
    (679, 0x80C3),
    (685, 0x80C5),
    (762, 0x80C1),
    (774, 0x80C9),
    (844, 0x8053),
    (848, 0x80CC),
    (1406, 0x80CE),
    (1515, 0x0105),
    (1873, 0x80D0),
    (2555, 0x8053),
    (2597, 0x80D3),
    (2688, 0x80BA),
)

TWO_BORE_FIXED_ACTIVE: tuple[tuple[int, int], ...] = (
    (217, 0x80B4),
    (461, 0x80C1),
    (755, 0x80C1),
    (1085, 0x80C3),
    (1091, 0x80C5),
    (1168, 0x80C1),
    (1180, 0x80C9),
    (1228, 0x80C3),
    (1234, 0x80C5),
    (1311, 0x80C1),
    (1323, 0x80C9),
    (1393, 0x8053),
    (1397, 0x80CC),
    (1955, 0x80CE),
    (2064, 0x0105),
    (2422, 0x80D0),
    (2934, 0x80CC),
    (3492, 0x80CE),
    (3601, 0x0105),
    (3959, 0x80D0),
    (4641, 0x8053),
    (4683, 0x80D3),
    (4751, 0x80D3),
    (4842, 0x80BA),
)


@dataclass(frozen=True)
class EarlyHistoryLaneBounds:
    """Caller-supplied half-open byte boundaries for the three pre-cut lanes."""

    cut_sketch_start: int
    cut_sketch_end: int
    root_start: int = ROOT_EXPECTED_START
    root_end: int = ROOT_EXPECTED_END
    stock_sketch_start: int = STOCK_EXPECTED_START
    stock_sketch_end: int = STOCK_EXPECTED_END


@dataclass(frozen=True)
class EarlyRefWordPatch:
    """Single validated little-endian uint16 reference word patch."""

    lane: str
    local_offset: int
    absolute_offset: int
    is_variant: bool
    before_value: int
    after_value: int


@dataclass(frozen=True)
class EarlyHistoryRewriteReport:
    """Audit report for a verified early-history reference rewrite."""

    family: BoreFamily
    source_state: CutState
    target_state: CutState
    variant_triplet: VariantTriplet
    validated_word_count: int
    changed_absolute_offsets: tuple[int, ...]
    patches: tuple[EarlyRefWordPatch, ...]
    scope_note: str = (
        "EARLY_THREE_LANES_REPEAT_SAVE_R1: Intervening Pad, timestamps, labels, and Cut trailer untouched."
    )


def _check_int(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise EarlyHistoryRefError(f"{name} must be an int, got {type(value).__name__}")
    return value


def _state_value(active_val: int, state: CutState) -> int:
    return active_val if state == CutState.ACTIVE else active_val - 1


def _validate_bounds(
    buf_len: int, bounds: EarlyHistoryLaneBounds, family: BoreFamily
) -> None:
    if not isinstance(bounds, EarlyHistoryLaneBounds):
        raise EarlyHistoryRefError("bounds must be an EarlyHistoryLaneBounds instance")
    if not isinstance(family, BoreFamily):
        raise EarlyHistoryRefError(f"Unsupported bore family: {family!r}")

    r0 = _check_int(bounds.root_start, "root_start")
    r1 = _check_int(bounds.root_end, "root_end")
    s0 = _check_int(bounds.stock_sketch_start, "stock_sketch_start")
    s1 = _check_int(bounds.stock_sketch_end, "stock_sketch_end")
    c0 = _check_int(bounds.cut_sketch_start, "cut_sketch_start")
    c1 = _check_int(bounds.cut_sketch_end, "cut_sketch_end")

    if r0 != ROOT_EXPECTED_START or r1 != ROOT_EXPECTED_END:
        raise EarlyHistoryRefError(
            f"Root lane must be [{ROOT_EXPECTED_START}:{ROOT_EXPECTED_END}], got [{r0}:{r1}]"
        )
    if s0 != STOCK_EXPECTED_START or s1 != STOCK_EXPECTED_END:
        raise EarlyHistoryRefError(
            f"Stock sketch lane must be [{STOCK_EXPECTED_START}:{STOCK_EXPECTED_END}], got [{s0}:{s1}]"
        )
    if c0 < s1:
        raise EarlyHistoryRefError(
            f"Overlapping or out-of-order cut sketch lane: cut_sketch_start={c0} < stock_sketch_end={s1}"
        )
    expected_cut_len = CUT_SKETCH_EXPECTED_LEN[family]
    if c1 - c0 != expected_cut_len:
        raise EarlyHistoryRefError(
            f"Cut sketch length mismatch for {family.value}: "
            f"expected {expected_cut_len} bytes, got {c1 - c0}"
        )
    if c1 > buf_len:
        raise EarlyHistoryRefError(
            f"Cut sketch end {c1} exceeds buffer length {buf_len}"
        )


def rewrite_early_history_refs(
    history: bytes | bytearray | memoryview,
    *,
    bounds: EarlyHistoryLaneBounds,
    family: BoreFamily,
    current_state: CutState,
    target_state: CutState,
) -> tuple[bytes, EarlyHistoryRewriteReport]:
    """
    Validate all reference words across root, stock sketch, and circular cut sketch
    lanes, enforce one of the measured coherent variant triplets, and rewrite to
    `target_state` (including validated same-state no-op).
    """
    if not isinstance(current_state, CutState):
        raise EarlyHistoryRefError(f"Unsupported current_state: {current_state!r}")
    if not isinstance(target_state, CutState):
        raise EarlyHistoryRefError(f"Unsupported target_state: {target_state!r}")

    raw = bytes(history)
    _validate_bounds(len(raw), bounds, family)

    # Verify full class-declaration anchor at root +6
    anchor_end = ROOT_COMMENTS_ANCHOR_OFFSET + len(ROOT_COMMENTS_ANCHOR_BYTES)
    if raw[ROOT_COMMENTS_ANCHOR_OFFSET:anchor_end] != ROOT_COMMENTS_ANCHOR_BYTES:
        raise EarlyHistoryRefError(
            f"Missing moCommentsFolder_c declaration anchor at root+{ROOT_COMMENTS_ANCHOR_OFFSET}: "
            f"got {raw[ROOT_COMMENTS_ANCHOR_OFFSET:anchor_end]!r}"
        )

    cut_fixed = (
        ONE_BORE_FIXED_ACTIVE if family == BoreFamily.ONE_BORE else TWO_BORE_FIXED_ACTIVE
    )
    cut_var_off = (
        ONE_BORE_VARIANT_OFFSET if family == BoreFamily.ONE_BORE else TWO_BORE_VARIANT_OFFSET
    )

    fixed_lanes = (
        ("root", bounds.root_start, ROOT_FIXED_ACTIVE),
        ("stock_sketch", bounds.stock_sketch_start, STOCK_FIXED_ACTIVE),
        ("cut_sketch", bounds.cut_sketch_start, cut_fixed),
    )

    # 1. Validate all fixed u16 words before any write
    planned_patches: list[EarlyRefWordPatch] = []
    for lane_name, base_off, fixed_table in fixed_lanes:
        for local_off, active_val in fixed_table:
            abs_off = base_off + local_off
            expected_src = _state_value(active_val, current_state)
            target_val = _state_value(active_val, target_state)
            observed = struct.unpack_from("<H", raw, abs_off)[0]
            if observed != expected_src:
                raise EarlyHistoryRefError(
                    f"Invalid fixed u16 in {lane_name}+{local_off} (abs+{abs_off}): "
                    f"got 0x{observed:04x}, expected 0x{expected_src:04x} for {current_state.value}"
                )
            planned_patches.append(
                EarlyRefWordPatch(
                    lane=lane_name,
                    local_offset=local_off,
                    absolute_offset=abs_off,
                    is_variant=False,
                    before_value=observed,
                    after_value=target_val,
                )
            )

    # 2. Read and validate coherent variant triplet across all three lanes
    var_positions = (
        ("root", ROOT_VARIANT_OFFSET, bounds.root_start + ROOT_VARIANT_OFFSET),
        ("stock_sketch", STOCK_VARIANT_OFFSET, bounds.stock_sketch_start + STOCK_VARIANT_OFFSET),
        ("cut_sketch", cut_var_off, bounds.cut_sketch_start + cut_var_off),
    )
    observed_triplet = tuple(
        struct.unpack_from("<H", raw, abs_off)[0] for _, _, abs_off in var_positions
    )

    matched_variant: VariantTriplet | None = None
    for variant_key, active_triplet in VARIANT_ACTIVE_TRIPLETS.items():
        expected_src_triplet = tuple(_state_value(v, current_state) for v in active_triplet)
        if observed_triplet == expected_src_triplet:
            matched_variant = variant_key
            break

    if matched_variant is None:
        obs_hex = ", ".join(f"0x{v:04x}" for v in observed_triplet)
        raise EarlyHistoryRefError(
            f"Mixed or unknown variant triplet ({obs_hex}) for {current_state.value} state"
        )

    active_triplet = VARIANT_ACTIVE_TRIPLETS[matched_variant]
    for (lane_name, local_off, abs_off), obs_val, act_val in zip(
        var_positions, observed_triplet, active_triplet
    ):
        planned_patches.append(
            EarlyRefWordPatch(
                lane=lane_name,
                local_offset=local_off,
                absolute_offset=abs_off,
                is_variant=True,
                before_value=obs_val,
                after_value=_state_value(act_val, target_state),
            )
        )

    # Sort patches deterministically by absolute offset for clean audit reporting
    planned_patches.sort(key=lambda p: p.absolute_offset)

    # 3. Apply writes (no-op if current_state == target_state)
    out = bytearray(raw)
    changed_offsets: list[int] = []
    for p in planned_patches:
        if p.before_value != p.after_value:
            struct.pack_into("<H", out, p.absolute_offset, p.after_value)
            changed_offsets.append(p.absolute_offset)

    result_bytes = bytes(out)
    report = EarlyHistoryRewriteReport(
        family=family,
        source_state=current_state,
        target_state=target_state,
        variant_triplet=matched_variant,
        validated_word_count=len(planned_patches),
        changed_absolute_offsets=tuple(changed_offsets),
        patches=tuple(planned_patches),
    )
    return result_bytes, report



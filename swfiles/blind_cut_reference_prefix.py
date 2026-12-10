"""
FreeWorks 0.5.0 — Terminal Cut-Section CArchive Prefix Reference Patcher (R6).

SCOPE:
  Operates strictly on a decoded terminal trailer segment whose [24:42] header and
  [154:173|165] cut list ALREADY reflect the desired target state (validated via R5
  `validate_terminal_trailer`), while downstream CArchive prefix references still
  reflect the opposite source state.

  Patches ONLY:
    - 29 fixed little-endian uint16 fields (normalized suppressed offsets 291..994)
    - 10 variable little-endian uint16 fields derived from base at normalized 832
      (copies at 840, 1046; derived fields at 672, 700, 894, 896, 960, 962, 966)

  For an active-length list, +8 is added to every normalized offset.
  Leaves all other bytes unchanged, including arbitrary f64s, feature IDs, the later
  cache at normalized +1059, and separate aliases after +1100. Refuses full archives.
"""

from __future__ import annotations

from dataclasses import dataclass
import struct

from .blind_cut_state_header import (
    CutState,
    TrailerTransformError,
    validate_terminal_trailer,
)


class PrefixReferenceError(TrailerTransformError):
    """Raised when prefix reference validation, base matching, or post-checks fail."""


# Normalized suppressed-layout coordinates -> ACTIVE uint16 values (Suppressed = Active - 1)
FIXED_ACTIVE_UINT16: tuple[tuple[int, int], ...] = (
    (291, 0x80DC),
    (331, 0x80E7),
    (335, 0x80E0),
    (337, 0x00E3),
    (351, 0x80DE),
    (355, 0x80E0),
    (357, 0x00E3),
    (377, 0x80DE),
    (381, 0x80E0),
    (383, 0x00E3),
    (451, 0x80DA),
    (455, 0x80DC),
    (527, 0x80E0),
    (529, 0x00E3),
    (586, 0x80E0),
    (588, 0x00E3),
    (632, 0x80DC),
    (676, 0x80E0),
    (678, 0x00E3),
    (704, 0x80E0),
    (706, 0x00E3),
    (730, 0x80DE),
    (734, 0x80E0),
    (736, 0x00E3),
    (780, 0x80EF),
    (850, 0x80DA),
    (854, 0x80DC),
    (920, 0x80DC),
    (994, 0x80EF),
)

# Variable base offsets (normalized suppressed layout)
BASE_PRIMARY_OFFSET = 832
BASE_COPY_OFFSETS: tuple[int, ...] = (840, 1046)

# Known native base families: Active -> Suppressed
ACTIVE_TO_SUPPRESSED_BASE: dict[int, int] = {
    0x0115: 0x0114,
    0x011F: 0x011E,
}
SUPPRESSED_TO_ACTIVE_BASE: dict[int, int] = {
    v: k for k, v in ACTIVE_TO_SUPPRESSED_BASE.items()
}

# Protected downstream boundaries (normalized suppressed layout; never patched here)
LATER_CACHE_NORM_OFFSET = 1059
SEPARATE_ALIASES_NORM_START = 1100
MAX_PREFIX_NORM_END = 1046 + 2  # 1048 exclusive


@dataclass(frozen=True)
class Uint16FieldPatch:
    """Single validated little-endian uint16 field replacement."""

    normalized_offset: int
    actual_offset: int
    kind: str  # "fixed" or "variable"
    before_value: int
    after_value: int


@dataclass(frozen=True)
class PrefixReferencePatchReport:
    """Structured report for a verified prefix-reference patch operation."""

    source_state: CutState
    target_state: CutState
    layout_shift: int
    source_base: int
    target_base: int
    fixed_patches: tuple[Uint16FieldPatch, ...]
    variable_patches: tuple[Uint16FieldPatch, ...]
    max_touched_offset_exclusive: int

    @property
    def total_words_patched(self) -> int:
        return len(self.fixed_patches) + len(self.variable_patches)


def _read_u16_le(buf: bytes, offset: int) -> int:
    return struct.unpack_from("<H", buf, offset)[0]


def _write_u16_le(buf: bytearray, offset: int, value: int) -> None:
    struct.pack_into("<H", buf, offset, value)


def _variable_field_specs(base: int) -> tuple[tuple[int, int], ...]:
    """Return (normalized_offset, expected_uint16) for all 10 variable reference fields."""
    return (
        (672, (base + 17) | 0x8000),
        (700, (base + 14) | 0x8000),
        (BASE_PRIMARY_OFFSET, base),
        (840, base),
        (894, base + 15),
        (896, base + 18),
        (960, base + 21),
        (962, base + 23),
        (966, base + 25),
        (1046, base),
    )


def _expected_fixed_value(active_val: int, state: CutState) -> int:
    return active_val if state == CutState.ACTIVE else active_val - 1


def patch_cut_reference_prefix(
    trailer: bytes | bytearray | memoryview,
    *,
    expected_target_state: CutState | None = None,
    scan_window_end: int | None = None,
) -> tuple[bytes, PrefixReferencePatchReport]:
    """
    Validate the target header/list via R5 logic and validate all 39 prefix reference
    uint16 words against the opposite source state before applying any write.

    Returns:
        (patched_trailer_bytes, PrefixReferencePatchReport)
    """
    raw = bytes(trailer)

    # 1. Validate target header [24:42] and target list/anchors via R5
    validated = validate_terminal_trailer(raw, scan_window_end=scan_window_end)
    target_state = validated.state
    if expected_target_state is not None and target_state != expected_target_state:
        raise PrefixReferenceError(
            f"Target state mismatch: trailer header/list is {target_state.value}, "
            f"expected {expected_target_state.value}"
        )

    source_state = (
        CutState.SUPPRESSED if target_state == CutState.ACTIVE else CutState.ACTIVE
    )
    shift = 8 if target_state == CutState.ACTIVE else 0

    min_required_len = MAX_PREFIX_NORM_END + shift
    if len(raw) < min_required_len:
        raise PrefixReferenceError(
            f"Truncated trailer for prefix references: need >= {min_required_len} bytes, "
            f"got {len(raw)}"
        )

    # 2. Validate all 29 fixed uint16 fields before any write
    fixed_patches: list[Uint16FieldPatch] = []
    for norm_off, active_val in FIXED_ACTIVE_UINT16:
        actual_off = norm_off + shift
        expected_src = _expected_fixed_value(active_val, source_state)
        target_val = _expected_fixed_value(active_val, target_state)
        observed = _read_u16_le(raw, actual_off)
        if observed != expected_src:
            raise PrefixReferenceError(
                f"Invalid fixed uint16 at norm+{norm_off} (actual+{actual_off}): "
                f"got 0x{observed:04x}, expected 0x{expected_src:04x} for source state {source_state.value}"
            )
        fixed_patches.append(
            Uint16FieldPatch(
                normalized_offset=norm_off,
                actual_offset=actual_off,
                kind="fixed",
                before_value=observed,
                after_value=target_val,
            )
        )

    # 3. Validate base at normalized 832, equal copies at 840 & 1046, and all derived fields
    base_actual_off = BASE_PRIMARY_OFFSET + shift
    source_base = _read_u16_le(raw, base_actual_off)

    base_map = (
        ACTIVE_TO_SUPPRESSED_BASE
        if source_state == CutState.ACTIVE
        else SUPPRESSED_TO_ACTIVE_BASE
    )
    if source_base not in base_map:
        allowed = ", ".join(f"0x{b:04x}" for b in sorted(base_map))
        raise PrefixReferenceError(
            f"Unknown variable base 0x{source_base:04x} at norm+{BASE_PRIMARY_OFFSET} "
            f"(actual+{base_actual_off}) for source state {source_state.value}; expected one of {{{allowed}}}"
        )
    target_base = base_map[source_base]

    for copy_norm in BASE_COPY_OFFSETS:
        copy_actual = copy_norm + shift
        copy_val = _read_u16_le(raw, copy_actual)
        if copy_val != source_base:
            raise PrefixReferenceError(
                f"Contradictory base copy at norm+{copy_norm} (actual+{copy_actual}): "
                f"got 0x{copy_val:04x}, expected 0x{source_base:04x}"
            )

    src_var_specs = _variable_field_specs(source_base)
    dst_var_specs = dict(_variable_field_specs(target_base))

    variable_patches: list[Uint16FieldPatch] = []
    for norm_off, expected_src in src_var_specs:
        actual_off = norm_off + shift
        observed = _read_u16_le(raw, actual_off)
        if observed != expected_src:
            raise PrefixReferenceError(
                f"Invalid variable uint16 at norm+{norm_off} (actual+{actual_off}): "
                f"got 0x{observed:04x}, expected 0x{expected_src:04x} (base 0x{source_base:04x})"
            )
        variable_patches.append(
            Uint16FieldPatch(
                normalized_offset=norm_off,
                actual_offset=actual_off,
                kind="variable",
                before_value=observed,
                after_value=dst_var_specs[norm_off],
            )
        )

    # 4. Apply all 39 validated uint16 updates to a fresh copy
    out = bytearray(raw)
    touched_byte_indices: set[int] = set()
    for patch in (*fixed_patches, *variable_patches):
        _write_u16_le(out, patch.actual_offset, patch.after_value)
        touched_byte_indices.add(patch.actual_offset)
        touched_byte_indices.add(patch.actual_offset + 1)

    patched_bytes = bytes(out)

    # 5. Post-check: verify untouched bytes and target header/list invariants
    if len(patched_bytes) != len(raw):
        raise PrefixReferenceError("Post-check failed: trailer length changed")
    for idx in range(len(raw)):
        if idx not in touched_byte_indices and patched_bytes[idx] != raw[idx]:
            raise PrefixReferenceError(f"Post-check failed: unrelated byte mutated at +{idx}")

    revalidated = validate_terminal_trailer(patched_bytes, scan_window_end=scan_window_end)
    if revalidated.state != target_state:
        raise PrefixReferenceError("Post-check failed: target header/list state changed")

    report = PrefixReferencePatchReport(
        source_state=source_state,
        target_state=target_state,
        layout_shift=shift,
        source_base=source_base,
        target_base=target_base,
        fixed_patches=tuple(fixed_patches),
        variable_patches=tuple(variable_patches),
        max_touched_offset_exclusive=MAX_PREFIX_NORM_END + shift,
    )
    return patched_bytes, report

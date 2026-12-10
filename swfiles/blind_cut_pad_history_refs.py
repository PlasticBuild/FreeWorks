"""
FreeWorks 0.5.0 — Stock Pad CArchive Lane Reversible Reference Rewriter (Repeat-Save R1).

Pure-stdlib reversible little-endian uint16 reference rewriter scoped strictly to
one pre-extracted stock Pad CArchive lane (3394, 3410, or 3414 bytes in both states;
delta_d in {0, 16, 20}).

Preserves all 26 R1 reference words and discovers the 27th typed reference word
immediately following the UTF-16LE .SLDPRT path record anchored at [405:413].
Leaves the path, config name, exact byte length, metadata, dimensions, +92, +181,
and all other non-reference bytes unchanged. Performs no path resolution or file I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import struct


class CutState(str, Enum):
    ACTIVE = "active"
    SUPPRESSED = "suppressed"


class PadHistoryRefError(ValueError):
    """Raised when lane length, anchors, path/config framing, or source words fail."""


PAD_BASE_LEN = 3394
PAD_FIXED_OVERHEAD = 3058
MIN_PAD_LEN = PAD_FIXED_OVERHEAD + 4
MAX_PAD_LEN = PAD_FIXED_OVERHEAD + 4 * 255

# Full class-declaration anchors: (base_offset, add_delta, expected_bytes)
PAD_CLASS_ANCHORS: tuple[tuple[int, bool, bytes], ...] = (
    (243, False, b"\xff\xff\x01\x00\x16\x00moPerBodyChooserData_c"),
    (843, True, b"\xff\xff\x01\x00\x17\x00moFromSktEntSurfIdRep_c"),
    (3335, True, b"\xff\xff\x01\x00\x0f\x00moFromEndSpec_c"),
)

# Standalone path/config typed record constants
PATH_ANCHOR_OFFSET = 405
PATH_ANCHOR_BYTES = b"dle_c\xff\xfe\xff"  # [405:413] = 64 6c 65 5f 63 ff fe ff
PATH_COUNT_OFFSET = 413
PATH_DATA_OFFSET = 414
PATH_REF_ACTIVE_U16 = 0x80E4  # Suppressed = 0x80E3
CONFIG_PREFIX_BYTES = b"\xff\xfe\xff"
CONFIG_TRAILER_BYTES = b"\x02\x00\x00"
NEXT_CLASS_ANCHOR_BASE = 843

# 2 fixed absolute offsets -> ACTIVE little-endian uint16 values (SUPPRESSED = ACTIVE - 1)
PAD_FIXED_ACTIVE_U16: tuple[tuple[int, int], ...] = (
    (78, 0x00BE),
    (211, 0x003B),
)

# 24 base+d offsets -> ACTIVE little-endian uint16 values (SUPPRESSED = ACTIVE - 1)
PAD_SHIFTED_ACTIVE_U16: tuple[tuple[int, int], ...] = (
    (874, 0x80E0),
    (876, 0x00E3),
    (912, 0x80DC),
    (952, 0x80DE),
    (956, 0x80E0),
    (958, 0x00E3),
    (976, 0x80E7),
    (980, 0x80E0),
    (982, 0x00E3),
    (1100, 0x00D8),
    (1108, 0x00D8),
    (1118, 0x80DA),
    (1122, 0x80DC),
    (1162, 0x00DF),
    (1164, 0x00E8),
    (1188, 0x80DC),
    (1228, 0x00EB),
    (1230, 0x00ED),
    (1258, 0x80EF),
    (1314, 0x00D8),
    (1330, 0x8068),
    (2192, 0x80C5),
    (2821, 0x80D0),
    (3392, 0x80BD),
)


@dataclass(frozen=True)
class PadRefWordPatch:
    """Single validated little-endian uint16 reference word patch in the Pad lane."""

    kind: str  # "fixed", "path_typed", or "shifted"
    base_offset: int
    absolute_offset: int
    before_value: int
    after_value: int


@dataclass(frozen=True)
class PadHistoryRewriteReport:
    """Audit report for a verified Pad-lane reference rewrite (27 words total)."""

    source_state: CutState
    target_state: CutState
    lane_length: int
    delta_d: int
    path_code_units: int
    path_ref_offset: int
    config_code_units: int
    validated_word_count: int
    changed_absolute_offsets: tuple[int, ...]
    patches: tuple[PadRefWordPatch, ...]
    scope_note: str = (
        "PAD_LANE_REFS_REPEAT_SAVE_R1: Supports 3394/3410/3414 B lanes (d in {0,16,20}); "
        "patches 26 fixed/shifted words + 1 path-typed word (27 total)."
    )


def _state_value(active_val: int, state: CutState) -> int:
    return active_val if state == CutState.ACTIVE else active_val - 1


def _decode_path_and_config_ref(raw: bytes, delta_d: int) -> tuple[int, int, int]:
    """
    Validate the [405:413] path anchor, UTF-16LE .SLDPRT path, config-name framing,
    and trailing 02 00 00 marker.

    Returns:
        (path_code_units, path_ref_offset, config_code_units)
    """
    region_limit = NEXT_CLASS_ANCHOR_BASE + delta_d

    anchor_obs = raw[PATH_ANCHOR_OFFSET : PATH_ANCHOR_OFFSET + len(PATH_ANCHOR_BYTES)]
    if anchor_obs != PATH_ANCHOR_BYTES:
        raise PadHistoryRefError(
            f"Invalid standalone path anchor at [{PATH_ANCHOR_OFFSET}:{PATH_COUNT_OFFSET}]: "
            f"got {anchor_obs!r}, expected {PATH_ANCHOR_BYTES!r}"
        )

    path_count = raw[PATH_COUNT_OFFSET]
    if path_count == 0:
        raise PadHistoryRefError("UTF-16LE path code-unit count at +413 must be > 0")

    path_end = PATH_DATA_OFFSET + 2 * path_count
    if path_end + 2 + len(CONFIG_PREFIX_BYTES) + 1 + len(CONFIG_TRAILER_BYTES) > region_limit:
        raise PadHistoryRefError(
            f"Path code-unit count {path_count} (path_end={path_end}) exceeds bounded region "
            f"before +{region_limit}"
        )

    path_bytes = raw[PATH_DATA_OFFSET:path_end]
    try:
        path_text = path_bytes.decode("utf-16-le", errors="strict")
    except UnicodeDecodeError as exc:
        raise PadHistoryRefError(
            f"Malformed UTF-16LE path at [{PATH_DATA_OFFSET}:{path_end}]: {exc}"
        ) from exc

    if "\x00" in path_text:
        raise PadHistoryRefError("Embedded NUL character found in UTF-16LE path")
    if not path_text.lower().endswith(".sldprt"):
        raise PadHistoryRefError(
            f"Decoded path must end with .SLDPRT (case-insensitive), got {path_text!r}"
        )

    cfg_prefix_off = path_end + 2
    if raw[cfg_prefix_off : cfg_prefix_off + len(CONFIG_PREFIX_BYTES)] != CONFIG_PREFIX_BYTES:
        raise PadHistoryRefError(
            f"Invalid config string prefix at +{cfg_prefix_off}: "
            f"got {raw[cfg_prefix_off : cfg_prefix_off + 3].hex(' ')}, expected ff fe ff"
        )

    cfg_count_off = cfg_prefix_off + len(CONFIG_PREFIX_BYTES)
    cfg_count = raw[cfg_count_off]
    if cfg_count == 0:
        raise PadHistoryRefError(f"UTF-16LE config-name count at +{cfg_count_off} must be > 0")

    cfg_data_start = cfg_count_off + 1
    cfg_data_end = cfg_data_start + 2 * cfg_count
    cfg_trailer_end = cfg_data_end + len(CONFIG_TRAILER_BYTES)
    if cfg_trailer_end > region_limit:
        raise PadHistoryRefError(
            f"Config-name count {cfg_count} (end={cfg_trailer_end}) exceeds bounded region "
            f"before +{region_limit}"
        )

    try:
        cfg_text = raw[cfg_data_start:cfg_data_end].decode("utf-16-le", errors="strict")
    except UnicodeDecodeError as exc:
        raise PadHistoryRefError(
            f"Malformed UTF-16LE config name at [{cfg_data_start}:{cfg_data_end}]: {exc}"
        ) from exc

    if "\x00" in cfg_text:
        raise PadHistoryRefError("Embedded NUL character found in UTF-16LE config name")

    if raw[cfg_data_end:cfg_trailer_end] != CONFIG_TRAILER_BYTES:
        raise PadHistoryRefError(
            f"Invalid config trailing marker at +{cfg_data_end}: "
            f"got {raw[cfg_data_end:cfg_trailer_end].hex(' ')}, expected 02 00 00"
        )

    return path_count, path_end, cfg_count


def rewrite_pad_history_refs(
    pad_lane: bytes | bytearray | memoryview,
    *,
    current_state: CutState,
    target_state: CutState,
) -> tuple[bytes, PadHistoryRewriteReport]:
    """
    Validate the counted lane length, all 3 class-declaration anchors, the
    [405:413] path/config typed record, and all 27 little-endian uint16 source
    reference words before applying any write (including same-state no-op).
    """
    if not isinstance(current_state, CutState):
        raise PadHistoryRefError(f"Unsupported current_state: {current_state!r}")
    if not isinstance(target_state, CutState):
        raise PadHistoryRefError(f"Unsupported target_state: {target_state!r}")

    if not isinstance(pad_lane, (bytes, bytearray, memoryview)):
        raise PadHistoryRefError("Pad lane must contain bytes")
    lane_len = pad_lane.nbytes if isinstance(pad_lane, memoryview) else len(pad_lane)
    if not MIN_PAD_LEN <= lane_len <= MAX_PAD_LEN or lane_len % 2:
        raise PadHistoryRefError(
            f"Malformed Pad lane length: expected an even length in {MIN_PAD_LEN}..{MAX_PAD_LEN}"
        )
    raw = bytes(pad_lane)
    delta_d = lane_len - PAD_BASE_LEN

    # 1. Verify all 3 full class-declaration anchors
    for base_off, add_d, expected_bytes in PAD_CLASS_ANCHORS:
        abs_off = base_off + (delta_d if add_d else 0)
        observed_bytes = raw[abs_off : abs_off + len(expected_bytes)]
        if observed_bytes != expected_bytes:
            raise PadHistoryRefError(
                f"Invalid class-declaration anchor at +{abs_off} (base+{base_off}, d={delta_d}): "
                f"got {observed_bytes!r}, expected {expected_bytes!r}"
            )

    # 2. Decode & validate standalone path/config typed record to locate 27th word
    path_count, path_ref_off, cfg_count = _decode_path_and_config_ref(raw, delta_d)
    if lane_len != PAD_FIXED_OVERHEAD + 2 * (path_count + cfg_count):
        raise PadHistoryRefError("Pad lane length disagrees with the counted path and configuration name")

    # 3. Validate all 27 source <H words before mutating
    word_specs: list[tuple[str, int, int, int]] = (
        [("fixed", off, off, act_val) for off, act_val in PAD_FIXED_ACTIVE_U16]
        + [("path_typed", path_ref_off, path_ref_off, PATH_REF_ACTIVE_U16)]
        + [("shifted", off, off + delta_d, act_val) for off, act_val in PAD_SHIFTED_ACTIVE_U16]
    )

    planned: list[PadRefWordPatch] = []
    for kind, base_off, abs_off, active_val in word_specs:
        expected_src = _state_value(active_val, current_state)
        target_val = _state_value(active_val, target_state)
        observed = struct.unpack_from("<H", raw, abs_off)[0]
        if observed != expected_src:
            raise PadHistoryRefError(
                f"Invalid {kind} u16 reference at +{abs_off} (base+{base_off}, d={delta_d}): "
                f"got 0x{observed:04x}, expected 0x{expected_src:04x} for {current_state.value}"
            )
        planned.append(
            PadRefWordPatch(
                kind=kind,
                base_offset=base_off,
                absolute_offset=abs_off,
                before_value=observed,
                after_value=target_val,
            )
        )

    # 4. Apply writes (no-op if current_state == target_state)
    out = bytearray(raw)
    changed_offsets: list[int] = []
    for patch in planned:
        if patch.before_value != patch.after_value:
            struct.pack_into("<H", out, patch.absolute_offset, patch.after_value)
            changed_offsets.append(patch.absolute_offset)

    result_bytes = bytes(out)
    report = PadHistoryRewriteReport(
        source_state=current_state,
        target_state=target_state,
        lane_length=lane_len,
        delta_d=delta_d,
        path_code_units=path_count,
        path_ref_offset=path_ref_off,
        config_code_units=cfg_count,
        validated_word_count=len(planned),
        changed_absolute_offsets=tuple(changed_offsets),
        patches=tuple(planned),
    )
    return result_bytes, report



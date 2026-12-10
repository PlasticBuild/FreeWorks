"""
FreeWorks 0.5.0 — Local Terminal Trailer History-Record Transformer (R5).

SCOPE:
  Operates strictly on a decoded terminal trailer segment (trailer-relative offset 0).
  Patches ONLY:
    - [24:42]           : 18-byte state header
    - [154:173] / [154:165] : 19-byte Active / 11-byte Suppressed terminal cut list

  All other bytes ([0:24], [42:154], and the downstream suffix starting at +173/+165)
  are preserved verbatim modulo the +/-8-byte shift.

  Refuses full archive inputs. Provides explicit before/after trailer ranges so
  downstream callers can retarget typed owners. Includes a read-only --dry-run CLI
  for native expanded history files.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path
import sys


class CutState(str, Enum):
    ACTIVE = "active"
    SUPPRESSED = "suppressed"


class TrailerTransformError(ValueError):
    """Raised when source validation, anchor uniqueness, ordinal checks, or post-checks fail."""


class FullArchiveInputRefusedError(TrailerTransformError):
    """Raised when a full archive buffer is passed to the local trailer transformer."""


# Exact R4.1 trailer-relative layout constants
STATE_HEADER_START = 24
STATE_HEADER_END = 42
STATE_HEADER_LEN = 18

UPSTREAM_PREFIX_START = 146
UPSTREAM_PREFIX_END = 154
UPSTREAM_PREFIX_ANCHOR = b"\x00" * 8

LIST_START = 154
ACTIVE_LIST_LEN = 19
SUPPRESSED_LIST_LEN = 11
ACTIVE_LIST_END = LIST_START + ACTIVE_LIST_LEN          # 173
SUPPRESSED_LIST_END = LIST_START + SUPPRESSED_LIST_LEN  # 165

DOWNSTREAM_SHARED_ANCHOR = bytes.fromhex("01 00 00 00 66 00 00 00 03 00")  # 10 bytes
DOWNSTREAM_ANCHOR_LEN = len(DOWNSTREAM_SHARED_ANCHOR)

# Exact 18-byte [24:42] state headers
ACTIVE_STATE_HEADER = bytes.fromhex(
    "00 00 01 00 03 01 00 00 00 00 00 00 00 00 00 00 00 00"
)
SUPPRESSED_STATE_HEADER = bytes.fromhex(
    "00 00 01 00 02 01 00 00 00 00 01 00 00 00 00 00 00 00"
)

# Canonical terminal cut-list payloads
ACTIVE_CANONICAL_LIST = bytes.fromhex(
    "00 01 00 00 00 01 00 3a 00 01 00 00 00 01 00 3b 00 00 00"
)
SUPPRESSED_CANONICAL_LIST = b"\x00" * SUPPRESSED_LIST_LEN

CANONICAL_ACTIVE_ORDINALS: tuple[tuple[int, int, int], ...] = (
    (0x0001, 1, 0x003A),
    (0x0001, 1, 0x003B),
)

ARCHIVE_MAGIC_SIGNATURES: tuple[bytes, ...] = (
    b"PK\x03\x04",
    b"FREEWORKS_ARC",
    b"\x7fELF",
    b"7z\xbc\xaf",
    b"\xd0\xcf\x11\xe0",  # OLE2 / compound container
)


@dataclass(frozen=True)
class ByteRange:
    """Half-open byte range [start, end)."""

    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start


@dataclass(frozen=True)
class ValidatedTrailerSource:
    """Validated source state of a decoded terminal trailer segment."""

    state: CutState
    state_header: bytes
    list_range: ByteRange
    list_bytes: bytes
    downstream_anchor_range: ByteRange
    trailer_length: int


@dataclass(frozen=True)
class TrailerTransformResult:
    """
    Result of transforming a decoded terminal trailer segment.

    Exposes explicit before/after ranges for both the terminal cut-list record and
    the downstream shared anchor / trailer end so downstream callers can retarget
    typed owners without re-scanning.
    """

    source_state: CutState
    target_state: CutState
    byte_delta: int
    before_header_range: ByteRange
    after_header_range: ByteRange
    before_list_range: ByteRange
    after_list_range: ByteRange
    before_downstream_anchor_range: ByteRange
    after_downstream_anchor_range: ByteRange
    before_trailer_range: ByteRange
    after_trailer_range: ByteRange
    transformed_trailer: bytes


def _count_non_overlapping(haystack: bytes, needle: bytes) -> int:
    count = 0
    pos = 0
    while True:
        idx = haystack.find(needle, pos)
        if idx == -1:
            return count
        count += 1
        pos = idx + len(needle)


def _reject_full_archive_input(buf: bytes) -> None:
    if any(buf.startswith(sig) for sig in ARCHIVE_MAGIC_SIGNATURES):
        raise FullArchiveInputRefusedError(
            "REFUSED: Full archive container signature detected. "
            "Pass only the decoded terminal trailer segment."
        )


def _validate_active_list_ordinals(list_bytes: bytes) -> None:
    if len(list_bytes) != ACTIVE_LIST_LEN:
        raise TrailerTransformError(
            f"Expected {ACTIVE_LIST_LEN} bytes for Active cut list, got {len(list_bytes)}"
        )
    if list_bytes[16:19] != b"\x00\x00\x00":
        raise TrailerTransformError(
            f"Invalid 3-byte terminator in Active cut list: {list_bytes[16:19].hex(' ')}"
        )
    parsed_entries = tuple(
        (
            int.from_bytes(list_bytes[offset : offset + 2], "big"),
            int.from_bytes(list_bytes[offset + 2 : offset + 6], "big"),
            int.from_bytes(list_bytes[offset + 6 : offset + 8], "big"),
        )
        for offset in (0, 8)
    )
    if parsed_entries != CANONICAL_ACTIVE_ORDINALS:
        raise TrailerTransformError(
            f"Stale or non-canonical Active cut-list ordinals: got {parsed_entries}, "
            f"expected {CANONICAL_ACTIVE_ORDINALS}"
        )


def validate_terminal_trailer(
    trailer: bytes | bytearray | memoryview,
    *,
    scan_window_end: int | None = None,
) -> ValidatedTrailerSource:
    """
    Atomically validate BOTH the [24:42] state header and the R4.1 terminal cut-list
    anchors/payload in one operation on a decoded terminal trailer segment.
    """
    raw = bytes(trailer)
    _reject_full_archive_input(raw)

    min_len = SUPPRESSED_LIST_END + DOWNSTREAM_ANCHOR_LEN
    if len(raw) < min_len:
        raise TrailerTransformError(
            f"Truncated terminal trailer: need >= {min_len} bytes, got {len(raw)}"
        )

    # 1. Validate [24:42] state header
    header = raw[STATE_HEADER_START:STATE_HEADER_END]
    if header == ACTIVE_STATE_HEADER:
        header_state = CutState.ACTIVE
    elif header == SUPPRESSED_STATE_HEADER:
        header_state = CutState.SUPPRESSED
    else:
        raise TrailerTransformError(
            f"Invalid or stale state header at [24:42]: {header.hex(' ')}"
        )

    # 2. Validate [146:154] upstream zero prefix anchor
    upstream = raw[UPSTREAM_PREFIX_START:UPSTREAM_PREFIX_END]
    if upstream != UPSTREAM_PREFIX_ANCHOR:
        raise TrailerTransformError(
            f"Mutated upstream prefix anchor at [146:154]: {upstream.hex(' ')}"
        )

    # 3. Validate downstream shared anchor at +165 (Suppressed) or +173 (Active)
    sup_a_end = SUPPRESSED_LIST_END + DOWNSTREAM_ANCHOR_LEN
    act_a_end = ACTIVE_LIST_END + DOWNSTREAM_ANCHOR_LEN

    has_sup = raw[SUPPRESSED_LIST_END:sup_a_end] == DOWNSTREAM_SHARED_ANCHOR
    has_act = len(raw) >= act_a_end and raw[ACTIVE_LIST_END:act_a_end] == DOWNSTREAM_SHARED_ANCHOR

    if has_sup and has_act:
        raise TrailerTransformError(
            "Ambiguous duplicated downstream shared anchor at both +165 and +173"
        )
    if not has_sup and not has_act:
        if header_state == CutState.ACTIVE and len(raw) < act_a_end:
            raise TrailerTransformError(
                f"Truncated Active downstream shared anchor: need {act_a_end} bytes, got {len(raw)}"
            )
        raise TrailerTransformError(
            "Missing or mutated downstream shared anchor at +165 or +173"
        )

    # 4. Enforce anchor uniqueness within the local trailer inspection window
    anchor_end = act_a_end if has_act else sup_a_end
    window_end = min(len(raw), 256) if scan_window_end is None else scan_window_end
    if window_end < anchor_end:
        raise TrailerTransformError("scan_window_end precedes downstream anchor end")

    hits = _count_non_overlapping(raw[:window_end], DOWNSTREAM_SHARED_ANCHOR)
    if hits != 1:
        raise TrailerTransformError(
            f"Ambiguous downstream shared anchor count ({hits}) in trailer[0:{window_end}]; expected 1"
        )

    # 5. Cross-check header state vs anchor state
    anchor_state = CutState.ACTIVE if has_act else CutState.SUPPRESSED
    if anchor_state != header_state:
        raise TrailerTransformError(
            f"State conflict: header [24:42] is {header_state.value}, "
            f"but downstream anchor indicates {anchor_state.value}"
        )

    # 6. Validate terminal cut-list payload bytes and ordinals
    list_end = ACTIVE_LIST_END if anchor_state == CutState.ACTIVE else SUPPRESSED_LIST_END
    list_bytes = raw[LIST_START:list_end]
    if anchor_state == CutState.ACTIVE:
        _validate_active_list_ordinals(list_bytes)
    elif list_bytes != SUPPRESSED_CANONICAL_LIST:
        raise TrailerTransformError(
            f"Non-zero bytes in Suppressed cut list [154:165]: {list_bytes.hex(' ')}"
        )

    return ValidatedTrailerSource(
        state=anchor_state,
        state_header=header,
        list_range=ByteRange(LIST_START, list_end),
        list_bytes=list_bytes,
        downstream_anchor_range=ByteRange(list_end, list_end + DOWNSTREAM_ANCHOR_LEN),
        trailer_length=len(raw),
    )


def transform_terminal_trailer(
    trailer: bytes | bytearray | memoryview,
    target_state: CutState,
    *,
    scan_window_end: int | None = None,
) -> TrailerTransformResult:
    """
    Transform a decoded terminal trailer segment between Active and Suppressed states.

    Patches ONLY [24:42] and [154:173|165], preserving [0:24], [42:154], and the entire
    downstream suffix verbatim modulo the +/-8-byte shift. Performs full post-apply
    verification before returning.
    """
    raw = bytes(trailer)
    src = validate_terminal_trailer(raw, scan_window_end=scan_window_end)

    target_header = (
        ACTIVE_STATE_HEADER if target_state == CutState.ACTIVE else SUPPRESSED_STATE_HEADER
    )
    target_list = (
        ACTIVE_CANONICAL_LIST if target_state == CutState.ACTIVE else SUPPRESSED_CANONICAL_LIST
    )

    prefix_before_header = raw[:STATE_HEADER_START]
    middle_between_header_and_list = raw[STATE_HEADER_END:LIST_START]
    suffix_after_list = raw[src.list_range.end :]

    transformed = (
        prefix_before_header
        + target_header
        + middle_between_header_and_list
        + target_list
        + suffix_after_list
    )

    byte_delta = len(target_list) - src.list_range.length
    after_list_end = LIST_START + len(target_list)
    after_window_end = (
        None if scan_window_end is None else scan_window_end + byte_delta
    )

    # Post-apply verification: invariants on prefix, middle, suffix, and target re-parse
    if transformed[:STATE_HEADER_START] != prefix_before_header:
        raise TrailerTransformError("Post-check failed: prefix [0:24] mutated")
    if transformed[STATE_HEADER_END:LIST_START] != middle_between_header_and_list:
        raise TrailerTransformError("Post-check failed: middle [42:154] mutated")
    if transformed[after_list_end:] != suffix_after_list:
        raise TrailerTransformError("Post-check failed: downstream suffix mutated")
    if len(transformed) != len(raw) + byte_delta:
        raise TrailerTransformError("Post-check failed: unexpected transformed trailer length")

    revalidated = validate_terminal_trailer(transformed, scan_window_end=after_window_end)
    if revalidated.state != target_state:
        raise TrailerTransformError(
            f"Post-check failed: revalidated state {revalidated.state.value} != {target_state.value}"
        )

    return TrailerTransformResult(
        source_state=src.state,
        target_state=target_state,
        byte_delta=byte_delta,
        before_header_range=ByteRange(STATE_HEADER_START, STATE_HEADER_END),
        after_header_range=ByteRange(STATE_HEADER_START, STATE_HEADER_END),
        before_list_range=src.list_range,
        after_list_range=ByteRange(LIST_START, after_list_end),
        before_downstream_anchor_range=src.downstream_anchor_range,
        after_downstream_anchor_range=ByteRange(
            after_list_end, after_list_end + DOWNSTREAM_ANCHOR_LEN
        ),
        before_trailer_range=ByteRange(0, len(raw)),
        after_trailer_range=ByteRange(0, len(transformed)),
        transformed_trailer=transformed,
    )


def _parse_int(value: str) -> int:
    return int(value, 0)


def run_cli(argv: list[str] | None = None) -> int:
    """
    Read-only --dry-run CLI for native expanded history files.

    Slices the terminal trailer starting at --trailer-offset, runs the local
    transformer in memory, and prints exact before/after ranges without writing
    or modifying any file.
    """
    parser = argparse.ArgumentParser(
        prog="blind_cut_state_header",
        description=(
            "FreeWorks 0.5.0 local terminal trailer transformer (R5). "
            "CLI runs strictly in read-only --dry-run mode."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        required=True,
        help="Required flag confirming read-only dry-run execution (no files written).",
    )
    parser.add_argument(
        "--input",
        required=True,
        type=Path,
        help="Path to native expanded history binary (opened read-only).",
    )
    parser.add_argument(
        "--trailer-offset",
        required=True,
        type=_parse_int,
        help="Known byte offset where the terminal trailer segment starts (dec or 0x hex).",
    )
    parser.add_argument(
        "--target-state",
        required=True,
        choices=[CutState.ACTIVE.value, CutState.SUPPRESSED.value],
        help="Target cut state.",
    )
    parser.add_argument(
        "--scan-window-end",
        type=_parse_int,
        default=None,
        help="Optional trailer-relative upper bound for downstream anchor uniqueness scan.",
    )
    args = parser.parse_args(argv)

    if not args.input.is_file():
        print(f"ERROR: Input file not found: {args.input}", file=sys.stderr)
        return 2

    raw_file = args.input.read_bytes()
    if args.trailer_offset < 0 or args.trailer_offset >= len(raw_file):
        print(
            f"ERROR: trailer-offset {args.trailer_offset} out of bounds for {len(raw_file)}-byte file",
            file=sys.stderr,
        )
        return 2

    trailer_segment = raw_file[args.trailer_offset :]
    try:
        res = transform_terminal_trailer(
            trailer_segment,
            target_state=CutState(args.target_state),
            scan_window_end=args.scan_window_end,
        )
    except TrailerTransformError as exc:
        print(
            json.dumps(
                {
                    "status": "rejected",
                    "dry_run": True,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1

    t_off = args.trailer_offset
    payload = {
        "status": "ok",
        "dry_run": True,
        "input_read_only": True,
        "scope": "decoded_terminal_trailer_segment_only",
        "trailer_offset": t_off,
        "source_state": res.source_state.value,
        "target_state": res.target_state.value,
        "byte_delta": res.byte_delta,
        "trailer_relative_ranges": {
            "before_header": [res.before_header_range.start, res.before_header_range.end],
            "after_header": [res.after_header_range.start, res.after_header_range.end],
            "before_list": [res.before_list_range.start, res.before_list_range.end],
            "after_list": [res.after_list_range.start, res.after_list_range.end],
            "before_downstream_anchor": [
                res.before_downstream_anchor_range.start,
                res.before_downstream_anchor_range.end,
            ],
            "after_downstream_anchor": [
                res.after_downstream_anchor_range.start,
                res.after_downstream_anchor_range.end,
            ],
            "before_trailer": [res.before_trailer_range.start, res.before_trailer_range.end],
            "after_trailer": [res.after_trailer_range.start, res.after_trailer_range.end],
        },
        "file_absolute_ranges": {
            "before_list": [t_off + res.before_list_range.start, t_off + res.before_list_range.end],
            "after_list": [t_off + res.after_list_range.start, t_off + res.after_list_range.end],
            "before_downstream_anchor": [
                t_off + res.before_downstream_anchor_range.start,
                t_off + res.before_downstream_anchor_range.end,
            ],
            "after_downstream_anchor": [
                t_off + res.after_downstream_anchor_range.start,
                t_off + res.after_downstream_anchor_range.end,
            ],
        },
    }
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli())


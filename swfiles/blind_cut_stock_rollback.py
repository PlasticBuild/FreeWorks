"""
FreeWorks 0.5.0 — Stock-Only Parasolid Rollback Frame Serializer & Verifier (R1).

Pure stdlib offline serializer and independent parser/verifier for the decoded
Parasolid delta rollback frame used when the blind pocket is suppressed.
Does NOT write or package a full SLDPRT archive.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import struct
from typing import Mapping, Sequence


class StockRollbackError(ValueError):
    """Raised when roster, boundary, framing, seed fingerprint, or parse checks fail."""


# 93-byte PS delta header components (lengths verified dynamically)
PS_MAGIC = b"PS"
PS_BANNER_ASCII = b": TRANSMIT FILE (deltas) created by modeller version 3501256"
PS_SCHEMA_ASCII = b"SCH_3501256_35102_13006"

PS_HEADER_BYTES = (
    PS_MAGIC
    + struct.pack(">I", len(PS_BANNER_ASCII))
    + PS_BANNER_ASCII
    + struct.pack(">I", len(PS_SCHEMA_ASCII))
    + PS_SCHEMA_ASCII
)
PS_HEADER_LEN = len(PS_HEADER_BYTES)  # 93 bytes

# 55-byte fixed framing constants
FRAMING_LEN = 55
FRAMING_PREFIX_0_9 = bytes.fromhex("00e7000000000003ff")
FRAMING_MID_17_20 = bytes.fromhex("0004ff")
FRAMING_MID_24_30 = bytes.fromhex("000100010001")
FRAMING_ZEROS_34_45 = b"\x00" * 11
FRAMING_TAIL_51_55 = bytes.fromhex("00010001")

VALID_PHASES: frozenset[int] = frozenset({1, 3})

# 372-byte trailer constants
TRAILER_LEN = 372
TRAILER_LINK_OFFSETS: tuple[int, ...] = (228, 232, 261, 263, 265)
TRAILER_MODE_OFFSET = 286
CANONICAL_TRAILER_NORMALIZED_SHA256 = (
    "074bd02a8ad61266b46392f8b8a5f9025e16bd01e311fb9cb82aab878688bd4a"
)


@dataclass(frozen=True)
class BoundaryWireCoverage:
    """Caller-supplied required boundary wire IDs that must appear in the rollback rows."""

    wall_wire_ids: frozenset[int]
    lower_rim_wire_ids: frozenset[int]
    upper_rim_wire_ids: frozenset[int]
    upper_cap_wire_ids: frozenset[int]


@dataclass(frozen=True)
class RollbackRow:
    """Single ordered big-endian (wire_id, kind) rollback row."""

    wire_id: int
    kind: int


@dataclass(frozen=True)
class ParsedStockRollback:
    """Independently parsed and verified representation of a serialized rollback frame."""

    first_id: int
    second_id: int
    third_id: int
    sequence: int
    node_budget: int
    phase: int
    rows: tuple[RollbackRow, ...]
    trailer_links: tuple[int, int, int, int, int]
    trailer_mode: int
    trailer_normalized_sha256: str
    total_length: int


def _check_uint16(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (0 <= value <= 0xFFFF):
        raise StockRollbackError(f"{name} must be uint16 (0..65535), got {value!r}")
    return value


def _check_uint32(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (0 <= value <= 0xFFFFFFFF):
        raise StockRollbackError(f"{name} must be uint32 (0..4294967295), got {value!r}")
    return value


def normalize_trailer_seed(trailer_seed: bytes | bytearray | memoryview) -> tuple[bytes, str]:
    """
    Zero the 5 uint16 link fields (228, 232, 261, 263, 265) and mode byte (286)
    in a 372-byte trailer seed and return (normalized_bytes, sha256_hex).
    """
    raw = bytes(trailer_seed)
    if len(raw) != TRAILER_LEN:
        raise StockRollbackError(
            f"Malformed trailer seed length: expected {TRAILER_LEN} bytes, got {len(raw)}"
        )
    buf = bytearray(raw)
    for off in TRAILER_LINK_OFFSETS:
        buf[off : off + 2] = b"\x00\x00"
    buf[TRAILER_MODE_OFFSET] = 0
    normalized = bytes(buf)
    digest = hashlib.sha256(normalized).hexdigest()
    return normalized, digest


def serialize_stock_rollback(
    *,
    node_roster: Mapping[int, int],
    ordered_rows: Sequence[tuple[int, int] | RollbackRow],
    boundary_coverage: BoundaryWireCoverage,
    sequence: int,
    node_budget: int,
    phase: int,
    trailer_seed: bytes | bytearray | memoryview,
    expected_trailer_sha256: str = CANONICAL_TRAILER_NORMALIZED_SHA256,
) -> bytes:
    """
    Serialize the stock-only Parasolid rollback delta frame.

    Args:
        node_roster: Mapping of graph_node_id -> node_kind (wire_id = graph_node_id + 1).
        ordered_rows: Ordered sequence of (wire_id, kind) pairs to emit.
        boundary_coverage: Required wall, lower rim, upper rim, and upper-cap wire IDs.
        sequence: Caller-supplied uint32 sequence number.
        node_budget: uint32 node budget (must satisfy len(rows) <= node_budget <= len(node_roster)).
        phase: Rollback phase byte (must be 1 or 3).
        trailer_seed: 372-byte canonical trailer seed.
        expected_trailer_sha256: Expected SHA-256 hex digest of the normalized trailer seed.
    """
    if PS_HEADER_LEN != 93:
        raise StockRollbackError(f"Internal PS header length invariant failed: {PS_HEADER_LEN}")

    if not node_roster:
        raise StockRollbackError("node_roster must be non-empty")

    # 1. Validate roster and build wire_id -> kind table (wire_id = graph_node_id + 1)
    wire_roster: dict[int, int] = {}
    for graph_id, kind in node_roster.items():
        if isinstance(graph_id, bool) or not isinstance(graph_id, int) or graph_id < 0:
            raise StockRollbackError(f"Invalid graph_node_id in roster: {graph_id!r}")
        wire_id = _check_uint16(graph_id + 1, "wire_id")
        if wire_id == 0:
            raise StockRollbackError("wire_id must be >= 1")
        wire_roster[wire_id] = _check_uint16(kind, "node_kind")

    max_wire_id = max(wire_roster)
    first = max_wire_id + 1
    second = first + 1
    third = second + 1
    if third + 1 > 0xFFFF:
        raise StockRollbackError(
            f"Derived trailer link IDs overflow uint16 for max_wire_id={max_wire_id}"
        )

    # 2. Validate scalar framing fields
    seq_val = _check_uint32(sequence, "sequence")
    budget_val = _check_uint32(node_budget, "node_budget")
    if isinstance(phase, bool) or phase not in VALID_PHASES:
        raise StockRollbackError(f"Unsupported phase {phase!r}; expected one of {sorted(VALID_PHASES)}")

    # 3. Validate ordered rows: no duplicates, exact agreement with typed node roster
    rows_out: list[RollbackRow] = []
    seen_wire_ids: set[int] = set()
    for item in ordered_rows:
        if isinstance(item, RollbackRow):
            w_id, kind = item.wire_id, item.kind
        else:
            if len(item) != 2:
                raise StockRollbackError(f"Invalid row entry: {item!r}")
            w_id, kind = item[0], item[1]
        w_id = _check_uint16(w_id, "row.wire_id")
        kind = _check_uint16(kind, "row.kind")

        if w_id in seen_wire_ids:
            raise StockRollbackError(f"Duplicate wire_id in ordered_rows: {w_id}")
        if w_id not in wire_roster:
            raise StockRollbackError(f"Row wire_id {w_id} not present in node_roster")
        if wire_roster[w_id] != kind:
            raise StockRollbackError(
                f"Row kind mismatch for wire_id {w_id}: row has {kind}, roster has {wire_roster[w_id]}"
            )
        seen_wire_ids.add(w_id)
        rows_out.append(RollbackRow(wire_id=w_id, kind=kind))

    if not (len(rows_out) <= budget_val <= len(wire_roster)):
        raise StockRollbackError(
            f"Budget invariant failed: require len(rows)={len(rows_out)} <= "
            f"node_budget={budget_val} <= num_graph_nodes={len(wire_roster)}"
        )

    # 4. Validate caller-supplied boundary wire coverage
    for group_name, req_ids in (
        ("wall_wire_ids", boundary_coverage.wall_wire_ids),
        ("lower_rim_wire_ids", boundary_coverage.lower_rim_wire_ids),
        ("upper_rim_wire_ids", boundary_coverage.upper_rim_wire_ids),
        ("upper_cap_wire_ids", boundary_coverage.upper_cap_wire_ids),
    ):
        if not req_ids:
            raise StockRollbackError(f"Boundary coverage group '{group_name}' must be non-empty")
        missing = sorted(req_ids - seen_wire_ids)
        if missing:
            raise StockRollbackError(
                f"Insufficient boundary coverage for '{group_name}': missing wire IDs {missing}"
            )

    # 5. Validate 372-byte trailer seed fingerprint before writing links
    _, norm_digest = normalize_trailer_seed(trailer_seed)
    if norm_digest != expected_trailer_sha256.lower():
        raise StockRollbackError(
            f"Trailer seed normalized SHA-256 mismatch: got {norm_digest}, "
            f"expected {expected_trailer_sha256.lower()}"
        )

    # 6. Build 55-byte fixed framing
    framing = (
        FRAMING_PREFIX_0_9
        + struct.pack(">HHI", first, second, seq_val)
        + FRAMING_MID_17_20
        + struct.pack(">HH", second, third)
        + FRAMING_MID_24_30
        + struct.pack(">I", budget_val)
        + FRAMING_ZEROS_34_45
        + struct.pack(">BBI", phase, 0, seq_val)
        + FRAMING_TAIL_51_55
    )
    if len(framing) != FRAMING_LEN:
        raise StockRollbackError(f"Internal framing length invariant failed: {len(framing)}")

    # 7. Encode ordered rows
    rows_bytes = b"".join(struct.pack(">HH", r.wire_id, r.kind) for r in rows_out)

    # 8. Populate trailer replacement links & mode byte
    trailer_out = bytearray(trailer_seed)
    link_values = (third + 1, third, third, third + 1, second)
    for off, val in zip(TRAILER_LINK_OFFSETS, link_values):
        struct.pack_into(">H", trailer_out, off, val)
    trailer_out[TRAILER_MODE_OFFSET] = 2 if phase == 3 else 3

    return PS_HEADER_BYTES + framing + rows_bytes + bytes(trailer_out)


def parse_and_verify_stock_rollback(
    data: bytes | bytearray | memoryview,
    *,
    expected_trailer_sha256: str = CANONICAL_TRAILER_NORMALIZED_SHA256,
) -> ParsedStockRollback:
    """
    Independently parse and verify a serialized stock-only Parasolid rollback frame.
    """
    raw = bytes(data)
    min_len = PS_HEADER_LEN + FRAMING_LEN + TRAILER_LEN
    if len(raw) < min_len:
        raise StockRollbackError(
            f"Truncated rollback frame: need >= {min_len} bytes, got {len(raw)}"
        )

    # 1. Verify 93-byte PS header
    if raw[:PS_HEADER_LEN] != PS_HEADER_BYTES:
        raise StockRollbackError("Invalid 93-byte PS delta header")

    # 2. Parse & verify 55-byte framing
    f = raw[PS_HEADER_LEN : PS_HEADER_LEN + FRAMING_LEN]
    if f[0:9] != FRAMING_PREFIX_0_9:
        raise StockRollbackError("Invalid framing bytes [0:9]")
    first, second, seq1 = struct.unpack_from(">HHI", f, 9)
    if f[17:20] != FRAMING_MID_17_20:
        raise StockRollbackError("Invalid framing bytes [17:20]")
    second_copy, third = struct.unpack_from(">HH", f, 20)
    if f[24:30] != FRAMING_MID_24_30:
        raise StockRollbackError("Invalid framing bytes [24:30]")
    node_budget = struct.unpack_from(">I", f, 30)[0]
    if f[34:45] != FRAMING_ZEROS_34_45:
        raise StockRollbackError("Invalid framing zero pad [34:45]")
    phase, pad46, seq2 = struct.unpack_from(">BBI", f, 45)
    if f[51:55] != FRAMING_TAIL_51_55:
        raise StockRollbackError("Invalid framing tail [51:55]")

    if second != first + 1 or second_copy != second or third != second + 1:
        raise StockRollbackError(
            f"Inconsistent framing IDs: first={first}, second={second}/{second_copy}, third={third}"
        )
    if seq1 != seq2:
        raise StockRollbackError(f"Framing sequence mismatch: {seq1} != {seq2}")
    if phase not in VALID_PHASES:
        raise StockRollbackError(f"Unsupported framing phase: {phase}")
    if pad46 != 0:
        raise StockRollbackError(f"Non-zero framing byte [46]: {pad46}")

    # 3. Parse & verify ordered rows
    rows_start = PS_HEADER_LEN + FRAMING_LEN
    rows_end = len(raw) - TRAILER_LEN
    rows_byte_len = rows_end - rows_start
    if rows_byte_len % 4 != 0:
        raise StockRollbackError(
            f"Row section byte length ({rows_byte_len}) is not a multiple of 4"
        )

    rows: list[RollbackRow] = []
    seen: set[int] = set()
    for pos in range(rows_start, rows_end, 4):
        w_id, kind = struct.unpack_from(">HH", raw, pos)
        if w_id == 0 or w_id >= first:
            raise StockRollbackError(
                f"Row wire_id {w_id} out of valid range 1..{first - 1}"
            )
        if w_id in seen:
            raise StockRollbackError(f"Duplicate wire_id {w_id} in parsed rollback rows")
        seen.add(w_id)
        rows.append(RollbackRow(wire_id=w_id, kind=kind))

    if len(rows) > node_budget:
        raise StockRollbackError(
            f"Parsed row count ({len(rows)}) exceeds node_budget ({node_budget})"
        )

    # 4. Parse & verify 372-byte trailer
    trailer = raw[rows_end:]
    _, norm_digest = normalize_trailer_seed(trailer)
    if norm_digest != expected_trailer_sha256.lower():
        raise StockRollbackError(
            f"Parsed trailer normalized SHA-256 mismatch: got {norm_digest}, "
            f"expected {expected_trailer_sha256.lower()}"
        )

    links = tuple(struct.unpack_from(">H", trailer, off)[0] for off in TRAILER_LINK_OFFSETS)
    expected_links = (third + 1, third, third, third + 1, second)
    if links != expected_links:
        raise StockRollbackError(
            f"Trailer link mismatch: got {links}, expected {expected_links}"
        )

    mode = trailer[TRAILER_MODE_OFFSET]
    expected_mode = 2 if phase == 3 else 3
    if mode != expected_mode:
        raise StockRollbackError(
            f"Trailer mode mismatch for phase {phase}: got {mode}, expected {expected_mode}"
        )

    return ParsedStockRollback(
        first_id=first,
        second_id=second,
        third_id=third,
        sequence=seq1,
        node_budget=node_budget,
        phase=phase,
        rows=tuple(rows),
        trailer_links=links,  # type: ignore[arg-type]
        trailer_mode=mode,
        trailer_normalized_sha256=norm_digest,
        total_length=len(raw),
    )


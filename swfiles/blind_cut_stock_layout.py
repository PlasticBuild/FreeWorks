from __future__ import annotations

import argparse
import hashlib
import hmac
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

HEADER_STRUCT = struct.Struct(">8sHHII")
MAGIC = b"FWSTOCK\x00"
VERSION = 1
MAIN_FRAME_LENGTH = 4178
ROLLBACK_FRAME_LENGTH = 808
TOTAL_SIZE = HEADER_STRUCT.size + MAIN_FRAME_LENGTH + ROLLBACK_FRAME_LENGTH

_MAIN_BANNER = b": TRANSMIT FILE (partition) created by modeller version 3501256"
_ROLLBACK_BANNER = b": TRANSMIT FILE (deltas) created by modeller version 3501256"
_SCHEMA_NAME = b"SCH_3501256_35102_13006"
_SCHEMA_BLOCK = struct.pack(">I", len(_SCHEMA_NAME)) + _SCHEMA_NAME

MAIN_FRAME_HEADER = (
    b"PS" + struct.pack(">I", len(_MAIN_BANNER)) + _MAIN_BANNER + _SCHEMA_BLOCK
)
ROLLBACK_FRAME_HEADER = (
    b"PS" + struct.pack(">I", len(_ROLLBACK_BANNER)) + _ROLLBACK_BANNER + _SCHEMA_BLOCK
)

_HEX_CHARS = frozenset("0123456789abcdefABCDEF")


def _validate_pad_id(pad_id: int) -> int:
    if isinstance(pad_id, bool) or not isinstance(pad_id, int):
        raise TypeError("pad_id must be a non-bool int")
    if not (1 <= pad_id <= 0xFFFF):
        raise ValueError(f"pad_id must be in 1..65535, got {pad_id}")
    return pad_id


def _validate_frame(frame: bytes, expected_len: int, expected_header: bytes, name: str) -> bytes:
    if not isinstance(frame, bytes):
        raise TypeError(f"{name} must be bytes")
    if len(frame) != expected_len:
        raise ValueError(f"{name} length must be {expected_len}, got {len(frame)}")
    if not frame.startswith(expected_header):
        raise ValueError(f"{name} has invalid Parasolid header or schema")
    return frame


def _validate_sha256_hex(expected_sha256: str) -> str:
    if not isinstance(expected_sha256, str):
        raise TypeError("expected_sha256 must be str")
    if len(expected_sha256) != 64 or any(c not in _HEX_CHARS for c in expected_sha256):
        raise ValueError("expected_sha256 must be 64 ASCII hex characters")
    return expected_sha256.lower()


@dataclass(frozen=True, slots=True)
class StockLayout:
    pad_id: int
    main_frame: bytes
    rollback_frame: bytes

    def __post_init__(self) -> None:
        _validate_pad_id(self.pad_id)
        _validate_frame(self.main_frame, MAIN_FRAME_LENGTH, MAIN_FRAME_HEADER, "main_frame")
        _validate_frame(
            self.rollback_frame, ROLLBACK_FRAME_LENGTH, ROLLBACK_FRAME_HEADER, "rollback_frame"
        )


def pack_layout(layout: StockLayout) -> bytes:
    if not isinstance(layout, StockLayout):
        raise TypeError("layout must be StockLayout")
    header = HEADER_STRUCT.pack(
        MAGIC, VERSION, layout.pad_id, MAIN_FRAME_LENGTH, ROLLBACK_FRAME_LENGTH
    )
    return header + layout.main_frame + layout.rollback_frame


def load_layout(data: bytes, *, expected_sha256: str) -> StockLayout:
    if not isinstance(data, bytes):
        raise TypeError("data must be bytes")
    expected_hex = _validate_sha256_hex(expected_sha256)
    if len(data) != TOTAL_SIZE:
        raise ValueError(f"packed layout must be exactly {TOTAL_SIZE} bytes, got {len(data)}")

    actual_hex = hashlib.sha256(data).hexdigest()
    if not hmac.compare_digest(actual_hex, expected_hex):
        raise ValueError("SHA-256 digest mismatch")

    magic, version, pad_id, main_len, rollback_len = HEADER_STRUCT.unpack_from(data, 0)
    if magic != MAGIC:
        raise ValueError("invalid magic")
    if version != VERSION:
        raise ValueError(f"unsupported version: {version}")
    if main_len != MAIN_FRAME_LENGTH or rollback_len != ROLLBACK_FRAME_LENGTH:
        raise ValueError(f"unexpected frame lengths: ({main_len}, {rollback_len})")

    main_start = HEADER_STRUCT.size
    rollback_start = main_start + MAIN_FRAME_LENGTH
    return StockLayout(
        pad_id=pad_id,
        main_frame=data[main_start:rollback_start],
        rollback_frame=data[rollback_start:TOTAL_SIZE],
    )


def _read_exact_frame(path: Path, expected_len: int) -> bytes:
    with path.open("rb") as fh:
        raw = fh.read(expected_len + 1)
    if len(raw) != expected_len:
        raise ValueError(f"{path} must be exactly {expected_len} bytes, got {len(raw)}")
    return raw


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pack validated blind-cut stock Parasolid frames.")
    parser.add_argument("--main", required=True, type=Path, help="Main partition frame file")
    parser.add_argument("--rollback", required=True, type=Path, help="Rollback deltas frame file")
    parser.add_argument("--pad-id", required=True, type=int, help="Template Pad ID (1..65535)")
    parser.add_argument("--output", required=True, type=Path, help="Output blob path (no overwrite)")
    args = parser.parse_args(argv)

    main_frame = _read_exact_frame(args.main, MAIN_FRAME_LENGTH)
    rollback_frame = _read_exact_frame(args.rollback, ROLLBACK_FRAME_LENGTH)
    blob = pack_layout(StockLayout(args.pad_id, main_frame, rollback_frame))

    with args.output.open("xb") as out:
        out.write(blob)

    print(hashlib.sha256(blob).hexdigest())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))



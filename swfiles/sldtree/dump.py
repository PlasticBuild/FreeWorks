# SPDX-License-Identifier: LGPL-2.1-or-later
"""Inspect native container streams and compare ladder-part revisions."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

from .container import read_streams
from .reader import read_tree


_PRINTABLE = re.compile(rb"[ -~]{4,}")


def _preview(payload: bytes, limit: int) -> str:
    text = " ".join(match.group().decode("ascii") for match in _PRINTABLE.finditer(payload[:limit]))
    return text[:240]


def _rows(streams: dict[str, bytes], selected: str | None, preview: int):
    for name in sorted(streams):
        if selected and selected.casefold() not in name.casefold():
            continue
        payload = streams[name]
        yield {
            "name": name,
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "hex": payload[:preview].hex(" "),
            "strings": _preview(payload, max(preview, 256)),
        }


def _load(path: Path) -> tuple[str, dict[str, bytes]]:
    with path.open("rb") as handle:
        return read_streams(handle.read())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("part", type=Path)
    parser.add_argument("--stream", help="select names containing this text")
    parser.add_argument("--preview", type=int, default=64, help="hex bytes per stream (max 4096)")
    parser.add_argument("--compare", type=Path, help="another revision of the part")
    parser.add_argument("--tree", action="store_true", help="print the decoded tree as JSON")
    args = parser.parse_args(argv)
    kind, streams = _load(args.part)
    print(f"container={kind} streams={len(streams)} file={args.part.name}")
    if args.compare:
        _, other = _load(args.compare)
        names = sorted(set(streams) | set(other))
        for name in names:
            if args.stream and args.stream.casefold() not in name.casefold():
                continue
            left, right = streams.get(name), other.get(name)
            status = "same" if left == right else "added" if left is None else "removed" if right is None else "changed"
            if status != "same":
                print(f"{status:7s} {len(left) if left is not None else '-':>10} {len(right) if right is not None else '-':>10} {name}")
    else:
        for row in _rows(streams, args.stream, min(max(args.preview, 0), 4096)):
            print(f"\n{row['name']}  size={row['size']}  sha256={row['sha256']}")
            if row["hex"]:
                print(f"  hex: {row['hex']}")
            if row["strings"]:
                print(f"  text: {row['strings']}")
    if args.tree:
        print(json.dumps(read_tree(str(args.part)), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

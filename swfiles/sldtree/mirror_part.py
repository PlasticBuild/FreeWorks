# SPDX-License-Identifier: LGPL-2.1-or-later
"""Mirror Part (derived part) records.

A part made with Insert > Mirror Part holds no modelling features of its own: its tree is the
planes plus one moMirrorStock_c feature that names the source part file and configuration.
The stored body is the source part's body reflected in a plane. The plane reference is not
decoded yet (only one corpus sample: arm right = arm left reflected in XY, checked exactly
against both stored bodies), so the feature lists the principal planes as candidates and the
rebuild must keep only a candidate whose reflection matches the stored body exactly.
"""

import os
import re

_CLASS = b"moMirrorStock_c"
_STRING = re.compile(rb"\xff\xfe\xff([\x00-\xff])")


def enabled():
    return os.environ.get("FW_MIRROR_PART", "1") != "0"


def _strings(payload, start, end):
    """(offset, text) of each length-prefixed UTF-16 string from start to end."""
    out = []
    at = start
    while True:
        m = _STRING.search(payload, at, end)
        if not m:
            return out
        n = m.group(1)[0]
        body = payload[m.end():m.end() + 2 * n]
        if len(body) < 2 * n:
            return out
        try:
            text = body.decode("utf-16le")
        except UnicodeDecodeError:
            text = None
        if text is not None:
            out.append((m.start(), text))
        at = m.end() + 2 * n if text is not None else m.end()


def read_mirror_part(payload):
    """The Mirror Part record, or None."""
    at = payload.find(_CLASS)
    if at < 0 or payload.find(_CLASS, at + 1) >= 0:
        return None
    strings = _strings(payload, at + len(_CLASS), len(payload))
    if not strings or not strings[0][1]:
        return None
    name = strings[0][1]
    for index, (offset, text) in enumerate(strings[1:], 1):
        if text.lower().endswith(".sldprt") and ("\\" in text or "/" in text):
            rest = [t for _o, t in strings[index + 1:] if t]
            source_name = rest[0] if rest else None
            config = rest[1] if len(rest) > 1 else None
            base = re.split(r"[\\/]", text)[-1]
            if source_name and os.path.splitext(base)[0].lower() != source_name.lower():
                source_name = os.path.splitext(base)[0]
            return {
                "name": name,
                "record_offset": at,
                "source_path": text,
                "source_path_offset": offset,
                "source_file": base,
                "source_name": source_name,
                "source_configuration": config,
            }
    return None


def annotate(tree, payload, source=None):
    """Append the Mirror Part feature after the planes (once). tree['native_part_path'] is the opened
    part's own path, so the rebuild finds source_file next to it (the stored source_path is where
    the source was when SOLIDWORKS saved, often another machine)."""
    if not enabled() or not payload or tree is None:
        return
    if any(f.get("kind") == "mirror_part" for f in tree.get("features", [])):
        return
    record = read_mirror_part(payload)
    if record is None:
        return
    tree.setdefault("features", []).append({
        "name": record["name"],
        "type": "MirrorStock",
        "kind": "mirror_part",
        "source_file": record["source_file"],
        "source_path": record["source_path"],
        "source_name": record["source_name"],
        "source_configuration": record["source_configuration"],
        "mirror_plane": None,
        "mirror_plane_candidates": ["XY", "XZ", "YZ"],
        "mirror_plane_rule": "keep only a candidate whose reflection of the source body matches the stored body",
    })
    if source:
        tree["native_part_path"] = os.path.abspath(os.fspath(source))

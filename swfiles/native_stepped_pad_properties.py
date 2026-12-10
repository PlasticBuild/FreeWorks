# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve the file information namespace and the one-generation native BOM name."""
from xml.sax.saxutils import escape

from .native_body_position import require
from .native_file_title_metadata import property_spans


_NAME = "SW-File Name"
_TITLE = "SW-File Title"
_BOM = "SW-BOM Part Number"
_LEGACY = {_NAME: "3", "SW-Folder Name": "4"}
_CURRENT = {**_LEGACY, _BOM: "46", _TITLE: "47"}


def rewrite_properties(data, *, old_current, previous_stem, target_stem, legacy):
    """Set the native filename and retain a custom BOM or advance its derived name."""
    require(isinstance(target_stem, str) and bool(target_stem) and
            target_stem not in (".", "..") and not target_stem.endswith((" ", ".")) and
            all(ord(c) >= 32 and c not in '<>:"/\\|?*' for c in target_stem),
            "Invalid native part filename")
    ids = _LEGACY if legacy else _CURRENT
    absent = (_TITLE, _BOM) if legacy else ()
    aliases = {f"{name}({name.removeprefix('SW-')})": pid for name, pid in ids.items()}
    fields = property_spans(data, ids, absent=absent, dictionary_aliases=aliases)
    require(fields[_NAME][2] == old_current and (legacy or fields[_TITLE][2] == old_current),
            "The filename properties do not agree with the source part")
    desired = {_NAME: target_stem}
    if not legacy:
        desired[_TITLE] = target_stem
        if fields[_BOM][2] == previous_stem:
            desired[_BOM] = old_current
    changes = []
    for field, value in desired.items():
        start, end, current = fields[field]
        if current != value:
            require(b"<" not in data[start:end], "Unexpected markup inside a native title")
            changes.append((start, end, escape(value).encode("utf-8")))
    if not changes:
        return data
    result = data
    for start, end, encoded in sorted(changes, reverse=True):
        result = result[:start] + encoded + result[end:]
    parsed = property_spans(result, ids, absent=absent, dictionary_aliases=aliases)
    require(all(parsed[k][2] == desired.get(k, v[2]) for k, v in fields.items()),
            "Native file information did not survive title replacement")
    return result

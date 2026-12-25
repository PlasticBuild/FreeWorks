# SPDX-License-Identifier: LGPL-2.1-or-later
"""The text a sketch writes (class sgTextHandle), as a cut or boss engraves it.

Measured on brazo1 (two cuts, 10 mm deep, of the text USACH in Cooper Black): the text, 36 to 48 bytes that are zero but for
the flags of its place, its character format (class utCharFormat_c, named the first time) with the name of the font, and
-1.0 as a double. FreeWorks doesn't draw the letters. It uses this only to tell what a cut without an outline is."""

import re

_TEXT = rb"\xff\xfe\xff([\x01-\xfe])"
_FORMAT = re.compile(rb"(?:\xff\xff\x01\x00\x0e\x00utCharFormat_c|[\x00-\xff][\x80-\xfe])" + _TEXT, re.DOTALL)
_BEHIND = bytes(6) + b"\xf0\xbf"
_GAP = 64


def _string(payload, at):
    """(text, offset behind it) of the string whose length byte is at at - 1."""
    end = at + 2 * payload[at - 1]
    return payload[at:end].decode("utf-16le", "replace"), end


def read_text(record):
    """[(text, font)] of a sketch record."""
    found = []
    for match in _FORMAT.finditer(record):
        font, end = _string(record, match.end())
        if record[end:end + 8] != _BEHIND or not font.isprintable():
            continue
        for start in re.finditer(_TEXT, record[max(0, match.start() - _GAP - 512):match.start()], re.DOTALL):
            text, behind = _string(record, max(0, match.start() - _GAP - 512) + start.end())
            if text.strip() and 0 <= match.start() - behind <= _GAP and not record[behind:match.start()].strip(b"\0\1"):
                found.append((text, font))
                break
    return found


def annotate(tree, payload, names):
    """Give every sketch that writes text its "text": the texts and their fonts."""
    if b"sgTextHandle" not in payload:
        return
    starts = sorted((name.offset, name.object_id, name.value) for name in names if name.object_id is not None)
    for feature in tree["features"]:
        if "sketch" not in feature:
            continue
        own = [(offset, number) for offset, number, value in starts if value == feature["name"]]
        if not own:
            continue
        offset, number = own[-1]
        end = min((at for at, other, _value in starts if at > offset and other != number), default=len(payload))
        text = read_text(payload[offset:end])
        if text:
            feature["sketch"]["text"] = text

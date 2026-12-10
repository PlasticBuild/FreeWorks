# SPDX-License-Identifier: LGPL-2.1-or-later
"""Validate the native revolve header journal and its counted document owner."""

from pathlib import PureWindowsPath
from struct import unpack_from


MODEL_HEADER = b"\xff\xff\x01\x00\x0a\x00moHeader_c"
EXTERNAL_OWNER = (b"\xff\xff\x01\x00\x0d\x00moExtObject_c"
                  b"\xff\xff\x01\x00\x11\x00moCStringHandle_c")
UTF16_COUNT = b"\xff\xfe\xff"
REVOLVE_OWNER = b"\x1f\0\0\0" + UTF16_COUNT + b"\x08" + "Revolve1".encode("utf-16-le")
SKETCH_OWNER = b"\x1a\0\0\0" + UTF16_COUNT + b"\x07" + "Sketch1".encode("utf-16-le")
DEFAULT_CONFIGURATION = b"\xff" * 4 + UTF16_COUNT + b"\x07" + "Default".encode("utf-16-le")
SKETCH_JOURNAL = 1798
OWNER_ALIAS_BASE = 0x8044
OWNER_TAIL_SIZE = 289


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _short_unicode(data, position):
    require(position + 4 <= len(data) and data.startswith(UTF16_COUNT, position),
            "Expected a native counted UTF-16 owner string")
    count = data[position + 3]
    start = position + 4
    end = start + 2 * count
    require(0 < count < 255 and end <= len(data), "Invalid short owner string length")
    text = data[start:end].decode("utf-16-le")
    require("\0" not in text, "Invalid embedded null in owner string")
    return text, end


def _after_journal(header, start):
    require(start + 4 <= len(header) and header[start:start + 2] == b"\x08\x80",
            "The native model header lacks the measured journal framing")
    count, = unpack_from("<H", header, start + 2)
    cursor = start + 4
    end = cursor + 30 + (count - 1) * 32
    require(0 < count <= 0xffff - OWNER_ALIAS_BASE and end <= len(header) - OWNER_TAIL_SIZE,
            "The model-header journal count does not fit its record")
    for index in range(count):
        label = "Created" if index == 0 else "Modified"
        tag = b"\x0a\x80" + bytes((int(index > 0),)) + bytes(5)
        require(header[cursor:cursor + 8] == tag and any(header[cursor + 8:cursor + 12]),
                "Unexpected native model-header journal entry")
        saved_label, cursor = _short_unicode(header, cursor + 12)
        require(saved_label == label, "Unexpected native model-header journal label")
    require(cursor == end, "The native model-header journal width disagrees with its records")
    return count, cursor


def fit_header_journal(header, epoch):
    """Return the native owner path and title after qualifying both save journals."""
    require(header.startswith(MODEL_HEADER), "Expected the native rounded revolve model header")
    sketch_count, sketch = _after_journal(header, SKETCH_JOURNAL)
    require(header.startswith(SKETCH_OWNER, sketch), "The native model header lost its bound sketch")
    count, cursor = _after_journal(header, sketch + len(SKETCH_OWNER))

    require(header.startswith(REVOLVE_OWNER, cursor)
            and len(epoch) == 4 and header[cursor + 34:cursor + 38] == epoch
            and header.startswith(EXTERNAL_OWNER, cursor + 38),
            "The model header lost its bound feature, owner or shared display epoch")
    path, position = _short_unicode(header, cursor + 38 + len(EXTERNAL_OWNER))
    owner_alias = int.from_bytes(header[position:position + 2], "little")
    require(owner_alias == OWNER_ALIAS_BASE + sketch_count + count - 1,
            "The model-header title handle has an unexpected class reference")
    title, tail = _short_unicode(header, position + 2)
    windows = PureWindowsPath(path)
    require(windows.is_absolute() and windows.suffix.casefold() == ".sldprt"
            and windows.stem.casefold() == title.casefold(),
            "The native model-header owner path and title disagree")

    require(len(header) - tail == OWNER_TAIL_SIZE, "Unexpected native model-header owner suffix width")
    saved_stamp, = unpack_from("<I", header, tail + 21)
    shaped_stamp, = unpack_from("<I", header, tail + 109)
    require(header.startswith(DEFAULT_CONFIGURATION, tail + 33)
            and 0 < shaped_stamp <= saved_stamp
            and header[-176:-160] == b"\x06\x80" + bytes(10) + b"\x01\0\0\0"
            and header[-80:-64] == b"\xff" * 12 + b"\x02\0\0\0",
            "The model-header configuration and bounds suffix no longer match")
    return path, title

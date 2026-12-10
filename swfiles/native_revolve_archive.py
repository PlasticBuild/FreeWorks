# SPDX-License-Identifier: LGPL-2.1-or-later
"""Omit the obsolete graphics of a measured stock native revolve save."""

from struct import pack_into

from .native_partial_revolve_bounds import DISPLAY, GRAPHICS_STREAMS, LW, require


GRAPHICS_2024 = {DISPLAY, "Preview", "PreviewPNG", "_DL_VERSION_17000/DLUpdateStamp"}


def stock_graphics_match(streams):
    """Recognize a full native envelope with graphics from its current solid."""
    if len(streams) != 40 or not GRAPHICS_STREAMS <= streams.keys():
        return False
    display = streams[DISPLAY]
    tight = streams[LW][4:84]
    return (len(tight) == 80 and display.startswith(b"\x01\x00\x00\x00" * 2)
            and display[8:88] == display[-903:-823] == tight)


def _central_entries(archive):
    records = list(archive.streams.values())
    ends = [stream.central for stream in records[1:]] + [archive.central_entries_end]
    return {stream.name: archive.data[stream.central:end] for stream, end in zip(records, ends, strict=True)}


def without_stock_graphics(codec, archive):
    """Write the verified compact envelope with unchanged retained member bytes."""
    require(len(archive.streams) == 40 and GRAPHICS_STREAMS <= archive.streams.keys(),
            "The native revolve has an unrecognized graphics stream inventory")
    return without_graphics(codec, archive, GRAPHICS_STREAMS)


def without_graphics(codec, archive, graphics):
    """Drop qualified display caches and preserve all other packed members."""
    require(graphics <= archive.streams.keys(), "The native revolve has an incomplete display cache")
    names = archive.streams.keys() - graphics
    bias = codec["OFFSET_BIAS"]
    result = bytearray(archive.data[:bias])
    offsets = {}
    for stream in sorted(archive.streams.values(), key=lambda entry: entry.local):
        if stream.name in names:
            offsets[stream.name] = len(result) - bias
            result.extend(archive.data[stream.local:stream.end])

    central = len(result)
    entries = _central_entries(archive)
    for name in entries:
        if name in names:
            entry = bytearray(entries[name])
            pack_into("<I", entry, 42, offsets[name])
            result.extend(entry)

    footer = bytearray(archive.data[archive.footer:])
    pack_into("<HHII", footer, 8, len(names), len(names), len(result) - central, central - bias)
    result.extend(footer)
    result = bytes(result)
    parsed = codec["parse_archive"](result)
    require(list(parsed.streams) == [name for name in archive.streams if name in names],
            "The compact revolve archive changed its retained stream inventory")
    for name, record in _central_entries(parsed).items():
        before, after = archive.streams[name], parsed.streams[name]
        require(entries[name][:42] == record[:42] and entries[name][46:] == record[46:]
                and archive.data[before.local:before.end] == result[after.local:after.end],
                f"The compact revolve archive changed retained member {name}")
    return result, {name: stream.expanded for name, stream in parsed.streams.items()}

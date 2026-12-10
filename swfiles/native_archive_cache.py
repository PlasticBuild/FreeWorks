# SPDX-License-Identifier: LGPL-2.1-or-later
"""Remove a measured native display member without relocating other records."""

from struct import pack_into, unpack_from


DISPLAY = "Contents/DisplayLists"


def omit_display(codec, original):
    """Keep the directory trailer and verify every retained member's bytes."""
    if DISPLAY not in original.streams:
        return original.data
    source = original.data
    members = list(original.streams.values())
    display = original.streams[DISPLAY]
    index = members.index(display)
    if (not 0 < index < len(members) - 1 or original.central_entries_end >= original.footer or
            members != sorted(members, key=lambda member: member.local)):
        raise ValueError("Unmeasured native display directory")
    central_end = members[index + 1].central
    name_size = len(DISPLAY)
    if (unpack_from("<HHH", source, display.central + 28) != (name_size, 0, 0) or
            unpack_from("<HH", source, display.local + 26) != (name_size, 0) or
            central_end != display.central + 46 + name_size or
            source[display.central + 46:central_end] != source[display.local + 30:display.payload]):
        raise ValueError("Unmeasured native display member framing")
    retained = {member.name: member for member in members if member is not display}
    if any(label in member.expanded for member in retained.values()
           for label in (b"DisplayLists", "DisplayLists".encode("utf-16-le"))):
        raise ValueError("Another native stream still refers to the display cache")
    count = len(members)
    if unpack_from("<HHIIH", source, original.footer + 8) != (
            count, count, original.footer - original.central, original.central - codec["OFFSET_BIAS"], 0):
        raise ValueError("Unmeasured native display directory footer")

    result = bytearray(source)
    result[display.local:display.end] = bytes(display.end - display.local)
    result[display.central:original.central_entries_end] = (
        source[central_end:original.central_entries_end] + bytes(central_end - display.central))
    pack_into("<HH", result, original.footer + 8, count - 1, count - 1)
    result = bytes(result)
    recovered = codec["parse_archive"](result)
    if tuple(recovered.streams) != tuple(retained):
        raise ValueError("Native display omission changed the archive roster")
    for name, old in retained.items():
        entry = recovered.streams[name]
        size = 46 + sum(unpack_from("<HHH", source, old.central + 28))
        if ((entry.local, entry.payload, entry.end, entry.expanded) != (old.local, old.payload, old.end, old.expanded) or
                result[entry.local:entry.end] != source[old.local:old.end] or
                result[entry.central:entry.central + size] != source[old.central:old.central + size]):
            raise ValueError(f"Native display omission changed {name}")
    return result

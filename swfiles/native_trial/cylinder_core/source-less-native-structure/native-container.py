"""Emit version-4 SolidWorks archive records for a measured compatibility header."""

from dataclasses import dataclass
from datetime import datetime
from struct import pack
from zlib import DEFLATED, compressobj, crc32


@dataclass(frozen=True)
class Markers:
    file: bytes
    local: bytes
    directory: bytes
    footer: bytes

    def __post_init__(self):
        tags = (self.file, self.local, self.directory, self.footer)
        if any(len(tag) != 4 for tag in tags) or len(set(tags)) != 4:
            raise ValueError("Expected distinct four-byte archive record markers")


# A jointly observed marker tuple, held constant while every other archive
# field and the compressed records are generated from the output payloads.
VERSION_4_MARKERS = Markers(*(bytes.fromhex(word) for word in (
    "59afcf33", "b4768e2a", "9c740b89", "ef22ce6d",
)))


def record_time(value):
    if not 1980 <= value.year <= 2107:
        raise ValueError("Archive timestamp is outside DOS date range")
    date = ((value.year - 1980) << 9) | (value.month << 5) | value.day
    time = (value.hour << 11) | (value.minute << 5) | (value.second // 2)
    return date << 16 | time


def encode_name(name):
    encoded = name.encode("ascii")
    if not encoded or len(encoded) > 0xffff or b"\x00" in encoded:
        raise ValueError("Invalid stream name")
    return bytes((byte << 4 | byte >> 4) & 255 for byte in encoded)


def deflate(payload):
    compressor = compressobj(9, DEFLATED, -15)
    return compressor.compress(payload) + compressor.flush()


def build(streams, markers=VERSION_4_MARKERS, *, stamp=datetime(2024, 10, 8, 12, 0)):
    """Write every ZIP-like record from its expanded stream and selected markers."""
    bodies = bytearray()
    directory = bytearray()
    count = len(streams)
    if not 1 <= count <= 0xffff:
        raise ValueError("Unsupported stream count")
    date = record_time(stamp)
    for stream, payload in streams.items():
        name = encode_name(stream)
        compressed = deflate(payload)
        fields = (20, 6, 8, date, crc32(payload), len(compressed), len(payload), len(name))
        internal = int(stream.startswith("swXmlContents/"))
        directory.extend(markers.directory + pack("<4H4I5H2I", 0, *fields, 0, 0, 0, internal, 0, len(bodies)) + name)
        bodies.extend(markers.local + pack("<3H4I2H", *fields, 0) + name + compressed)

    footer = markers.footer + pack("<4H2IH", 0, 0, count, count, len(directory), len(bodies), 0)
    return markers.file + pack(">I", 4) + bodies + directory + footer

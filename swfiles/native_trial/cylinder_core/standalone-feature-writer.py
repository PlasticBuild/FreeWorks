# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bounded index reader and experimental stream repacker for modern SLDPRT.

This writer consumes opaque, already-encoded native streams. It has no CAD
kernel or feature encoder. It preserves unidentified bytes from the original
archive. Offset-preserving rewrites are the default. Relocating payloads also
rewrites proven index offsets, but cannot correct undocumented pointers.
"""

from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
import itertools
import json
from pathlib import Path
import struct
import zlib


OFFSET_BIAS = 8
LOCAL_SIGNATURE = b"\x14\x00\x06\x00\x08\x00"
MAX_FILE = 256 * 1024**2
MAX_STREAM = 128 * 1024**2
MAX_EXPANDED = 512 * 1024**2
MAX_STREAMS = 8192
MAX_TRAILER_SEARCH = 1024**2


class ArchiveError(ValueError):
    pass


@dataclass(frozen=True)
class Stream:
    name: str
    local: int
    payload: int
    central: int
    crc: int
    packed_size: int
    size: int
    expanded: bytes

    @property
    def end(self):
        return self.payload + self.packed_size

    def summary(self):
        return {
            "local": self.local,
            "payload": self.payload,
            "central": self.central,
            "crc32": f"{self.crc:08x}",
            "packed_size": self.packed_size,
            "size": self.size,
            "sha256": sha256(self.expanded).hexdigest(),
        }


@dataclass(frozen=True)
class Archive:
    data: bytes
    central: int
    central_entries_end: int
    footer: int
    streams: dict[str, Stream]

    def summary(self):
        return {
            "size": len(self.data),
            "sha256": sha256(self.data).hexdigest(),
            "index_start": self.central,
            "index_end": self.footer,
            "index_entries_end": self.central_entries_end,
            "streams": {name: stream.summary() for name, stream in self.streams.items()},
        }


def _decode_name(encoded, rotate):
    decoded = bytes(((value >> rotate) | (value << (8 - rotate))) & 255
                    for value in encoded)
    if not decoded or any(value < 32 or value >= 127 for value in decoded):
        raise ArchiveError("invalid encoded stream name")
    return decoded.decode("ascii")


def _inflate(packed, size, crc, name):
    try:
        reader = zlib.decompressobj(-15)
        body = reader.decompress(packed, size + 1)
    except zlib.error as exc:
        raise ArchiveError(f"invalid raw DEFLATE for {name!r}") from exc
    if len(body) != size or not reader.eof or reader.unused_data or reader.unconsumed_tail:
        raise ArchiveError(f"packed or expanded length mismatch for {name!r}")
    if zlib.crc32(body) != crc:
        raise ArchiveError(f"CRC mismatch for {name!r}")
    return body


def _directory_positions(data):
    """Screen marker-independent candidates before validating both directories."""
    pos = max(0, len(data) - MAX_TRAILER_SEARCH)
    while (zero := data.find(b"\x00" * 4, pos)) >= 0:
        pos = zero + 1
        footer = zero - 4
        if footer < 8 or footer + 22 > len(data):
            continue
        count, total, index_size, stored_offset, comment = struct.unpack_from(
            "<HHIIH", data, footer + 8
        )
        central = stored_offset + OFFSET_BIAS
        if (count != total or not 1 <= count <= MAX_STREAMS
                or index_size < count * 47 or central + index_size != footer
                or footer + 22 + comment > len(data)):
            continue
        if data[central + 6:central + 12] == LOCAL_SIGNATURE:
            yield central, footer, count


def _validate_directory(data, central, footer, count):
    rotate = data[7] & 7
    local_marker = None
    central_marker = data[central:central + 4]
    cursor = central
    streams = {}
    expanded_total = 0
    for _ in range(count):
        if (cursor + 46 > footer or data[cursor:cursor + 4] != central_marker
                or data[cursor + 6:cursor + 12] != LOCAL_SIGNATURE):
            raise ArchiveError("invalid central entry")
        crc, packed_size, size, nlen, xlen, comment = struct.unpack_from(
            "<IIIHHH", data, cursor + 16
        )
        next_cursor = cursor + 46 + nlen + xlen + comment
        if not nlen or next_cursor > footer:
            raise ArchiveError("central entry extends outside directory")
        raw_name = data[cursor + 46:cursor + 46 + nlen]
        name = _decode_name(raw_name, rotate)
        if name in streams:
            raise ArchiveError(f"duplicate stream name {name!r}")

        local = struct.unpack_from("<I", data, cursor + 42)[0] + OFFSET_BIAS
        if local + 30 + nlen + packed_size > central:
            raise ArchiveError(f"local entry exceeds data region for {name!r}")
        if local_marker is None:
            local_marker = data[local:local + 4]
        if (data[local:local + 4] != local_marker
                or data[local + 4:local + 10] != LOCAL_SIGNATURE):
            raise ArchiveError(f"wrong local header for {name!r}")
        local_fields = struct.unpack_from("<IIIHH", data, local + 14)
        if local_fields[:4] != (crc, packed_size, size, nlen):
            raise ArchiveError(f"local and central metadata disagree for {name!r}")
        if raw_name != data[local + 30:local + 30 + nlen]:
            raise ArchiveError(f"local and central names disagree for {name!r}")
        payload = local + 30 + nlen + local_fields[4]
        if payload + packed_size > central or packed_size == 0:
            raise ArchiveError(f"invalid payload range for {name!r}")

        expanded_total += size
        if size > MAX_STREAM or expanded_total > MAX_EXPANDED:
            raise ArchiveError("expanded archive exceeds limits")
        body = _inflate(data[payload:payload + packed_size], size, crc, name)
        streams[name] = Stream(name, local, payload, cursor, crc, packed_size, size, body)
        cursor = next_cursor

    ordered = sorted(streams.values(), key=lambda stream: stream.local)
    if any(left.end > right.local for left, right in itertools.pairwise(ordered)):
        raise ArchiveError("overlapping local entries")
    return Archive(data, central, cursor, footer, streams)


def parse_archive(data):
    if not 8 <= len(data) <= MAX_FILE:
        raise ArchiveError("invalid file size or file exceeds limits")
    candidates = []
    last_error = None
    for central, footer, count in _directory_positions(data):
        try:
            candidates.append(_validate_directory(data, central, footer, count))
        except ArchiveError as exc:
            last_error = exc
        if len(candidates) > 1:
            raise ArchiveError("multiple valid central directories")
    if not candidates:
        raise ArchiveError(f"no valid supported modern directory ({last_error})")
    return candidates[0]


def read_archive(path):
    with path.open("rb") as file:
        return parse_archive(file.read(MAX_FILE + 1))


def diff_archives(before, after):
    names = sorted(before.streams.keys() | after.streams.keys())
    result = {"before": before.summary(), "after": after.summary(), "differences": {}}
    for name in names:
        old = before.streams.get(name)
        new = after.streams.get(name)
        if old is None:
            status = "added"
        elif new is None:
            status = "removed"
        elif old.expanded != new.expanded:
            status = "changed"
        else:
            continue
        result["differences"][name] = {
            "status": status,
            "before_size": old.size if old else None,
            "after_size": new.size if new else None,
        }
    return result


def _deflate(body, level, memory):
    encoder = zlib.compressobj(level, zlib.DEFLATED, -15, memory)
    return encoder.compress(body) + encoder.flush()


def _pack(body, capacity):
    packed = _deflate(body, 9, 8)
    if capacity is None or len(packed) <= capacity:
        return packed
    for level, memory in itertools.product((9, 8, 6), (9, 7, 6)):
        packed = _deflate(body, level, memory)
        if len(packed) <= capacity:
            return packed
    raise ArchiveError(f"replacement will not fit the {capacity}-byte payload slot")


def rewrite_archive(archive, replacements, *, relocate=False):
    """Encode named expanded streams and preserve all other stream bytes.

    The fixed-offset form keeps every index pointer. Shorter packed payloads
    are padded to the old footprint. In relocating mode longer payloads can
    grow, retaining opaque gaps and repairing established index pointers.
    """
    missing = replacements.keys() - archive.streams.keys()
    if missing:
        raise ArchiveError(f"streams absent from base: {', '.join(sorted(missing))}")
    if (any(len(body) > MAX_STREAM for body in replacements.values())
            or sum(len(replacements.get(name, stream.expanded))
                   for name, stream in archive.streams.items()) > MAX_EXPANDED):
        raise ArchiveError("replacement exceeds expanded archive limits")

    data = archive.data
    result = bytearray()
    cursor = 0
    metadata = {}
    for stream in sorted(archive.streams.values(), key=lambda entry: entry.local):
        result.extend(data[cursor:stream.local])
        new_local = len(result)
        header = bytearray(data[stream.local:stream.payload])
        if stream.name in replacements:
            body = replacements[stream.name]
            packed = _pack(body, None if relocate else stream.packed_size)
            fields = zlib.crc32(body), len(packed), len(body)
            struct.pack_into("<III", header, 14, *fields)
        else:
            packed = data[stream.payload:stream.end]
            fields = stream.crc, stream.packed_size, stream.size
        metadata[stream.name] = new_local, fields
        result.extend(header)
        result.extend(packed.ljust(stream.packed_size, b"\0"))
        cursor = stream.end

    result.extend(data[cursor:archive.central])
    new_central = len(result)
    directory = bytearray(data[archive.central:archive.footer])
    for stream in archive.streams.values():
        pos = stream.central - archive.central
        local, fields = metadata[stream.name]
        struct.pack_into("<III", directory, pos + 16, *fields)
        struct.pack_into("<I", directory, pos + 42, local - OFFSET_BIAS)
    result.extend(directory)
    footer = bytearray(data[archive.footer:])
    struct.pack_into("<I", footer, 16, new_central - OFFSET_BIAS)
    result.extend(footer)

    encoded = bytes(result)
    checked = parse_archive(encoded)
    if checked.streams.keys() != archive.streams.keys():
        raise ArchiveError("repacked stream inventory changed")
    for name, stream in checked.streams.items():
        if stream.expanded != replacements.get(name, archive.streams[name].expanded):
            raise ArchiveError(f"repacked payload mismatch for {name!r}")
    return encoded


def replay_transition(before, donor, *, relocate=False):
    """Replay changed native payloads from an already saved oracle document."""
    if before.streams.keys() != donor.streams.keys():
        raise ArchiveError("donor must have the same indexed stream inventory")
    replacements = {
        name: stream.expanded for name, stream in donor.streams.items()
        if stream.expanded != before.streams[name].expanded
    }
    result = rewrite_archive(before, replacements, relocate=relocate)
    written = parse_archive(result)
    if any(s.expanded != donor.streams[name].expanded
           for name, s in written.streams.items()):
        raise ArchiveError("replay did not reproduce the donor's expanded streams")
    report = {
        "mode": "oracle-payload replay, not native feature synthesis",
        "base_sha256": sha256(before.data).hexdigest(),
        "donor_sha256": sha256(donor.data).hexdigest(),
        "output_sha256": sha256(result).hexdigest(),
        "output_size": len(result),
        "oracle_payloads": sorted(replacements),
        "base_payloads": sorted(before.streams.keys() - replacements.keys()),
        "base_index_start": before.central,
        "written_index_start": written.central,
        "relocated_stream_count": sum(
            s.local != before.streams[name].local for name, s in written.streams.items()
        ),
    }
    return result, report


def main():
    parser = ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    inspect = actions.add_parser("inspect")
    inspect.add_argument("source", type=Path)
    diff = actions.add_parser("diff")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    rewrite = actions.add_parser("rewrite")
    rewrite.add_argument("source", type=Path)
    rewrite.add_argument("destination", type=Path)
    rewrite.add_argument("--stream", action="append", required=True)
    rewrite.add_argument("--donor", type=Path)
    rewrite.add_argument("--relocate", action="store_true")
    replay = actions.add_parser("replay")
    replay.add_argument("before", type=Path)
    replay.add_argument("donor", type=Path)
    replay.add_argument("destination", type=Path)
    replay.add_argument("--relocate", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "inspect":
            print(json.dumps(read_archive(args.source).summary(), indent=2))
        elif args.action == "diff":
            print(json.dumps(diff_archives(read_archive(args.before),
                                           read_archive(args.after)), indent=2))
        elif args.action == "replay":
            result, report = replay_transition(read_archive(args.before),
                                               read_archive(args.donor),
                                               relocate=args.relocate)
            with args.destination.open("xb") as file:
                file.write(result)
            print(json.dumps(report, indent=2))
        else:
            archive = read_archive(args.source)
            donor = read_archive(args.donor) if args.donor else archive
            replacements = {name: donor.streams[name].expanded for name in args.stream}
            result = rewrite_archive(archive, replacements, relocate=args.relocate)
            with args.destination.open("xb") as file:
                file.write(result)
            print(f"{args.destination}: verified all {len(archive.streams)} streams, "
                  f"re-encoded {len(replacements)}, {len(result)} bytes")
    except (ArchiveError, KeyError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

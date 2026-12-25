# SPDX-License-Identifier: LGPL-2.1-or-later
"""Conservative native dress-up reference decoding.

The compact vector layouts are ported from cadmpeg's Apache-2.0
``resolved_features/selections.rs`` and ``brep/feature_source.rs`` readers.
cadmpeg's DI-25/DI-26 open items record the unresolved join from a generated
feature-local edge path to a Parasolid edge. This module therefore retains the
native paths under ``references`` and emits ``edges`` or ``faces`` only when a
geometry join is proven. No such join is currently implemented.

No final-solid matching, coordinate fitting, or oracle data is used.
"""

from __future__ import annotations

import re
import struct

from .archive import read_classes
from .container import find_stream
from .face_names import close_names, read_names
from .model import NameRecord, error as diagnostic

__all__ = ["read_dressup_references"]

_MARKER = bytes.fromhex("7dc39425ad49b2547dc39425ad49b254")
_CLASS = {
    "Fillet_c": "fillet",
    "VarFillet_c": "fillet",
    "Chamfer_c": "chamfer",
    "moShell_c": "shell",
    "moDraft_c": "draft",
}
_LABEL = re.compile(r"^(Fillet|Chamfer|Shell|Draft)\d+$")
_DIMENSION = re.compile(r"D\d+")
_GAPS = (0, 2, 4, 6, 8, 10, 12)
_MAX_REFERENCES = 64
_SURFACE_ID = b"\xff\xff\x01\x00\x10\x00moSurfaceIdRep_c"


def _u16(payload: bytes, offset: int) -> int | None:
    if offset < 0 or offset + 2 > len(payload):
        return None
    return struct.unpack_from("<H", payload, offset)[0]


def _u32(payload: bytes, offset: int) -> int | None:
    if offset < 0 or offset + 4 > len(payload):
        return None
    return struct.unpack_from("<I", payload, offset)[0]


def _token(value: int | None) -> bool:
    return value is not None and bool(value & 0x8000) and value != 0xFFFF


def _component(payload: bytes, offset: int, width: int = 20) -> dict | None:
    if width not in (16, 20, 24) or offset < 0 or offset + width > len(payload):
        return None
    instance = _u16(payload, offset)
    if not _token(instance) or payload[offset + 2:offset + 4] != b"\x00\x00":
        return None
    signature = payload[offset + 4:offset + 16]
    if len(signature) != 12 or signature[:2] == b"\x00\x00":
        return None
    if width == 24 and payload[offset + 16:offset + 20] != b"\x00" * 4:
        return None
    local_id = None if width == 16 else _u32(payload, offset + width - 4)
    if width != 16 and local_id is None:
        return None
    return {
        "instance": instance,
        "signature": signature.hex(),
        "source": struct.unpack_from("<I", signature, 4)[0],
        "identity": struct.unpack_from("<I", signature, 8)[0],
        "local_id": local_id,
    }


def _separator(payload: bytes, cursor: int, gap: int) -> bool:
    cell = payload[cursor:cursor + gap]
    if len(cell) != gap:
        return False
    if gap == 0:
        return True
    if gap == 2:
        return cell == b"\x00\x00"
    if gap == 4:
        if cell in (b"\x00" * 4, b"\xff" * 4):
            return True
        token = _u16(cell, 0)
        return (
            _token(token) and cell[2:] == b"\x01\x00"
            or token not in (None, 0, 0xFFFF) and cell[2:] == b"\x00\x00"
        )
    if gap == 6:
        return _u16(cell, 0) != 0xFFFF and cell[2:] == b"\x00" * 4
    if gap == 8:
        first, second = struct.unpack("<II", cell)
        return (
            first == 0 and second == 0
            or first == 0xFFFFFFFF and second <= 1
            or first == 0 and second != 0xFFFFFFFF
            or second == 0 and first not in (0, 0xFFFFFFFF)
        )
    if gap == 10:
        return cell == b"\xff" * 4 + b"\x00" * 6
    if gap == 12:
        return cell == b"\x00" * 12
    return False


def _layout_path(
    payload: bytes, cursor: int, count: int, width: int
) -> tuple[list[dict], int] | None:
    if not 1 <= count <= _MAX_REFERENCES:
        return None
    components = []
    for index in range(count):
        component = _component(payload, cursor, width)
        if component is None:
            return None
        components.append(component)
        cursor += width
        if index + 1 == count:
            continue
        gap = next(
            (
                size for size in _GAPS
                if _separator(payload, cursor, size)
                and _component(payload, cursor + size, width) is not None
            ),
            None,
        )
        if gap is None:
            return None
        cursor += gap
    return components, cursor


def _sparse_path(
    payload: bytes, cursor: int, count: int
) -> tuple[list[dict], int] | None:
    failed: set[tuple[int, int]] = set()

    def parse(at: int, remaining: int) -> tuple[list[dict], int] | None:
        state = (at, remaining)
        if state in failed:
            return None
        failed.add(state)
        for width in (20, 16):
            component = _component(payload, at, width)
            if component is None:
                continue
            end = at + width
            if remaining == 1:
                return [component], end
            for gap in _GAPS:
                if not _separator(payload, end, gap):
                    continue
                tail = parse(end + gap, remaining - 1)
                if tail is not None:
                    components, path_end = tail
                    return [component, *components], path_end
        return None

    if not 1 <= count <= _MAX_REFERENCES:
        return None
    return parse(cursor, count)


def _terminal_source(payload: bytes, end: int) -> int | None:
    trailer = payload[end:end + 36]
    if len(trailer) != 36:
        return None
    if (
        trailer[:8] != b"\x01\x00\x00\x00\x00\x00\x00\x00"
        or trailer[8:12] != b"\x4a\x80\x00\x00"
        or trailer[12:14] == b"\x00\x00"
        or trailer[14:16] != b"\x37\x00"
        or trailer[20:24] == b"\x00" * 4
        or trailer[24:] != b"\x00" * 12
    ):
        return None
    source = struct.unpack_from("<I", trailer, 16)[0]
    return source or None


def _terminal_null(payload: bytes, offset: int) -> bool:
    return any(
        payload[offset:offset + size] == b"\x00" * size
        and payload[offset + size:offset + size + 3] == b"\xff\xfe\xff"
        for size in (16, 17, 18)
    )


def _reference_list(payload: bytes, marker: int) -> list[list[dict]] | None:
    count = _u32(payload, marker - 12)
    signature_prefix = payload[marker + 22:marker + 26]
    if (
        count is None or not 1 <= count <= _MAX_REFERENCES
        or len(signature_prefix) != 4
        or not _token(_u16(signature_prefix, 0))
        or _u16(signature_prefix, 2) == 0
    ):
        return None

    def hop(offset: int) -> dict | None:
        component = _component(payload, offset, 16)
        if component is None or bytes.fromhex(component["signature"])[:4] != signature_prefix:
            return None
        if component["source"] == 0 or component["identity"] == 0:
            return None
        return component

    cursor = marker + 18
    references = []
    framed = False
    for index in range(count):
        reference = []
        while True:
            component = hop(cursor)
            if component is None:
                break
            reference.append(component)
            cursor += 16
        if not reference:
            if index + 1 == count and _terminal_null(payload, cursor) and references:
                return references
            return None
        framed |= len(reference) > 1
        local_id = _u32(payload, cursor)
        if local_id is None:
            return None
        reference[-1]["local_id"] = local_id
        cursor += 4
        if payload[cursor:cursor + 4] == b"\xff" * 4:
            cursor += 4
            framed = True
        references.append(reference)
        if index + 2 == count and _terminal_null(payload, cursor):
            return references
        if index + 1 == count:
            continue
        gap = next(
            (
                size for size in range(11)
                if payload[cursor:cursor + size] == b"\x00" * size
                and hop(cursor + size) is not None
            ),
            None,
        )
        if gap is None:
            return None
        cursor += gap
    return references if framed else None


def _edge_vector(payload: bytes, marker: int) -> dict | None:
    count = _u32(payload, marker - 12)
    if (
        count is None or not 1 <= count <= _MAX_REFERENCES
        or payload[marker:marker + 16] != _MARKER
        or payload[marker - 7:marker - 4] != b"\x02\x00\x00"
        or payload[marker + 16:marker + 18] != b"\x00\x00"
    ):
        return None
    references = _reference_list(payload, marker)
    if references is not None:
        return {"offset": marker, "paths": references, "terminal_source": None}

    candidates: list[tuple[list[dict], int, int | None]] = []

    def add(path: tuple[list[dict], int] | None, source: int | None) -> None:
        if path is None:
            return
        components, end = path
        candidate = (components, end, source)
        if candidate not in candidates:
            candidates.append(candidate)

    if count > 1:
        terminal_paths = []
        for width in (24, 20):
            path = _layout_path(payload, marker + 18, count - 1, width)
            if path is not None:
                terminal_paths.append(path)
        path = _sparse_path(payload, marker + 18, count - 1)
        if path is not None:
            terminal_paths.append(path)
        for path in terminal_paths:
            source = _terminal_source(payload, path[1])
            if source is not None:
                add(path, source)

    full_paths = []
    for width in (24, 20):
        path = _layout_path(payload, marker + 18, count, width)
        if path is not None:
            full_paths.append(path)
    path = _sparse_path(payload, marker + 18, count)
    if path is not None:
        full_paths.append(path)
    for path in full_paths:
        components, _ = path
        if any(
            source is not None and end < path[1]
            and components[:len(prefix)] == prefix
            for prefix, end, source in candidates
        ):
            continue
        add(path, None)
    if len(candidates) != 1:
        return None
    components, _, source = candidates[0]
    return {"offset": marker, "paths": [components], "terminal_source": source}


def _named(payload: bytes, marker: int, reference: dict | None) -> dict | None:
    """The reference with the full names of its faces (face_names.py) under "names" when they can be read; from them
    alone when its framing is not one that _edge_vector knows."""
    count = _u32(payload, marker - 12)
    if (count is None or not 1 <= count <= _MAX_REFERENCES or payload[marker - 7:marker - 4] != b"\x02\x00\x00"
            or payload[marker + 16:marker + 18] != b"\x00\x00"):
        return reference
    names = read_names(payload, marker, count)
    if names is None:
        return reference
    if reference is None:
        paths = [[{"instance": kind, "signature": "", "source": source, "identity": stamp, "local_id": None}
                  for kind, (source, stamp) in zip(name["classes"], name["hops"])] for name in names]
        for path, name in zip(paths, names):
            path[-1]["local_id"] = name["numbers"][0]
        reference = {"offset": marker, "paths": paths, "terminal_source": None}
    return {**reference, "names": names}


def _rounded_edges(payload: bytes, start: int, end: int, fillet: int) -> list[dict]:
    """The edges of a Fillet from the list behind its size, for one whose picks can't be read: older files keep the faces
    of a pick as numbers of earlier objects, and a picked face doesn't name its edges at all. The list has a
    reference to each round face the Fillet made, and behind it one to the edge that was there. [] unless every round face
    has its edge."""
    found, at = {}, payload.find(_MARKER, start, end)
    while at >= 0:
        after = payload.find(_MARKER, at + 1, end)
        if payload[at - 7:at - 4] == b"\x03\x00\x00":
            face = read_names(payload, at, 1)
            if face and len(face[0]["hops"]) == 1 and face[0]["hops"][0][0] == fillet:
                edge = _named(payload, after, None) if after >= 0 else None
                if edge is None or face[0]["numbers"][0] in found:
                    return []
                found[face[0]["numbers"][0]] = edge
        at = after
    return [found[number] for number in sorted(found)]


def _resolved_features(streams: dict[str, bytes]) -> tuple[str, bytes] | None:
    manifest = find_stream(streams, "Features") or b""
    active = re.search(rb"\bswConfigurationId=[\"'](\d+)[\"']", manifest[:65536])
    active_id = int(active.group(1)) if active is not None else 0
    candidates = []
    for name, payload in streams.items():
        normalized = name.replace("\\", "/")
        if not normalized.endswith("ResolvedFeatures"):
            continue
        config = re.search(r"Config-(\d+)-ResolvedFeatures$", normalized)
        rank = 0 if config is not None and int(config.group(1)) == active_id else 1
        candidates.append((rank, name, payload))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, name, payload = candidates[0]
    return name, payload


def _kind(name: NameRecord, declared: dict[int, str]) -> str | None:
    if name.offset in declared:
        return declared[name.offset]
    match = _LABEL.fullmatch(name.value)
    return match.group(1).lower() if match is not None else None


def _source_owners(names: list[NameRecord]) -> dict[int, NameRecord | None]:
    owners: dict[int, NameRecord | None] = {}
    for name in names:
        if name.object_id is None:
            continue
        if name.object_id in owners:
            owners[name.object_id] = None
        else:
            owners[name.object_id] = name
    return owners


def _owner_offset(
    reference: dict, owners: dict[int, NameRecord | None], consumer: NameRecord
) -> int | None:
    explicit = reference["terminal_source"]
    components = [component for path in reference["paths"] for component in path]
    sources = [explicit] if explicit is not None else [
        component["source"] for component in reversed(components)
    ]
    for source in sources:
        owner = owners.get(source)
        if owner is None:
            if explicit is not None:
                return None
            continue
        if consumer.object_id is not None and source >= consumer.object_id:
            return None
        return owner.offset
    return None


def _producer_offsets(
    reference: dict, owners: dict[int, NameRecord | None], consumer: NameRecord
) -> list[int]:
    result = []
    for path in reference["paths"]:
        for component in path:
            owner = owners.get(component["source"])
            if owner is None or owner.offset in result:
                continue
            if consumer.object_id is not None and component["source"] >= consumer.object_id:
                continue
            result.append(owner.offset)
    return result


def _chamfer_end_cap(payload, marker, end, consumer, owners, classes):
    """Recognize the older paired end-face selector of a blind circular boss."""
    if (marker + 66 > end or payload[marker - 62:marker - 40] != _SURFACE_ID
            or payload[marker - 12:marker] != b"\x04\x00\x00\x00\x00\x02\x00\x00" + bytes(4)):
        return None
    family = _u16(payload, marker + 24)
    source = _u32(payload, marker + 26)
    epoch = _u32(payload, marker + 30)
    if (family != _u16(payload, marker - 36)
            or consumer.object_id != _u32(payload, marker - 34)
            or source in (0, None) or epoch in (0, None)
            or consumer.object_id is None or source >= consumer.object_id):
        return None
    first = struct.unpack_from("<5H4I", payload, marker + 16)
    second = struct.unpack_from("<4H4I", payload, marker + 42)
    first_alias, second_alias = first[1], second[0]
    if ((first_alias, second_alias) not in ((0x8035, 0x803E), (0x804E, 0x8035))
            or first != (0, first_alias, 0x02E6, 0x8037, family, source, epoch, 1, 0xFFFFFFFF)
            or second != (second_alias, 0x02E6, 0x8037, family, source, epoch, 1, 0x032A032A)):
        return None
    owner = owners.get(source)
    if owner is None or owner.offset >= consumer.offset or classes.get(owner.offset) != "moBoss_c":
        return None
    return {"name": owner.value, "offset": marker, "source_id": source}


def read_dressup_references(
    streams: dict[str, bytes], names: list[NameRecord], errors: list[dict], *,
    resolved: tuple[str, bytes] | None = None, kinds: dict[str, str] | None = None,
) -> dict[int, dict[str, object]]:
    """Decode native dress-up reference vectors by consuming feature offset.

    Each returned value contains ``kind`` and native ``references``. A reference
    retains every ordered component path, its optional explicit terminal source,
    unique producer offsets, and its generated-result owner offset when proven.
    Geometry fields are withheld while the persistent edge/face join is unknown.
    Malformed and ambiguous candidates stay absent and append diagnostics.
    ``kinds``: the kind of each feature in the feature history by its name. The
    stream itself only gives the class of the first Fillet and Chamfer; the others
    are known by their English standard names, so not one that was renamed or that
    comes from a SOLIDWORKS in another language (Zaokr\u0105glenie3).
    """

    if resolved is None:
        resolved = _resolved_features(streams)
    if resolved is None:
        return {}
    stream_name, payload = resolved
    classes = {offset + 6 + len(name): name for offset, name in read_classes(payload)}
    declared = {offset: _CLASS[name] for offset, name in classes.items() if name in _CLASS}
    owners = _source_owners(names)
    ordered = sorted(names, key=lambda name: name.offset)
    result: dict[int, dict[str, object]] = {}
    for index, name in enumerate(ordered):
        kind = _kind(name, declared) or (kinds or {}).get(name.value if name.object_id is not None else None)
        if kind is None:
            continue
        end = ordered[index + 1].offset if index + 1 < len(ordered) else len(payload)
        if name.offset < 0 or end <= name.offset or end > len(payload):
            errors.append(diagnostic(name.value, "invalid native dress-up object interval"))
            continue
        references = []
        end_caps = []
        rejected = 0
        cursor = name.offset + 12
        while kind in ("fillet", "chamfer") and cursor < end:
            marker = payload.find(_MARKER, cursor, end)
            if marker < 0:
                break
            if kind == "chamfer":
                end_cap = _chamfer_end_cap(payload, marker, end, name, owners, classes)
                if end_cap is not None:
                    end_caps.append(end_cap)
                    cursor = marker + len(_MARKER)
                    continue
            reference = _named(payload, marker, _edge_vector(payload, marker))
            if reference is None:
                if payload[marker - 7:marker - 4] == b"\x02\x00\x00":
                    rejected += 1
            else:
                reference["owner_offset"] = _owner_offset(reference, owners, name)
                reference["producer_offsets"] = _producer_offsets(reference, owners, name)
                references.append(reference)
            cursor = marker + 1
        if kind == "fillet" and (rejected or not references) and name.object_id is not None:
            behind = next((other.offset for other in ordered[index + 1:] if not _DIMENSION.fullmatch(other.value)), len(payload))
            rounded = _rounded_edges(payload, end, behind, name.object_id)
            if rounded:
                references, rejected = rounded, 0
                for reference in references:
                    reference["owner_offset"] = _owner_offset(reference, owners, name)
                    reference["producer_offsets"] = _producer_offsets(reference, owners, name)
        value: dict[str, object] = {"kind": kind, "references": references}
        if len(end_caps) == 1 and not references and not rejected:
            value["end_cap_owner"] = end_caps[0]
        result[name.offset] = value
        if rejected:
            errors.append(diagnostic(
                name.value,
                f"{rejected} compact reference vector(s) have unsupported or ambiguous framing",
            ))
        if kind in ("shell", "draft"):
            errors.append(diagnostic(
                name.value,
                "removed-face samples withheld: native face-to-Parasolid identity join is unproven",
            ))
        elif references:
            errors.append(diagnostic(
                name.value,
                f"{len(references)} native edge reference vector(s) decoded; "
                "model-space samples withheld: persistent edge-to-Parasolid join is unproven",
            ))
        elif rejected:
            errors.append(diagnostic(
                stream_name,
                f"{name.value}: no native edge reference vectors decoded; no samples emitted",
            ))
    close_names([reference["names"] for value in result.values() for reference in value["references"]
                 if "names" in reference])
    return result

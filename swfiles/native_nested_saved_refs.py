# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bind the measured native resaves of a renamed nested assembly to local parts."""

from hashlib import sha256
from math import cos, radians, sin
from pathlib import Path, PureWindowsPath
from struct import error as StructError
from xml.etree.ElementTree import ParseError

from . import native_mates as mates
from . import native_nested_copy_refs as copy
from . import native_nested_records as records


CARRIER = "BenchCarrier.SLDASM"
CHILD = "Child Mate Fixture Long.SLDASM"
FIXED = "Datum.SLDPRT"
MOVING = "Actuated cylinder test.SLDPRT"
OWNERS = {leaf.casefold(): leaf for leaf in (CARRIER, CHILD)}
NATIVE_MATE_IDS = {"FreeWorks-Right-Plane-Coincident": 26, "FreeWorks-Front-Plane-Angle": 28}
FIRST_RIGHT_BINDING = "c37b306f26e3e4a01aaeca2b53eaf911950f884caa978be5b663612f6f0d25e8"
OLDER_FIXED = f"{PureWindowsPath(copy.FIXED).stem}-1@{PureWindowsPath(copy.INNER).stem}"


class SavedLayout(copy.CopyLayout):
    supports_copy_save = False


def _known_alias(leaf):
    return PureWindowsPath(leaf).stem + "-1"


def _paths(files, expected):
    roster = tuple(copy._path(node.attrib["swPath"]) for node in files.values())
    paths = {path.name: path for path in roster}
    copy.require(len(files) == len(expected) and paths.keys() == set(expected)
                 and len({path.parent for path in paths.values()}) == 1,
                 "The native saved assembly paths disagree with the measured sibling roster")
    return paths


def _assembly(streams, owner, expected):
    copy.require(copy.REPLACE not in streams and copy._owner(streams[records.XML_ASSEMBLY]) == (owner, "ASSEMBLY"),
                 "The native saved assembly has the wrong physical owner")
    top, models, files = records._index(streams, records.XML_ASSEMBLY, "ASSEMBLY", owner)
    direct = records._children(top, models, files)
    rows = tuple(row for row, _ in direct)
    copy.require(tuple(row.leaf for row in rows) == expected
                 and tuple(row.kind for row in rows) == tuple("ASSEMBLY" if leaf == CHILD else "PART" for leaf in expected)
                 and tuple(row.alias for row in rows) == tuple(map(_known_alias, expected))
                 and tuple(row.identifier for row in rows) == (24, 25)
                 and records.matches(rows[0].pose, records.IDENTITY),
                 "The native saved assembly lost its grounded and moving occurrence bindings")
    inlined = tuple(row for row, _ in records._children(direct[1][1], models, files)) if owner == CARRIER else ()
    if owner == CARRIER:
        copy.require(len(streams[mates.MATES_STREAM]) == 6 and streams[mates.MATES_STREAM][4:] == bytes(2),
                     "The saved carrier contains unexpected native mates")
    roster = (owner, *expected, *((MOVING,) if owner == CARRIER else ()))
    paths = _paths(files, roster)
    copy.require(len(models) == len(paths), "The saved assembly contains an unexpected model roster")
    absolute = tuple(paths[leaf] for leaf in (*expected, owner))
    relative = (*map(PureWindowsPath, expected), paths[owner])
    headers = tuple(copy._model_header_paths(streams[field], allow_relative_dependencies=True)
                    for field in (records.HEADER, copy.HEADER_COPY))
    copy.require(headers[0] == headers[1] and headers[0] in (absolute, relative),
                 "The saved assembly header and XML dependency paths disagree")
    records._check_assembly(streams, rows)
    return rows, inlined, paths, headers[0] == relative


def _wide(value):
    data = value.encode("utf-16-le")
    return copy.PREFIX + bytes((len(data) // 2,)) + data


def _saved_mates(payload, child_rows):
    fixed, moving = (row.alias for row in child_rows)
    title = PureWindowsPath(CHILD).stem
    expected = [[plane, alias, title] for plane in ("Right Plane", "Front Plane") for alias in (fixed, moving)]
    found = mates._references(payload)
    names = [row for row in copy.read_names(payload) if row.object_id is not None]
    identities = {row.value: row.object_id for row in names}
    copy.require(len(names) == 2 and identities == NATIVE_MATE_IDS, "The native saved child lost its mate feature identities")
    if found != expected:
        prior_fixed, old_owner = OLDER_FIXED.split("@")
        mixed = [["Right Plane", prior_fixed, old_owner], *expected[1:]]
        copy.require(found == mixed and sha256(payload[274:1402]).hexdigest() == FIRST_RIGHT_BINDING,
                     "The saved child's retired Right Plane label lacks its original typed datum binding")
        first, first_end = copy._wide(payload, 363)
        second, second_end = copy._wide(payload, 511)
        copy.require(first == OLDER_FIXED and second == f"Right Plane@{OLDER_FIXED}",
                     "Unexpected saved datum reference token framing")
        now = f"{fixed}@{title}"
        # Only the two retired text tokens are normalized for the existing
        # typed mate reader. The source archive bytes are never changed.
        payload = (payload[:363] + _wide(now) + payload[first_end:511]
                   + _wide(f"Right Plane@{now}") + payload[second_end:])

    result = mates.decode_plane_mates(payload)
    copy.require(result is not None and tuple((row.kind, row.plane, row.components) for row in result)
                 == (("Coincident", "Right Plane", (fixed, moving)), ("Angle", "Front Plane", (fixed, moving))),
                 "The saved child has unexpected mate roles or angle carriers")
    theta = result[1].value_si
    c, s = cos(theta), sin(theta)
    expected_pose = (1, 0, 0, 0, 0, c, s, 0, 0, -s, c, 0, 0, 0, .025, 1)
    copy.require(radians(30) <= theta <= radians(45) and records.matches(child_rows[1].pose, expected_pose),
                 "The saved driving angle and linked moving part placement disagree")
    return tuple(result), identities


def _parts(folder, rows, expected_paths, pins):
    result = []
    for row in rows:
        local = copy._adjacent(folder, row.leaf)
        copy.require(not any(local.samefile(other) for other in pins), "Duplicate physical saved assembly dependency")
        streams, pin = records._archive(local)
        identity = copy._owner(streams[records.XML_PART])
        if row.leaf == FIXED:
            copy.require((identity[0], pin) == copy.FIXED_ORIGIN and identity[1] == "PART",
                         "The saved fixed part's logical source identity disagrees")
        else:
            top, _models, files = records._index(streams, records.XML_PART, "PART", local.name)
            declared = copy._path(files[top.attrib["swFileRef"]].attrib["swPath"])
            copy.require(identity == (row.leaf, "PART") and declared == expected_paths[row.leaf],
                         "The saved moving part's logical source identity disagrees")
        names = {item.value: item.object_id for item in copy.read_names(streams[records.HISTORY])}
        copy.require((names.get("Sketch1"), names.get("Boss-Extrude1")) == (26, 33),
                     "The saved part lost the original sketch or Pad identity")
        r, depth = records._part_dimensions(local, streams)
        records._radius_binding(r, (row,))
        copy.require(records.matches((row.bounds[2], row.bounds[5]), (0., depth / 1000.), 1e-10),
                     "The saved part Pad depth differs from its assembly bounds")
        pins[local] = pin
        result.append(copy.BoundOccurrence(row, local))
    return tuple(result)


def discover_saved(path):
    """Read the native-resaved named cohort. Refuse invalid siblings without fallback."""
    path = Path(path).resolve()
    owner = OWNERS.get(path.name.casefold())
    if owner is None:
        return None
    try:
        root, digest = records._archive(path)
        if copy.REPLACE in root:
            return None
        index = root.get(records.XML_ASSEMBLY, b"")
        if not any(leaf.encode("utf-8") in index for leaf in (FIXED, MOVING)):
            return None
        pins = {path: digest}
        if owner == CHILD:
            rows, _, paths, _ = _assembly(root, CHILD, (FIXED, MOVING))
            decoded, identities = _saved_mates(root[mates.MATES_STREAM], rows)
            return SavedLayout(path, CHILD, _parts(path.parent, rows, paths, pins), decoded, identities, pins)

        rows, inlined, root_paths, root_relative = _assembly(root, CARRIER, (FIXED, CHILD))
        fixed, child = rows
        inner_path = copy._adjacent(path.parent, child.leaf)
        copy.require(not inner_path.samefile(path), "The native saved assembly resolves itself as its child")
        inner, pins[inner_path] = records._archive(inner_path)
        child_rows, _, paths, child_relative = _assembly(inner, CHILD, (FIXED, MOVING))
        copy.require(root_relative == child_relative and inlined == child_rows
                     and all(records.matches(a.bounds, b.bounds) for a, b in zip(inlined, child_rows))
                     and records.matches(fixed.bounds, child_rows[0].bounds)
                     and all(stored == root_paths[leaf] for leaf, stored in paths.items()),
                     "The native saved carrier and child disagree on linked identities, bounds or paths")
        decoded, identities = _saved_mates(inner[mates.MATES_STREAM], child_rows)
        bound = _parts(path.parent, child_rows, paths, pins)
        children = copy.BoundOccurrence(fixed, bound[0].physical), copy.BoundOccurrence(child, inner_path, bound)
        return SavedLayout(path, CARRIER, children, decoded, identities, pins, child.alias)
    except (KeyError, IndexError, OSError, ParseError, StructError) as error:
        raise ValueError(f"Incomplete or malformed native saved nested assembly {path.name}") from error

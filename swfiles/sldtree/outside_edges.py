# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sketches that SOLIDWORKS ties to edges outside them.

A line or an arc of a sketch that only refers to something else (Convert Entities of a model edge or of
another sketch) is a record without curve fields of its own. Such a record counts when it holds what only a
reference holds: a face or edge identity, a stored copy of the curve, or the name of its source.
``sketch["outside_edges"]`` gets their number.

A reference to a model edge names it the way a Fillet names a picked edge: four faces {source feature, stamp,
local id} (the two that meet in it, then one at each end), after the header 1, 0, 4, 512, two namespace ids and
a zero word. ``sketch["edge_refs"]`` gets those, each with the copy of the curve the record keeps, when it does
(swfiles/edge_ties.py ties them).
"""
from collections import Counter, defaultdict
import re
import struct

from . import converted_curves as cc
from . import stored_relations as sr
from .named_faces import _classes, annotate_named_faces
from .selections import _component, _separator

_IDENTITY = struct.pack("<4I", 1, 0, 4, 512)
_SOURCE = re.compile(rb"(?:[\x20-\x7e]\x00)+@\x00(?:[\x20-\x7e]\x00)+")


def _faces(raw):
    """The four faces that the record's edge identity names, or None when it is not laid out like that."""
    at = raw.find(_IDENTITY)
    if at < 0:
        return None
    at += 38
    found = []
    while True:
        item = _component(raw, at, 20)
        if item is None:
            break
        found.append((item["source"], item["identity"], item["local_id"], item["instance"]))
        at += 20
        gap = next((g for g in (0, 2, 4, 6, 8, 10, 12)
                    if _separator(raw, at, g) and _component(raw, at + g, 20) is not None), None)
        if gap is None:
            break
        at += gap
    return found if len(found) == 4 else None


# swConstraintType_e: tangent, parallel, coincident, concentric, at middle, collinear, coradial, on edge (a converted
# entity)
_KEPT = {6, 7, 9, 10, 12, 27, 28, 32}


def _drawn(payload, key, tags, roster, lines, arcs, ends):
    """What the relation's other entity is: ("point", [x, y]), ("line", [[x, y], [x, y]]) or ("arc", [points]) with
    the points that end on the curve (and its centre among them). None when the record list does not say."""
    tag, handle = key
    kind = tags.get(tag)
    if kind is None:
        if handle < len(roster) and roster[handle] is not None:
            return "point", list(roster[handle][:2])
        return None
    pool = lines if kind == "line" else arcs
    if handle >= len(pool) or sr.lm._curve_fields(payload, pool[handle]) is None:
        return None
    points = [list(roster[i][:2]) for i in ends.get((kind, handle), []) if roster[i] is not None]
    if (kind == "line" and len(points) != 2) or not points:
        return None
    return kind, points


def annotate(tree, payload, names):
    if not payload:
        return 0
    total_relations = False
    votes = defaultdict(Counter)
    found = []
    for sketch, start, end in sr._regions(tree, names, payload, True):
        records = sr._sketch_records(payload, start, end)
        if records is None:
            continue
        sr._count_votes(payload, records, votes)
        found.append((sketch, records, start, end))
    tags = cc.class_tags(payload)
    handles = sr._curve_tags(votes)
    total = 0
    for sketch, (rows, roster, lines, arcs), start, end in found:
        offsets = sorted(set(rows.curves) | set(rows.points))
        count = 0
        outside = {}
        for kind, pool in (("line", lines), ("arc", arcs)):
            for handle, offset in enumerate(pool):
                if sr.lm._curve_fields(payload, offset) is not None:
                    continue
                stop = next((other for other in offsets if other > offset), end)
                raw = payload[offset:stop]
                copy = cc.converted_curve(payload, offset, stop, tags)
                if _IDENTITY in raw or _SOURCE.search(raw) or copy:
                    count += 1
                    faces = _faces(raw)
                    if faces:
                        outside[(kind, handle)] = {"kind": kind, "faces": faces, "copy": copy}
        if count:
            sketch["outside_edges"] = count
            total += count
        if not outside:
            continue
        ends = defaultdict(list)
        for position, offset in enumerate(rows.points):
            fields = sr.lm._record_fields(payload, offset)
            if fields is None:
                continue
            for tag, handle in sr._refs(payload, fields):
                if handles.get(tag):
                    ends[(handles[tag], handle)].append(position)
        relations = []
        for match in sr._HEADER.finditer(payload, start, end):
            number = match.group(1)[0]
            if number not in _KEPT:
                continue
            entities = sr._entities(payload, match.end(), match.group(2)[0])
            if not entities or len(entities) != 2 or not all(entities):
                continue
            keys = [(handles.get(tag, "point"), handle) for tag, handle in entities]
            mine = [i for i, key in enumerate(keys) if key in outside]
            if len(mine) != 1:
                continue
            other = _drawn(payload, entities[1 - mine[0]], handles, roster, lines, arcs, ends)
            if other:
                relations.append({"type": number, "drawn": other, "edge": outside[keys[mine[0]]]})
        if relations:
            sketch["edge_relations"] = relations
            total_relations = True
    if total_relations and not tree.get("named_faces"):
        # the table of which feature made which face is built for parts with Fillets; the ties need it too
        shim = {"features": tree["features"] + [{"name": None, "edge_paths": True}]}
        annotate_named_faces(shim, payload, names)
        if "named_faces" in shim:
            tree["named_faces"] = shim["named_faces"]
    if total_relations and tree.get("named_faces"):
        # the classes (end or side) that the references themselves give away
        told = tree["named_faces"]
        mine = {tuple(c) for f in tree["features"] for r in (f.get("sketch") or {}).get("edge_relations") or ()
                for c in r["edge"]["faces"] if c[0] in told["makers"]}
        told["classes"] = {**_classes(mine), **told["classes"]}
    return total

# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the first partial sweep from the measured full-turn crank knob."""

from functools import lru_cache
import json
from math import radians
from pathlib import Path
from struct import pack, pack_into, unpack_from

from . import native_ujoint_knob_geometry as scope
from .native_full_revolve_topology import attributes, value
from .native_ujoint_knob_full_sector import full_profile, partial_sector
from .sldtree.archive import read_classes


BODY_MATCH = 701
CONFIGURATION = "Contents/Config-23"
HISTORY = "Contents/Config-23-ResolvedFeatures"
UNCHANGED_OFFSETS = {
    (40, 0): 117, (40, 1): 2, (74, 2): 142, (74, 3): 137,
    (74, 4): 132, (74, 5): 127, (74, 6): 57, (74, 7): 152,
}
SCHEMA = "SCH_3501256_35102_13006"
SOURCE_LAYOUTS = {5512: (1000, "SCH_3501210_35102_13006"), 5554: (980, SCHEMA)}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _role_map(graph, sector):
    body = attributes(graph, 2)
    require(body["LAST_BODY_MODIFYING_FEATURE_ID"] == [[6]] and body["ATOM_ID_2001"] == [[101]]
            and bytes(body["SWIMPLICITBODYNAME_ID_U"][0]) == b"Base-Revolve"
            and body["BODY_MATCH"] == [[2118409]] and body["ENT_TIME_STAMP_2001"] == [[212]],
            "Unexpected original crank-knob body identity")
    faces = {}
    for identity, node in graph.nodes.items():
        if node.kind != 14:
            continue
        data = attributes(graph, identity)
        producer = data["FACE_ID_2001"][0]
        faces[producer[0], producer[4]] = data
    common_downstream, = {tuple(face["DOWNSTREAM_FACE_ID"][0]) for face in faces.values()}
    source_revision, = {face["SWEntUnchanged"][0][0] & 0xffff for face in faces.values()}
    last_face_revision = max(face["FACE_ID_2001"][1][0] for face in faces.values())
    require(source_revision == 926 and len(common_downstream) == 6 and last_face_revision == -110150,
            "Unexpected crank-knob face chronology")
    body_color = body.get("SDL/TYSA_COLOUR_2")
    face_colors = {tuple(face["SDL/TYSA_COLOUR"][0])
                   for face in faces.values() if "SDL/TYSA_COLOUR" in face}
    if body_color is None:
        fallback, = face_colors
        require(all("SDL/TYSA_COLOUR" in face for face in faces.values()), "Mixed crank-knob face appearances")
        body_color = [list(fallback)]
    bindings = {
        "Body": {
            **body,
            "ENT_TIME_STAMP_2001": [[body["ENT_TIME_STAMP_2001"][0][0] + 2]],
            "BODY_MATCH": [[BODY_MATCH]],
            "SDL/TYSA_DENSITY": body.get("SDL/TYSA_DENSITY", [[1.]]),
            "SDL/TYSA_TRANSLUCENCY_2": body.get("SDL/TYSA_TRANSLUCENCY_2", [[0.]]),
            "SDL/TYSA_COLOUR_2": body_color,
        },
    }
    for role, producer in sector.producers.items():
        face = faces.get(role, {})
        if role in (scope.START, scope.END):
            revision = last_face_revision + (2 if role == scope.START else 1)
        else:
            revision = face["FACE_ID_2001"][1][0] + 8
        bindings[role] = {
            **face,
            "FACE_ID_2001": [list(producer), [revision, 1]],
            "SWEntUnchanged": [[((BODY_MATCH + UNCHANGED_OFFSETS[role]) << 16) | (source_revision + 14)]],
            "DOWNSTREAM_FACE_ID": [list(common_downstream)],
        }
    return bindings


@lru_cache(maxsize=1)
def _roster():
    layout = Path(__file__).with_name("native_ujoint_knob_partial_roster.jsonl")
    with layout.open(encoding="ascii") as rows:
        entries = tuple(json.loads(line) for line in rows)
    require(len(entries) == 238 and {row[0] for row in entries} == set(range(1, 239)),
            "The crank knob typed allocation table is incomplete")
    return entries


def _allocate(graph, sector, rows):
    codec, xt = scope.reader(), scope.xt
    schemas = dict(graph.schemas)
    for kind in (18, 29, 30):
        descriptor = b"\xff"
        fields = tuple(xt._read_schema(xt._Reader(descriptor, True), kind, True))
        schemas[kind] = codec["Schema"](fields, descriptor)
    attributes_by_role = _role_map(graph, sector)
    origin = {"highest_id": value(graph, 1, "highest_id"), "current_id": value(graph, 1, "current_id")}
    require(set(origin.values()) == {52}, "Unexpected full-turn crank-knob allocation")
    ref = codec["Reference"]

    def live(binding):
        record, *members = binding
        if record == "Attribute":
            owner, name, index = members
            owner = tuple(owner) if isinstance(owner, list) else owner
            return attributes_by_role[owner][name][index]
        if record == "Partition":
            return origin[members[0]] + 2
        if record == "Surface":
            role, field = members
            return sector.surfaces[tuple(role)][1][field]
        if record == "Curve":
            role, field = members
            return sector.curves[tuple(map(tuple, role))][1][field]
        if record == "Point":
            cap, index = members[0]
            return sector.points[(tuple(cap) if isinstance(cap, list) else cap, index)]
        raise ValueError("Unrecognized typed crank-knob binding")

    result = {}
    for identity, kind, length, fixed, dynamic in rows:
        require(not fixed.keys() & dynamic.keys(), "A typed crank-knob field was assigned twice")
        names = {field[0] for field in schemas[kind].fields}
        require(fixed.keys() | dynamic.keys() == names, "Wrong crank-knob schema field set")
        fields = fixed | {field: live(binding) for field, binding in dynamic.items()}
        contents = []
        for name, code, count, _ in schemas[kind].fields:
            item = fields[name]
            if code == "p" and item is not None:
                item = ref(item) if count == 1 else [ref(target) for target in item]
            contents.append(item)
        result[identity] = codec["Node"](kind, ref(identity), length, contents)
    require(len(result) == 238, "Crank-knob typed graph allocation is incomplete")
    header = ": TRANSMIT FILE (partition) created by modeller version 3501256"
    return codec["Graph"](header, SCHEMA, 231, schemas, result, b"")


def _summary_owners(config, history):
    feature, = [offset for offset, name in read_classes(history) if name == "moRevolution_c"]
    require(unpack_from("<d", history, feature + 113) == (0.,)
            and unpack_from("<I", history, feature + 275) == (52,),
            "Unexpected full-turn solid summary")
    token = pack("<6I", 1, 0xffffffff, 2118409, 1, 2118409, 6)
    require(config.count(token) == 1, "Cannot uniquely locate the two full-crank body-match owners")
    return config.index(token), feature


def _edit_outer_scope(config, history):
    index, feature = _summary_owners(config, history)
    history = bytearray(history)
    pack_into("<d", history, feature + 113, .015)
    pack_into("<I", history, feature + 275, 54)
    config = bytearray(config)
    for relative in (8, 16):
        pack_into("<I", config, index + relative, BODY_MATCH)
    return {HISTORY: bytes(history), CONFIGURATION: bytes(config)}


def _source(payload):
    require(len(payload) >= 36, "The original crank knob partition is incomplete")
    size, = unpack_from("<I", payload, 20)
    require(size in SOURCE_LAYOUTS, "Unmeasured full-turn crank knob partition")
    rollback, schema = SOURCE_LAYOUTS[size]
    raw, split = scope.packed._unframe(payload, 0, "partition", size)
    _, end = scope.packed._unframe(payload, split, "deltas", rollback)
    require(end == len(payload), "Unexpected payload after full-turn crank knob rollback")
    graph = scope.reader()["decode"](scope.xt, raw)
    require(graph.encode(scope.xt) == raw and graph.schema_name == schema,
            "Unexpected decoding of the original full-turn crank knob")
    return graph


def qualify(streams):
    """Recognize the measured full-turn input without publishing a new shape."""
    require(CONFIGURATION in streams, "The native crank knob's active configuration is missing")
    _summary_owners(streams[CONFIGURATION], streams[HISTORY])
    graph = _source(streams[scope.PARTITION])
    profile = full_profile(graph)
    _role_map(graph, partial_sector(profile, 330.))
    return graph, profile


def replacements(streams, angle):
    """Return just the typed body and configure its original feature owners."""
    graph, profile = qualify(streams)
    sector = partial_sector(profile, angle)
    authored = _allocate(graph, sector, _roster())
    primary = authored.encode(scope.xt)
    qualified = scope.reader()["decode"](scope.xt, primary)
    require(len(primary) == scope.PRIMARY_BYTES and qualified.nodes == authored.nodes,
            "The generated primary could not be regenerated")
    scope._bindings(qualified, radians(angle))
    edits = _edit_outer_scope(streams[CONFIGURATION], streams[HISTORY])
    return {**edits, scope.PARTITION: scope.packed._frame(primary)}

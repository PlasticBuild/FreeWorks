"""Experimental typed bindings for the version-17000 single outer-edge fillet.

This emits a feature fragment in the qualified one-edge class-map lane and an
independent Config-0 atom transition. It does not assemble a native part.
"""

from dataclasses import dataclass, replace
from math import isfinite
from pathlib import Path
from runpy import run_path
from struct import pack_into, unpack_from


HERE = Path(__file__).resolve().parent
STRUCTURE = HERE.parents[1]
WORK = STRUCTURE.parent
BASE = run_path(str(STRUCTURE / "outer-fillet" / "encode-fillet.py"))
RF, DISPLAY, P = BASE["RF"], BASE["DISPLAY"], BASE["P"]
DECL, le = BASE["DECL"], BASE["le"]
entity_reference, component = BASE["entity_reference"], BASE["component"]
object_list = BASE["object_list"]


@dataclass(frozen=True)
class Producer:
    feature: int
    epoch: int

    def encode(self, reference=0x80e4, owner=0x00e7):
        return le("2H2I", reference, owner, self.feature, self.epoch)


BOSS = Producer(BASE["BOSS_ID"], BASE["BOSS_TIME"])


@dataclass(frozen=True)
class SurfaceLane:
    """Aliases belonging to the already-serialized original boss surfaces."""

    face_reference: int
    cap_reference: int
    wall_reference: int
    producer_reference: int
    producer_owner: int

    def cap(self, producer):
        return self._surface(self.cap_reference, producer) + le("2I", 1, 0)

    def wall(self, producer):
        return self._surface(self.wall_reference, producer) + le("I", 1)

    def _surface(self, reference, producer):
        return le("2H", reference, 0) + producer.encode(self.producer_reference, self.producer_owner)


QUALIFIED_SURFACES = SurfaceLane(0x80e0, 0x80e2, 0x80eb, 0x80e4, 0x00e7)
MIRROR_EXISTING_SURFACES = SurfaceLane(0x80e6, 0x80e8, 0x80f1, 0x80ea, 0x00ed)


@dataclass(frozen=True)
class Binding:
    active_body: int = 102
    previous_feature: int = 40
    fillet: Producer = Producer(BASE["FILLET_ID"], BASE["FILLET_TIME"])
    cap: Producer = BOSS
    wall: Producer = BOSS
    radius_parameter: int = 41
    body_match: int = 0x058a
    edge_object: int = BASE["EDGE_OBJECT"]
    input_edge: int = 0x0590
    result_face: int = 0x06cb
    mark_revision: int = 30
    operation_header: int = 59
    favorite_token: int = 0x20202020
    parameter_reference_kind: int = 4
    radial_selection_kind: int = 1

    def validate(self):
        history = {self.previous_feature, self.cap.feature, self.wall.feature}
        authored = {self.fillet.feature, self.radius_parameter}
        if history & authored or len(authored) != 2:
            raise ValueError("Fillet and radius IDs must be distinct from existing history")
        scalars = (*history, *authored, self.active_body, self.body_match,
                   self.input_edge, self.result_face, self.cap.epoch,
                   self.wall.epoch, self.fillet.epoch)
        if not all(isinstance(value, int) and 0 < value <= 0xFFFFFFFF for value in scalars):
            raise ValueError("Fillet identity fields must be positive 32-bit integers")
        if not isinstance(self.edge_object, int) or not 0 < self.edge_object < 0x8000:
            raise ValueError("Selected edge must use an unflagged CArchive object identifier")


def _edge_and_face_selectors(binding):
    cap = QUALIFIED_SURFACES.cap(binding.cap)
    wall = QUALIFIED_SURFACES.wall(binding.wall)
    edge_hops = cap + wall * 3
    input_edge = entity_reference(DECL("moEdgeRef_c"), 4, 0x200, binding.input_edge, edge_hops)
    output_edge = entity_reference(le("H", BASE["EDGE_CLASS"]), 4, 0x200, 0, edge_hops)
    blend = le("2H", 0x8141, 0) + binding.fillet.encode() + le("I", 1)
    face_hops = blend + wall + bytes(2) + cap + bytes(2)
    face = entity_reference(le("H", QUALIFIED_SURFACES.face_reference), 5, 0x300, binding.result_face, face_hops)
    return input_edge, output_edge, face


def _head(binding, input_edge, stamp):
    fillet = DECL("Fillet_c") + RF["named_feature"]("Fillet1", binding.fillet.feature)
    operation = le("14xH4xI10xI16xI", binding.operation_header, 3, 1, 1)
    mark = le("HI3I16xI30xI", 0x8067, binding.mark_revision, binding.body_match, 1, binding.body_match, 1, 2)
    origin = le("H", 0x013b) + binding.fillet.encode()
    surfaces = DECL("moSurfaceIdRep_c") + origin + DECL("moFilletSurfIdRep_c") + origin
    edge = component(DECL("moCompEdge_c"), owner=binding.active_body, result=0)
    selection = object_list(1) + edge + le("H", binding.edge_object) + bytes(62)
    selection += object_list(0) * 3 + bytes(12) + object_list(1)
    return (fillet + RF["feature_block"](stamp) + operation + mark + surfaces + le("IH", 1, 1)
            + input_edge + bytes(2) + selection)


def _radius_records(binding, radius, tangent_radius, tangent_z):
    parameter_name = "moDisplayRadialDim_c"
    style = bytearray(DISPLAY["dimension_style"](parameter_name, 200, (0.0, 0.0, 0.0), 20))
    style[len(DECL(parameter_name)) + 37] = 0
    handle = le("H", 0x80fe) + DISPLAY["handle_component"]()
    parameter = DECL("ThreeDRadiusDim_c") + le("IH", binding.parameter_reference_kind, 0x8102)
    parameter += P["parameter"](radius, binding.radius_parameter)

    # The display-side edge alias occupies the two bytes after the component's
    # typed header. Keep the already-measured options and list tail.
    prefix = component(le("H", 0x814f), owner=0, result=0)
    original = BASE["radius_selection"]()
    if not original.startswith(prefix + le("H", BASE["EDGE_OBJECT"])):
        raise ValueError("The qualified radial selection record layout has changed")
    selection = bytearray(prefix + le("H", binding.edge_object) + original[len(prefix) + 2:])
    pack_into("<I", selection, len(selection) - 62 + 16, binding.radial_selection_kind)
    favorite = bytearray(BASE["radius_favorite"](tangent_radius, tangent_z))
    pack_into("<I", favorite, 344, binding.favorite_token)
    return (DECL("edgeRadiusObject_c") + style + handle + parameter
            + BASE["radius_placement"](tangent_radius, tangent_z, radius)
            + favorite + selection)


def _end(binding, radius, output_edge, face):
    body = {"owner": binding.active_body, "result": binding.active_body}
    selected_face = component(DECL("moCompFace_c"), **body) + face + bytes(2)
    selected_edge = component(le("H", 0x814f), **body) + output_edge
    output = bytes(68) + bytes([255]) * 8 + le("8x3Id", 1, 0, 1, radius)
    tail = le("IH5I20x", 6, 0, 0x5230, 0x19, 0x5b2d, 0x58b7, 0x59d1)
    return selected_face + selected_edge + output + selected_edge + bytes(58) + tail


def encode_fragment(outer_radius, height, radius, binding=Binding(), *, stamp=BASE["STAMP"], major=None):
    """Return a fillet fragment in the existing one-edge class-map lane; use metres."""
    binding.validate()
    if not all(isfinite(n) and n > 0 for n in (outer_radius, height, radius)) or radius >= min(outer_radius, height):
        raise ValueError("The round radius must fit inside the circular boss")
    tangent_radius = outer_radius - radius if major is None else major
    input_edge, output_edge, face = _edge_and_face_selectors(binding)
    return (_head(binding, input_edge, stamp)
            + _radius_records(binding, radius, tangent_radius, height - radius)
            + _end(binding, radius, output_edge, face))


def advance_active_atom(config, binding):
    """Change just the current one-body atom in the observed flat Config-0 list."""
    binding.validate()
    atom_class = DECL("moAtom_c")
    declaration = config.find(atom_class)
    if declaration < 4 or config.find(atom_class, declaration + len(atom_class)) >= 0:
        raise ValueError("Expected exactly one native atom declaration")
    count, = unpack_from("<I", config, declaration - 4)
    start = declaration + len(atom_class)
    if not 2 <= count <= 4 or len(config) < start + count * 88:
        raise ValueError("Expected a measured flat two-to-four-atom configuration")
    active = []
    for offset in range(start, start + count * 88, 88):
        body, rollback, feature, predecessor = unpack_from("<4I", config, offset + 34)
        match, = unpack_from("<I", config, offset + 70)
        if rollback not in (0, 1) or feature == binding.fillet.feature:
            raise ValueError("Unsupported atom state or the fillet ID is already present")
        if not rollback:
            active.append((offset, body, feature, predecessor, match))
    expected = (binding.active_body, binding.previous_feature, binding.previous_feature, binding.body_match)
    if len(active) != 1 or active[0][1:] != expected:
        raise ValueError("Current body, predecessor, and match must be independently identified")
    output = bytearray(config)
    pack_into("<2I", output, active[0][0] + 42, binding.fillet.feature, binding.previous_feature)
    return bytes(output)


def _self_check():
    read_archive = run_path(str(WORK / "standalone-feature-writer.py"))["read_archive"]
    native = read_archive(WORK / "fillet-oracle" / "01-fillet-1p5mm-resave.SLDPRT")
    resolve = "Contents/Config-0-ResolvedFeatures"
    witness = native.streams[resolve].expanded[BASE["START"]:BASE["END"]]
    candidate = encode_fragment(.020, .012, .0015)
    assert candidate == witness, "Default binding must byte-match the real native fillet"
    assert encode_fragment(.020, .012, .00225) == BASE["fillet_records"](.020, .012, .00225)

    mirror = read_archive(HERE.parent / "native-17000" / "active" / "OracleWorking.SLDPRT")
    config = mirror.streams["Contents/Config-0"].expanded
    outer_boss = Producer(32, 1_795_849_771)
    mirror_history = mirror.streams[resolve].expanded
    mirror_lane = MIRROR_EXISTING_SURFACES
    assert mirror_history[24_900:24_902] == le("H", mirror_lane.face_reference)
    assert mirror_history[24_940:].startswith(mirror_lane.wall(outer_boss) + mirror_lane.cap(outer_boss))
    trial = Binding(active_body=104, previous_feature=48, fillet=Producer(250, 0x6b0a7999),
                    cap=outer_boss, wall=outer_boss, radius_parameter=249, body_match=3948)
    updated = advance_active_atom(config, trial)
    first = config.index(DECL("moAtom_c")) + len(DECL("moAtom_c"))
    assert unpack_from("<4I", updated, first + 34) == (104, 0, 250, 48)
    assert updated[:first + 42] == config[:first + 42]
    assert updated[first + 46:] == config[first + 46:]

    dry_run = encode_fragment(.024, .016, .00235, trial)
    assert len(dry_run) == len(candidate)
    assert dry_run.count(trial.fillet.encode()) == 3
    assert dry_run.count(outer_boss.encode()) == 14
    for wrong in (replace(trial, previous_feature=47), replace(trial, body_match=0)):
        try:
            advance_active_atom(config, wrong)
        except ValueError:
            continue
        raise AssertionError("Unexpected predecessor or match must fail closed")

    print(f"Native one-edge fillet fragment matched {len(candidate)} bytes")
    print("Fresh radius reproduced the qualified encoder byte for byte")
    print("Exact prefillet mirror wall and cap surface records independently matched at RF 24940 and 24960")
    print("Mirror atom transition dry run left the other 3 history atoms and all surrounding bytes unchanged")
    print("CArchive class-map integration and series edge-object identity remain unverified")


if __name__ == "__main__":
    _self_check()

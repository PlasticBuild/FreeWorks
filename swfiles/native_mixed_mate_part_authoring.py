# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate and inspect an editable native cylinder with qualified face owners."""

from dataclasses import dataclass
from functools import lru_cache
from math import isfinite
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack

from .native_full_revolve_topology import attributes
from .native_named_configuration_records import cylinder_parameters
from .native_nested_copy_pad import CONFIG, HEADER, HISTORY, PARTITION, XML_PART, codecs, expanded, near, require
from .sldtree.keywords import _parse_xml
from .sw2fc import xt


_TRIAL = Path(__file__).with_name("native_trial") / "cylinder_core"
_STRUCTURED_PART = _TRIAL / "history-structure-expansion/write-structured-cylinder.py"
_ATTRIBUTED_CYLINDER = (_TRIAL / "drawing-native-records/front-top/center-mark-join" /
                        "center-mark-cylinder-partition.py")
_NS = "{http://www.solidworks.com/sw2003/schema}"


@dataclass(frozen=True)
class FaceIdentity:
    parasolid_id: int
    producer: tuple[int, ...]
    revision: tuple[int, ...]
    downstream: tuple[int, ...]


@dataclass(frozen=True)
class PartIdentity:
    leaf: str
    radius_mm: float
    depth_mm: float
    created: int
    model_revision: int
    producer: tuple[int, int]
    body_atom: int
    body_stamp: int
    body_match: int
    wall: FaceIdentity
    upper_cap: FaceIdentity
    lower_cap: FaceIdentity

    @property
    def pad_id(self):
        return self.producer[0]

    @property
    def pad_epoch(self):
        return self.producer[1]


@lru_cache(maxsize=1)
def _writers():
    return run_path(str(_STRUCTURED_PART)), run_path(str(_ATTRIBUTED_CYLINDER))["reference_frame"]


def _face(native, graph_codec, analytic, expected_producer):
    face = graph_codec["referenced_node"](native, analytic, "owner", {14})
    producer, revision = attributes(native, face.identity.target)["FACE_ID_2001"]
    downstream, = attributes(native, face.identity.target)["DOWNSTREAM_FACE_ID"]
    require(tuple(producer) == expected_producer and len(revision) == 2 and revision[0] > 0
            and len(downstream) == 6 and downstream[0] == 0 and downstream[-3:] == [0, 0, 0],
            "The authored cylindrical face lost its qualified producer identity")
    return FaceIdentity(native.value(face, "node_id"), tuple(producer), tuple(revision), tuple(downstream))


def inspect(source_bytes):
    """Read the authored Sketch and Pad identities and their analytic B-rep owners."""
    archive, graph_codec, frame, _ = codecs()
    streams = expanded(archive["parse_archive"](source_bytes))
    xml = _parse_xml(streams[XML_PART])
    source, = xml.findall(f"{_NS}swHeader/{_NS}swFile")
    model, = xml.findall(f"{_NS}swModelList/{_NS}swModel")
    config, = xml.findall(f"{_NS}swConfigurationList/{_NS}swConfiguration")
    leaf = source.attrib["swPath"]
    created = int(source.attrib["swCreationTime"])
    revision = int(model.attrib["swLastModifiedStamp"])
    require(source.attrib["swDocType"] == "PART" and PureWindowsPath(leaf).name == leaf and created > 0 and revision > 0
            and model.get("swName") == leaf and model.get("swFileRef") == source.get("id")
            and config.get("swModelRef") == model.get("id")
            and tuple(config.get(key) for key in ("swName", "swID", "swMostRecentConfiguration"))
            == ("Default", "0", "YES"), "The fresh cylinder does not own a single relative Default part")

    history = streams[HISTORY]
    drive = cylinder_parameters(history)
    native, _, journal = frame(xt, streams[PARTITION])
    require(not journal, "Expected one generated attributed partition")
    roles = graph_codec["cylinder_roles"](native)
    require(near(roles.radius, drive["radius_mm"] / 1000) and near(roles.depth, drive["pad_mm"] / 1000),
            "The authored cylinder's analytic geometry disagrees with its history")
    body, = (node for node in native.nodes.values() if node.kind == 12)
    body_attributes = attributes(native, body.identity.target)
    (body_atom,), = body_attributes["ATOM_ID_2001"]
    (body_stamp,), = body_attributes["ENT_TIME_STAMP_2001"]
    (body_match,), = body_attributes["BODY_MATCH"]
    (boss_id,), = body_attributes["LAST_BODY_MODIFYING_FEATURE_ID"]
    require(boss_id == 33 and body_atom == 101
            and streams[CONFIG].count(pack("<III", body_match, 1, body_match)) == 1
            and streams[HEADER].count(bytes(16) + pack("<I", body_stamp) + bytes(8)) == 1,
            "The fresh cylinder body owner disagrees with the archive envelope")

    wall_face = graph_codec["referenced_node"](native, roles.wall, "owner", {14})
    wall_vector, _ = attributes(native, wall_face.identity.target)["FACE_ID_2001"]
    producer = tuple(wall_vector[1:3])
    require(producer[0] == boss_id and producer[1] > 0 and pack("<II", *producer) in history,
            "The native wall does not bind to the authored Pad")
    lower_plane, = (node for node in native.nodes.values()
                    if node.kind == 50 and native.value(node, "pvec") == [0., 0., 0.])
    wall = _face(native, graph_codec, roles.wall, (74, *producer, 0, 1))
    upper = _face(native, graph_codec, roles.upper_plane, (40, *producer, 0, 1, 0))
    lower = _face(native, graph_codec, lower_plane, (40, *producer, 0, 0, 0))
    require(len({wall.parasolid_id, upper.parasolid_id, lower.parasolid_id}) == 3
            and wall.downstream == upper.downstream == lower.downstream,
            "The authored part's three face owners are ambiguous")
    return PartIdentity(leaf, drive["radius_mm"], drive["pad_mm"], created, revision, producer, body_atom, body_stamp,
                        body_match, wall, upper, lower)


def build(leaf, radius_mm, depth_mm):
    """Author a relative native cylinder solely from its name, radius and depth."""
    name = PureWindowsPath(leaf)
    require(name.name == str(leaf) and name.suffix == ".SLDPRT" and name.stem
            and name.stem.isascii() and name.stem.isprintable()
            and all(isfinite(value) and value > 0 for value in (radius_mm, depth_mm)),
            "Expected a printable part filename and finite positive cylinder dimensions")
    structured, attributed_frame = _writers()
    structured_core = structured["CORE"]
    schema = Path(xt.__file__)
    output = Path(leaf)
    streams = structured_core["assemble_payloads"](
        name.stem, radius_mm, depth_mm, schema, structured["configuration"](name.stem),
        structured["feature_history"](output, radius_mm, depth_mm, match_display_depth=True))
    streams[PARTITION] = attributed_frame(radius_mm, depth_mm, schema)
    builder = run_path(str(Path(structured_core["HERE"]) / "native-container.py"))["build"]
    result = builder(streams)
    check = inspect(result)
    require(check.leaf == name.name and near(check.radius_mm / 1000, radius_mm / 1000)
            and near(check.depth_mm / 1000, depth_mm / 1000), "The authored cylinder failed part identity readback")
    return result

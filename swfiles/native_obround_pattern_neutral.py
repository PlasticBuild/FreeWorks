# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build portable model records for the two measured source-free obround pattern families."""
from functools import lru_cache
from hashlib import sha256
import json
from struct import unpack_from
import zlib

from .native_body_position import HEADER, PARTITION, require
from .native_corner_pocket_append import _patch
from .native_cylinder_2022_parasolid import split_partition
from .native_loft_author import TRIAL, _encoders
from .native_obround_author import SKETCH, PAD, END, BORE, SPAN
from .native_obround_author_profile import Profile
from .native_obround_pattern_indices import add_indices
from .native_obround_pattern_insert import insert_pattern, insert_mirror
from .native_obround_pocket_profile import PocketProfile
from .native_obround_pocket_save import _fresh, _named, INDEX, MANAGER
from .native_patterned_cut_radius_rollback import frame


LEAF = "FreeWorksObround.SLDPRT"
PITCH = 14.5
POCKET_DEPTH = 2.25
POCKET_DIAMETER = 2.5
STOCK = {"A": ((10., 0.), 6.125, 10.75), "B": ((12.75, -.8125), 4.875, 7.25)}


@lru_cache(maxsize=1)
def _records():
    data = (TRIAL/"obround-curved-pattern-author-2024.bin").read_bytes()
    require(sha256(data).hexdigest() == "7c617b7e5f8fee02ba4f78d716e9c724941e3c932716297fac15daffeff23ee0",
            "The portable obround Pattern model records changed")
    return json.loads(zlib.decompress(data))


def build_streams(family, *, mirrored):
    """Build the neutral named, 14.5 mm pitch part from the ordinary source-free Pocket."""
    require(family in STOCK and isinstance(mirrored, bool), "Unknown obround pattern profile")
    profile = Profile(SKETCH, PAD, END, BORE, SPAN, *STOCK[family])
    pocket = PocketProfile("PocketSketch", "BlindPocket", "PocketDiameter", (3., 2.125), POCKET_DIAMETER, POCKET_DEPTH, "")
    parent, child = _fresh(profile, pocket, LEAF)
    streams = _named(parent, child, LEAF)
    source = streams[PARTITION]
    sections = []
    for record in _records()[family+"seed"]:
        body, source = split_partition(source)
        sections.append(frame(_patch(body, record)))
    require(not source and len(sections) == 2, "Unexpected source-free Pocket geometry frames")
    streams[PARTITION] = b"".join(sections)
    codec = _encoders()
    stages = ("pattern", "mirror") if mirrored else ("pattern",)
    for stage in stages:
        is_pattern = stage == "pattern"
        owner, label = (51, "Cooling pattern") if is_pattern else (52, "Cooling mirror")
        model_changes = {k:_patch(streams.get(k, b""), record)
                         for k,record in _records()[family+stage].items()}
        model_changes.update(add_indices(streams, owner=owner, name=label, pitch_mm=PITCH))
        geometry = insert_pattern if is_pattern else insert_mirror
        model_changes[PARTITION] = geometry(streams[PARTITION], pitch_mm=PITCH)
        streams.update(model_changes)
        streams["Header2"] = streams[HEADER]
    owner = 52 if mirrored else 51
    manager = codec["manager"]
    streams[MANAGER] = manager["encode"](manager["Configuration"](LEAF[:-7], body_id=owner+52, producer_id=owner))
    revision = unpack_from("<I",streams["ModelStamps"],4)[0]
    streams[INDEX] = codec["index"]["generate_index"](LEAF,revision=revision)
    return streams

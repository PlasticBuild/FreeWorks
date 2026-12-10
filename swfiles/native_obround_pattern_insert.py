# SPDX-License-Identifier: LGPL-2.1-or-later
"""Append an editable linear cut pattern or its mirror to a qualified native obround plate."""
from functools import lru_cache
from hashlib import sha256
import json
import zlib

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_corner_pocket_append import _patch
from .native_loft_author import TRIAL
from .native_obround_pattern_geometry import _normalize_source, rewrite_partition
from .native_obround_pattern_owners import GENERATIONS, canonical_owners, reframe
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


_RESOURCE = "obround-pocket-pattern-insert-2024.bin"
_DIGEST = "d760228cf5f0259e871693b35f7f1d028afee39f3ff5138b56da91b5b477155e"


@lru_cache(maxsize=1)
def _deltas():
    data = (TRIAL / _RESOURCE).read_bytes()
    require(sha256(data).hexdigest() == _DIGEST, "The obround operation geometry records have changed")
    return json.loads(zlib.decompress(data))


def _hashes(sections):
    return tuple(sha256(section).hexdigest() for section in sections)


def _append(partition, kind, pitch, name, stamp):
    pattern = kind == "pattern"
    for line in GENERATIONS:
        deltas = _deltas()[line + "-" + kind]
        if pattern:
            graph, _, raw = _decoded(partition)
            sections, previous = (graph.encode(xt), raw), {}
        else:
            sections, previous = _normalize_source(partition, pitch, 5, line)
        if _hashes(sections) != tuple(delta[0] for delta in deltas):
            continue
        base = b"".join(frame(_patch(section, delta)) for section, delta in zip(sections, deltas, strict=True))
        moved = rewrite_partition(base, 14.5, pitch)
        count, owner = (5, 51) if pattern else (6, 52)
        wanted = canonical_owners(line, count)
        wanted.update(previous)
        before_name, before_stamp = wanted[owner]
        wanted[owner] = (before_name if name is None else name, before_stamp if stamp is None else stamp)
        updated, _ = reframe(moved, count, wanted)
        _, actual = reframe(updated, count)
        require(actual == wanted, "The new curved operation lost a body name or face generation")
        return updated
    raise ValueError("Unmeasured native obround source for adding the curved Pocket " + kind)


def insert_pattern(partition, *, pitch_mm, pattern_name=None, feature_timestamp=None):
    """Create the +X, two-instance circular Pocket pattern; keep the original four material stages."""
    return _append(partition, "pattern", pitch_mm, pattern_name, feature_timestamp)


def insert_mirror(partition, *, pitch_mm, mirror_name=None, feature_timestamp=None):
    """Reflect the complete existing cut pattern across the original model's XZ plane."""
    return _append(partition, "mirror", pitch_mm, mirror_name, feature_timestamp)

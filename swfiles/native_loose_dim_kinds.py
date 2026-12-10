# SPDX-License-Identifier: LGPL-2.1-or-later
"""Registry for donor-free sketch dimension kinds beyond the first horizontal D1 (0.5.0, guarded).

Each kind is written only from a measured SOLIDWORKS 2024 transition (runs\\sw-dims-*, built once by
tools/make_dim_kind.py into native_trial/loose-dim-<kind>-2024.bin + .json). Until a kind's files are bundled and
listed in MEASURED with their sha256, every request for it is refused with a plain reason; nothing is guessed.
The horizontal first D1 and its re-adds stay in native_loose_d1_create.py.
"""
from hashlib import sha256
import json
from pathlib import Path

from .native_body_position import require

KINDS = {   # kind -> (SOLIDWORKS dimension, capture ladder in runs\dims-capture-01)
    "vertical": ("a vertical distance on a line", "V-vertical"),
    "aligned": ("an aligned length of a line", "A-aligned"),
    "angle": ("an angle between two lines", "G-angular"),
    "diameter": ("a circle diameter", "C-circle-arc"),
    "radius": ("an arc radius", "C-circle-arc"),
    "second-horizontal": ("a second horizontal dimension next to D1", "H2-second-horizontal"),
}
MEASURED = {}   # kind -> (stem, bin sha256, json sha256); filled only from measured captures
_TRIAL = Path(__file__).resolve().parent / "native_trial"


class PlainRefusal(ValueError):
    """A refusal whose text is written for the person (Save As shows it as the message, not only in Details)."""
    plain_words = True


class NotMeasured(PlainRefusal):
    pass


def spec(kind):
    """The measured record spec for a kind, digest-checked; NotMeasured until its capture is bundled."""
    require(kind in KINDS, "Unknown sketch dimension kind %r" % kind)
    if kind not in MEASURED:
        raise NotMeasured("Adding %s to a sketch in a SOLIDWORKS file is not supported yet." % KINDS[kind][0])
    stem, bin_sha, json_sha = MEASURED[kind]
    data = (_TRIAL / (stem + ".json")).read_bytes()
    require(sha256(data).hexdigest() == json_sha, "The bundled %s records changed" % kind)
    require(sha256((_TRIAL / (stem + ".bin")).read_bytes()).hexdigest() == bin_sha, "The bundled %s records changed" % kind)
    return json.loads(data)


def supported():
    return sorted(MEASURED)

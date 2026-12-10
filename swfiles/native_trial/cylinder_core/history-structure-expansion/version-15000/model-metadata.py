# SPDX-License-Identifier: LGPL-2.1-or-later
"""Contract generated compact cylinder header and journal records for release 15000."""

from functools import lru_cache
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack

CORE = Path(__file__).resolve().parents[2] / "source-less-native-structure"
HEADER_END_15000 = pack("<3iI28x", -1, -1, -1, 2)
HEADER_REMOVED_16000 = pack("<12xI16x", 1)


@lru_cache(maxsize=4)
def _load(path):
    return run_path(str(path))


def _expect(condition, message):
    if not condition:
        raise ValueError(message)


def _one(payload, marker, label):
    _expect(payload.count(marker) == 1, f"Expected one {label} in the generated record")
    return payload.index(marker)


def model_header(payload, *, leaf, radius_mm, depth_mm, core=CORE):
    """Contract the validated 16000 standalone header. Publish both copies identically."""
    core = Path(core).resolve()
    serial = _load(core / "definition.py")
    header = _load(core / "model-header-branch/model-header.py")
    wide, class_tag = serial["wide"], serial["class_tag"]
    path = PureWindowsPath(leaf)
    _expect(path.name == leaf and path.suffix == ".SLDPRT" and path.stem, "Expected an internal part leaf")
    _expect(payload.startswith(class_tag("moHeader_c") + pack("<I", 1)), "Expected one model in ModelHeader")
    owner = class_tag("moExtObject_c") + class_tag("moCStringHandle_c") + wide(leaf)
    at = _one(payload, owner, "counted model path") + len(owner)
    title_start = at + 2
    title = wide(path.stem)
    _expect((int.from_bytes(payload[at:title_start], "little") & 0x8000) != 0
            and payload.startswith(title, title_start), "Unexpected reused self-title record")
    # The single owner's trailing Default is followed by three retained zero
    # words and its next value. Leave all owner and revision state untouched.
    state = wide("Default") + pack("<12xI", 107)
    config_at = _one(payload, state, "Default configuration owner")
    _expect(config_at > title_start + len(title), "The active configuration precedes its part owner")
    bounds = pack("<10d", 0, 0, *header["cylinder_cache"](radius_mm, depth_mm))
    suffix = bounds + HEADER_END_15000 + HEADER_REMOVED_16000
    _expect(payload.endswith(suffix) and len(payload) - len(suffix) > config_at + len(state),
            "Unknown 16000 post-bounds header fields")
    return payload[:-len(HEADER_REMOVED_16000)]


def definition(payload, *, core=CORE):
    """Shorten only the generated ordinary-part uoJournal settings tail."""
    source = _load(Path(core).resolve() / "definition.py")
    _expect(payload == source["encode"](template=False, minimal_styles=True),
            "Expected the generated ordinary-part Definition")
    journal = source["class_tag"]("uoJournal_c", schema=0) + source["wide"]("Design Journal.doc")
    start = _one(payload, journal, "design journal settings") + len(journal)
    settings = payload[start:]
    # The stock 15000 form retains the last authored flag and f64(1000).
    # The intervening zeros are homogeneous. Nothing assigns semantics to a
    # particular subset, so keep the final float's complete eight-byte field.
    _expect(len(settings) == 219 and settings[-16:] == pack("<B7xd", 1, 1000.0),
            "Unrecognized 16000 journal settings tail")
    return payload[:-12] + payload[-8:]

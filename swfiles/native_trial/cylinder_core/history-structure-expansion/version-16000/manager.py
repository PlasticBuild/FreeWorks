# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retarget the generated compact single-configuration cylinder metadata.

The stock full-size controls establish the release field and four reserved
words. Their display and journal mode transitions belong to a larger inventory
of records. The compact writer retains its own modes pending native testing.
"""

from functools import lru_cache
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack


CORE = Path(__file__).resolve().parents[2] / "source-less-native-structure"


@lru_cache(maxsize=4)
def _encoder(path):
    return run_path(str(path))


def _expect(condition, message):
    if not condition:
        raise ValueError(message)


def _unique(payload, marker, role):
    _expect(payload.count(marker) == 1, f"Expected one compact {role} record")
    return payload.index(marker)


def _read_wide(payload, start):
    _expect(payload[start:start + 3] == b"\xff\xfe\xff" and start + 4 <= len(payload),
            "Expected a counted compact manager string")
    length = payload[start + 3]
    end = start + 4 + 2 * length
    _expect(length < 255 and end <= len(payload), "Truncated compact manager string")
    return payload[start + 4:end].decode("utf-16-le"), end


def manager(payload, *, core=CORE):
    """Return 16000 CMgr bytes for an exact generated compact 17000 CMgr."""
    source = _encoder(Path(core).resolve() / "config-manager.py")
    class_tag = source["class_tag"]
    owner_tag = class_tag("moExtObject_c") + class_tag("moCStringHandle_c")
    owner_start = _unique(payload, owner_tag, "self path") + len(owner_tag)
    leaf, alias_start = _read_wide(payload, owner_start)
    _expect(payload[alias_start:alias_start + 2] == pack("<H", 0x800D),
            "Unexpected compact self title alias")
    title, state_start = _read_wide(payload, alias_start + 2)
    _expect(title and PureWindowsPath(leaf).name == leaf and leaf == title + ".SLDPRT",
            "Expected a relative compact self path matching the counted title")
    config = source["Configuration"](title)
    _expect(payload == source["encode"](config), "Unmeasured compact 17000 manager layout")

    atom_tag = class_tag("moLinkedAtomIdNode_c")
    atom_start = _unique(payload, atom_tag, "body membership")
    body_lead = pack("<2I", 1, config.body_id)
    environment_start = atom_start - len(body_lead) - len(source["part_environment"](config))
    nested_settings = environment_start + 228
    flags = nested_settings + len(source["manager_settings"](config.body_id, nested=True))
    membership = atom_start + len(atom_tag) + len(pack("<IHI", config.body_id, 1, config.producer_id))

    # The external owner state has its own counted Default, independent of the title.
    default_start = state_start + len(pack("<BHI", 2, 0, config.document_time)) + 3 * 4 + 18
    default, default_end = _read_wide(payload, default_start)
    _expect(default == config.name and payload[default_end:default_end + 24] == bytes(20) + source["wide"](""),
            "Unknown compact external owner state")
    _expect(payload[nested_settings + 36:nested_settings + 40] == pack("<I", config.body_id)
            and payload[membership + 34:membership + 38] == pack("<I", 2)
            and payload[-8:-4] == pack("<I", 0xFFFFFFFF), "Unknown compact manager word boundaries")

    zero = bytes(4)
    edits = (
        (nested_settings + 32, zero, b""),
        (flags + 298, pack("<I", 17000), pack("<I", 16000)),
        (membership + 38, zero, b""),
        (default_end, zero, b""),
        (len(payload) - 4, zero, b""),
    )
    result = bytearray(payload)
    for offset, old, new in reversed(edits):
        _expect(result[offset:offset + len(old)] == old, "Unknown compact manager release framing")
        result[offset:offset + len(old)] = new
    return bytes(result)


def definition(payload, *, core=CORE):
    """Qualify and retain the generated compact ordinary-part Definition."""
    source = _encoder(Path(core).resolve() / "definition.py")
    _expect(payload == source["encode"](template=False, minimal_styles=True),
            "Unmeasured compact ordinary-part Definition")
    return payload

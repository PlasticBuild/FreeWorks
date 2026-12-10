# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-License-Identifier: LGPL-2.1-or-later
"""Emit the compact 16000 configuration from the authored 17000 cylinder records."""

from functools import lru_cache
from pathlib import Path
import re
from runpy import run_path
from struct import pack, pack_into, unpack_from


HERE = Path(__file__).resolve().parent
WRITER = HERE.parent / "write-structured-cylinder.py"
FONT_WEIGHT = pack("<I", 400)
RELATION_FIELDS = ((1051, pack("<I", 1)), (1549, bytes(4)), (6837, pack("<H", 0x2e)), (17320, bytes(4)))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _declaration(name):
    raw = name.encode("ascii")
    return pack("<3H", 0xffff, 1, len(raw)) + raw


def _unique(payload, record):
    marker = _declaration(record)
    require(payload.count(marker) == 1, f"Expected one typed {record} configuration owner")
    return payload.index(marker)


@lru_cache(maxsize=4)
def _author(path):
    return run_path(str(path))["configuration"]


def _read_title(payload):
    tag = _declaration("moNodeName_c")
    start = _unique(payload, "moNodeName_c") + len(tag)
    require(start + 4 <= len(payload) and payload[start:start + 3] == b"\xff\xfe\xff",
            "Expected a compact UTF-16 configuration title")
    size = payload[start + 3]
    end = start + 4 + 2 * size
    require(0 < size < 255 and end <= len(payload), "The authored part title has an unmeasured width")
    return payload[start + 4:end].decode("utf-16-le")


def _relations(region):
    require(len(region) == 17326 and region.startswith(_declaration("moRelMgr_c") + bytes(4)),
            "Expected the typed relation-free 17000 drafting manager")
    weights = tuple(match.start() for match in re.finditer(re.escape(FONT_WEIGHT), region))
    require(len(weights) == 80, "The generated drafting manager has an unmeasured font-weight roster")
    removed = sorted((*RELATION_FIELDS, *((at, FONT_WEIGHT) for at in weights)))
    result = bytearray()
    cursor = 0
    for at, data in removed:
        require(cursor <= at and region.startswith(data, at), "A qualified older drafting field moved or changed")
        result.extend(region[cursor:at])
        cursor = at + len(data)
    result.extend(region[cursor:])
    require(len(result) == 16992, "The 16000 drafting section has an unexpected width")
    return bytes(result)


def encode(payload, *, title=None, writer=WRITER, short_visual=True):
    """Return a 16000-width Config-0 from untouched compact generated input.

    The full stock appearance changes mode inside a material record that the
    compact layout omits. Preserve its no-material mode. The stock visual
    record also loses its last four zero bytes. The default emits the shorter
    compact analog and the diagnostic branch retains that previous width.
    """
    actual_title = _read_title(payload)
    require(title is None or actual_title == title, "The authored configuration title disagrees")
    require(payload == _author(Path(writer))(actual_title), "Expected the generated default cylinder Config-0")

    relation = _unique(payload, "moRelMgr_c")
    env = _unique(payload, "moEnvFolder_c")
    visual = _unique(payload, "moVisualProperties_c")
    units = _unique(payload, "moUnitsTable_c")
    require(payload.startswith(_declaration("moPart_c")) and len(_declaration("moPart_c")) == 14,
            "Expected the modeled part configuration class")
    framing = 18 + unpack_from("<I", payload, 14)[0]
    require(visual < units < framing and framing + 162 == relation < env
            and unpack_from("<I", payload, framing)[0] == len(payload) - framing - 4,
            "The authored part's two configuration sections disagree")
    require(units - visual == 182 and payload[units - 24:units] == bytes(24),
            "Expected the generated material-free visual settings and terminal fields")
    visual_width = 4 if short_visual else 0
    old_settings = _relations(payload[relation:env])
    result = bytearray(payload[:units - visual_width] + payload[units:relation] + old_settings + payload[env:])
    new_framing = framing - visual_width
    pack_into("<I", result, 14, new_framing - 18)
    pack_into("<I", result, new_framing, len(result) - new_framing - 4)
    require(_read_title(result) == actual_title and _unique(result, "moRelMgr_c") == new_framing + 162
            and result.count(pack("<I", 17000)) == payload.count(pack("<I", 17000)),
            "The earlier-width Config-0 lost its title, part framing or producer release records")
    return bytes(result)

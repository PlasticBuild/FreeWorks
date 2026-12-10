# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build the measured Detail Definition suffix from the authored Front suffix."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from


HERE = Path(__file__).resolve().parent
HISTORY = run_path(str(HERE / "detail_history.py"))
NODES = run_path(str(HERE / "detail_nodes.py"))
TAG, WIDE, require = HISTORY["class_tag"], HISTORY["wide"], HISTORY["require"]

FRONT_SUFFIX_SHA = "e4a394144b5f7b97a43eded54bddaccdb6517efde237e216776f56255cf46aec"
FRONT_SUFFIX_LENGTH = 23485
CLASSES = (
    (0, "moRelMgr_c"), (17334, "moView_c"), (18781, "moSketchBlockMgr_c"),
    (19022, "moLayerMgr_c"), (19048, "moLayerMask_c"), (19143, "moDrwCompPropMgr_c"),
    (19173, "moReferenceModel_c"), (19898, "uoSketch"), (20032, "moISO_c"),
    (20049, "moLineStyle_c"), (20545, "uiLineFontMgr_c"), (20590, "uiLFConfig_c"),
    (22890, "uiUserModelEnv_c"), (23169, "moBomInfoMgr_c"),
)
DETAIL_DECLARATIONS = (
    "moDetailCircle_c", "sgArcHandle", "moDetailView", "moDetailViewLabel_c",
    "moLabelAttachPoint_c", "moTextDataLabel_c", "moCompDetailCircle_c",
)
EARLY_RELATION_ALIASES = (1233, 2179, 2677, 3183, 3685, 4199, 4737, 5695)
VIEW_ALIASES = tuple(range(17496, 18617, 140))
LINE_STYLE_ALIASES = (20117, 20170, 20259, 20324, 20393, 20446)
RETIRED_LIST = (19780, 19872)
RETIRED_MEMBER_ALIASES = (19786, 19810, 19830, 19850)
FONT_START = 20545
ENVIRONMENT = 22890
ENVIRONMENT_END = 23133
FONT_ALIAS = 0x8130
ENVIRONMENT_ALIAS = 0x8159
SHEET_TERMINAL_LENGTH = 315
SHEET_TERMINAL_SHA = "d29fcf720044e4cbaf2978e308bd57cb44bbc91796d22c55b38a8af54084e39d"


@dataclass(frozen=True)
class Environment:
    name: str
    profile_revision: int
    viewport_revision: int


@dataclass(frozen=True)
class Font:
    category: str
    line_style: str
    flags: bytes


@dataclass(frozen=True)
class SuffixDraft:
    source_start: int
    source_end: int
    result: bytes
    view_count_delta: int
    early_alias_delta: int
    view_alias_delta: int
    post_model_alias_delta: int
    font_rows: int
    environment_count: int


@dataclass(frozen=True)
class TerminalDraft:
    source_start: int
    source_end: int
    result: bytes


def read_wide(raw, offset):
    require(raw[offset:offset + 3] == b"\xff\xfe\xff" and offset + 4 <= len(raw), "Missing expected CString")
    end = offset + 4 + 2 * raw[offset + 3]
    require(end <= len(raw), "A CString extends outside the suffix")
    try:
        return raw[offset + 4:end].decode("utf-16le"), end
    except UnicodeError as exc:
        raise ValueError("Invalid native suffix CString") from exc


def read_fonts(raw, start, alias):
    """Read the complete set of qualified dimension/line-style assignments."""
    tag, config_tag = TAG("uiLineFontMgr_c"), TAG("uiLFConfig_c")
    require(raw.startswith(tag, start), "Unqualified line-font manager")
    at = start + len(tag)
    count, = unpack_from("<H", raw, at)
    require(count == 40, "Unexpected native line-font assignment count")
    cursor = at + 2
    rows = []
    for index in range(count):
        category, cursor = read_wide(raw, cursor)
        token = config_tag if index == 0 else pack("<H", alias)
        require(raw.startswith(token, cursor), "Unexpected native line-font declaration or alias")
        style, cursor = read_wide(raw, cursor + len(token))
        flags = raw[cursor:cursor + 8]
        require(len(flags) == 8, "Truncated line-font flags")
        rows.append(Font(category, style, flags))
        cursor += 8
    require(len({row.category for row in rows}) == count, "Duplicate native line-font category")
    return tuple(rows), cursor


def write_fonts(rows, alias):
    tag, config = TAG("uiLineFontMgr_c"), TAG("uiLFConfig_c")
    result = bytearray(tag + pack("<H", len(rows)))
    for index, row in enumerate(rows):
        result.extend(WIDE(row.category))
        result.extend(config if index == 0 else pack("<H", alias))
        result.extend(WIDE(row.line_style) + row.flags)
    return bytes(result)


def build_environment(template, state, alias):
    """Derive an optional second environment from the existing authored environment."""
    if state is None:
        return b""
    require(isinstance(state, Environment) and 0 < state.profile_revision < 2**32 and
            0 < state.viewport_revision < 2**32, "Unqualified native environment state")
    tag = TAG("uiUserModelEnv_c")
    require(template.startswith(tag), "Unqualified native environment declaration")
    _, identity_end = read_wide(template, len(tag))
    body = bytearray(template[identity_end:])
    require(len(body) == 205 and state.name and WIDE(state.name) != template[len(tag):identity_end],
            "Expected a distinct nonempty environment identity")
    pack_into("<I", body, 0, state.profile_revision)
    pack_into("<I", body, 14, state.viewport_revision)
    return pack("<3xH", alias) + WIDE(state.name) + bytes(body)


def change(data, offset, form, before, after):
    require(unpack_from("<" + form, data, offset)[0] == before, f"Unqualified inherited suffix field at {offset}")
    pack_into("<" + form, data, offset, after)


def expand_sheet_terminal(definition, body_at):
    """Move the qualified inherited sheet terminal after the new child."""
    front = NODES["read_front_owners"](definition, body_at)
    begin = front.relation_manager - SHEET_TERMINAL_LENGTH
    terminal = bytearray(definition[begin:front.relation_manager])
    require(len(terminal) == SHEET_TERMINAL_LENGTH and sha256(terminal).hexdigest() == SHEET_TERMINAL_SHA,
            "Unqualified inherited sheet terminal")
    early = len(HISTORY["creation_records"](1)[1])
    change(terminal, 154, "H", 0x7C, 0x7C + early)
    change(terminal, 206, "H", 0x86, 0x86 + early)
    return TerminalDraft(begin, front.relation_manager, bytes(terminal))


def expand_suffix(definition, body_at, *, registry_state=0x1A0, environment=None, font_order=None):
    """Author the single-Detail suffix using the verified fresh Front inheritance."""
    front = NODES["read_front_owners"](definition, body_at)
    source = definition[front.relation_manager:]
    require(len(source) == FRONT_SUFFIX_LENGTH and sha256(source).hexdigest() == FRONT_SUFFIX_SHA,
            "Unqualified authored Front suffix")
    for offset, name in CLASSES:
        require(source.count(TAG(name)) == 1 and source.startswith(TAG(name), offset), f"Unqualified suffix class {name}")
    require(registry_state in (0x1A0, 0x44E), "Unqualified native model registry state")
    fonts, fonts_end = read_fonts(source, FONT_START, FONT_ALIAS)
    require(fonts_end == ENVIRONMENT - 2, "Line-font and environment records do not meet")
    if font_order is not None:
        lookup = {row.category: row for row in fonts}
        require(len(font_order) == len(fonts) and set(font_order) == lookup.keys(), "Unqualified native font permutation")
        fonts = tuple(lookup[name] for name in font_order)

    early = len(HISTORY["creation_records"](1)[1])
    # The independent second Detail advances this map with 85 more object slots
    # plus its history, while the first also declares seven new types.
    view_delta = early + 85 + len(DETAIL_DECLARATIONS)
    retired_start, retired_end = RETIRED_LIST
    require(all(source.startswith(pack("<H", 0x80D1), pos) for pos in RETIRED_MEMBER_ALIASES),
            "Unqualified inherited four-entry model list")
    late = view_delta - 2 * len(RETIRED_MEMBER_ALIASES)
    output = bytearray(source)
    for offset in EARLY_RELATION_ALIASES:
        change(output, offset, "H", 0x803A, 0x803A + early)
    change(output, 9291, "I", 1, 2)
    for offset in VIEW_ALIASES:
        change(output, offset, "H", 0x8101, 0x8101 + view_delta)
    change(output, 18769, "I", 13, 15)
    change(output, 18970, "I", 0x10D, 0x10D + view_delta)
    change(output, 19131, "H", 0x74, 0x74 + early)
    change(output, 19438, "H", 0x2E, 0x2E + early)
    change(output, 19588, "H", 0x8095, 0x8095 + early)
    change(output, 19742, "H", 0x80CD, 0x80CD + early)
    change(output, 19744, "I", 1, 0xFFFFFFFF)
    change(output, 19748, "I", 0, registry_state)
    for offset in LINE_STYLE_ALIASES:
        change(output, offset, "H", 0x8126, 0x8126 + late)

    font_bytes = write_fonts(fonts, FONT_ALIAS + late)
    require(len(font_bytes) == fonts_end - FONT_START, "The native line-font record size changed")
    output[FONT_START:fonts_end] = font_bytes
    extra = build_environment(source[ENVIRONMENT:ENVIRONMENT_END], environment, ENVIRONMENT_ALIAS + late)
    environment_count = 1 + bool(extra)
    change(output, fonts_end, "H", 1, environment_count)
    output[ENVIRONMENT_END:ENVIRONMENT_END] = extra
    output[retired_start:retired_end] = bytes(16)
    require(len(output) == len(source) - 76 + len(extra), "Unexpected generated suffix size")
    return SuffixDraft(front.relation_manager, len(definition), bytes(output), 1, early, view_delta, late,
                       len(fonts), environment_count)

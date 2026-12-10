# SPDX-License-Identifier: LGPL-2.1-or-later
"""Assemble the measured single-Detail Definition from a qualified Front."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
from runpy import run_path


HERE = Path(__file__).resolve().parent
HISTORY = run_path(str(HERE / "detail_history.py"))
SKETCH = run_path(str(HERE / "detail_front_sketch.py"))
PARENT = run_path(str(HERE / "detail_parent_crop.py"))
SUFFIX = run_path(str(HERE / "detail_suffix.py"))
NODES = PARENT["NODES"]
TAG, WIDE, require = HISTORY["class_tag"], HISTORY["wide"], HISTORY["require"]
CLASS_DECLARATION = re.compile(rb"\xff\xff\x01\x00[\x04-\x40]\x00(?=[A-Za-z])")
FRONT_EARLY_SHA = "a3c37a372c938e6308e941db8125a45f7de7eeee77f356961b3faafa265fd0ec"
EARLY_ALIASES = (
    (169, 0x803A),
    *((offset, 0x8036) for offset in (1821, 2015, 2204, 2410, 2638, 2838, 3044, 3110, 3622, 4335,
                                      4659, 6723, 6775, 7278, 8129, 9779)),
    (4150, 0x805D), (4243, 0x77), (4537, 0x86), (4715, 0x86),
    *((offset, 0x8099) for offset in range(5312, 5713, 40)),
    (5792, 0x89), (6773, 0x8085), (7019, 0xAD), (7021, 0xAB), (7144, 0x33), (7146, 0x34),
    (7181, 0x802F), (7607, 0x2E), (7703, 0xBA), (7996, 0xAD), (7998, 0xAB), (8179, 0xAD),
    (8260, 0xAB), (8370, 0x80B3), (8374, 0xB6), (8556, 0x802D), (8558, 0x802F), (8566, 0x31),
    (8686, 0x80D1), (8688, 0xD3), (8702, 0x80D5), (8706, 0x80D1), (8708, 0xD3), (8722, 0x80D5),
    (8726, 0x80D1), (8728, 0xD3), (9152, 0x80A6), (9202, 0xAB), (9601, 0xC7), (9705, 0x80A8),
    (9777, 0x8076),
)
CHILD_LENGTH = 7834
CHILD_CLASSES = ((0, "moDetailViewLabel_c"), (171, "moLabelAttachPoint_c"),
                 (732, "moTextDataLabel_c"), (7444, "moCompDetailCircle_c"))


@dataclass(frozen=True)
class EarlySaveState:
    sketch_revision: int
    view_revision: int


@dataclass(frozen=True)
class EarlyDraft:
    result: bytes
    normalized: bytes
    model_path: str
    drawing_name: str


@dataclass(frozen=True)
class ChildContext:
    front_definition: bytes
    front_body_at: int
    model_path: str
    creation_stamp: int
    fraction_ticks: int
    producer_token: bytes
    child_offset: int


@dataclass(frozen=True)
class DefinitionPlan:
    context: ChildContext
    header2: bytes
    keywords: bytes
    before_child: bytes
    after_child: bytes
    spans: tuple[tuple[str, int, int], ...]


@dataclass(frozen=True)
class DefinitionDraft:
    definition: bytes
    header2: bytes
    keywords: bytes
    spans: tuple[tuple[str, int, int], ...]


def classes(data):
    """Locate the measured native first-use class declarations in a region."""
    result = []
    for match in CLASS_DECLARATION.finditer(data):
        at = match.start()
        name = data[match.end():match.end() + data[at + 4]]
        require(len(name) == data[at + 4] and re.fullmatch(rb"[A-Za-z][A-Za-z0-9_]*", name),
                "Unqualified class declaration")
        result.append((at, name.decode("ascii")))
    return tuple(result)


def normalize_early(data):
    """Retain the two qualified CStrings independently of their index positions."""
    require(data[8:].startswith(TAG("moNodeName_c")), "Unexpected inherited drawing-name record")
    drawing_name, name_end = SUFFIX["read_wide"](data, 26)
    model_tag = NODES["only"](data, TAG("moFR_c"))
    path_at = model_tag + len(TAG("moFR_c")) + 4
    model_path, path_end = SUFFIX["read_wide"](data, path_at)
    require(drawing_name and model_path.replace("\\", "/").rsplit("/", 1)[-1].casefold() ==
            (HISTORY["MODEL"] + ".SLDPRT").casefold(), "Unqualified inherited model or drawing name")
    placeholder = WIDE("x")
    normalized = data[:26] + placeholder + data[name_end:path_at] + placeholder + data[path_end:]
    return normalized, drawing_name, model_path


def expand_early(definition, body_at, end, history_delta, *, save_state=None):
    """Rebase the measured inherited owners before the populated Front Sketch2."""
    require(0 < body_at < end < len(definition), "Invalid early Front region boundary")
    normalized, drawing_name, model_path = normalize_early(definition[body_at:end])
    require(sha256(normalized).hexdigest() == FRONT_EARLY_SHA, "Unqualified inherited early Front records")
    result = bytearray(normalized)
    change = SUFFIX["change"]
    change(result, 153, "d", 11.69, .31)
    for at, previous in EARLY_ALIASES:
        change(result, at, "H", previous, previous + history_delta)
    change(result, 3090, "H", 4, 5)
    change(result, 6771, "H", 5, 6)
    if save_state is not None:
        require(isinstance(save_state, EarlySaveState) and save_state.sketch_revision in (0x76, 0x79) and
                save_state.view_revision in (0x5F, 0x72), "Unqualified comparison save state")
        change(result, 4297, "B", 0x71, save_state.sketch_revision)
        change(result, 7761, "B", 0x3E, save_state.view_revision)
        for at in (8256, 8408, 9075):
            change(result, at, "B", 0, 1)
    require(classes(result) == classes(normalized), "Inherited early class run changed")
    early = bytes(result)
    # The normalized drawing name occupies six bytes. The model path follows the same tag and two aliases.
    at = early.index(TAG("moFR_c")) + len(TAG("moFR_c")) + 4
    require(early[26:32] == early[at:at + 6] == WIDE("x"), "Inherited CString seam changed")
    restored = early[:26] + WIDE(drawing_name) + early[32:at] + WIDE(model_path) + early[at + 6:]
    return EarlyDraft(restored, early, model_path, drawing_name)


def plan_definition(definition, header2, keywords, *, creation_stamp, save_stamp=None, fraction_ticks=0,
                    early_save_state=None, sketch_save_state=None, registry_state=0x1A0, environment=None,
                    font_order=None):
    """Qualify inherited records and prepare Definition spans without materializing a child."""
    require(type(definition) is bytes and type(header2) is bytes and type(keywords) is bytes,
            "Expected expanded immutable native streams")
    header = HISTORY["expand_front_header"](definition, header2, creation_stamp=creation_stamp, save_stamp=save_stamp)
    at = header.source_body_at
    sketch = SKETCH["expand_front_sketch"](definition, at, save_state=sketch_save_state)
    parent = PARENT["expand_parent_crop"](definition, at, creation_stamp=creation_stamp, fraction_ticks=fraction_ticks)
    terminal = SUFFIX["expand_sheet_terminal"](definition, at)
    suffix = SUFFIX["expand_suffix"](definition, at, registry_state=registry_state, environment=environment,
                                     font_order=font_order)
    require(sketch.source_end == parent.source_start and parent.source_end == terminal.source_start and
            terminal.source_end == suffix.source_start and suffix.source_end == len(definition) and
            parent.label_at == len(parent.result) and sketch.object_delta == suffix.early_alias_delta,
            "Qualified Definition regions do not meet")
    early = expand_early(definition, at, sketch.source_start, sketch.object_delta, save_state=early_save_state)
    parts = (
        ("header", len(header.definition_prefix)), ("inherited_front", len(early.result)),
        ("front_sketch", len(sketch.result)), ("parent_and_child_prefix", len(parent.result)),
        ("child", CHILD_LENGTH), ("sheet_terminal", len(terminal.result)), ("suffix", len(suffix.result)),
    )
    spans = []
    at = 0
    for region, length in parts:
        spans.append((region, at, at + length))
        at += length
    context = ChildContext(definition, header.source_body_at, early.model_path, creation_stamp, fraction_ticks,
                           parent.producer_token, spans[4][1])
    prefix = b"".join((header.definition_prefix, early.result, sketch.result, parent.result))
    require(tuple(name for _, name in classes(prefix)[-3:]) ==
            ("moDetailCircle_c", "sgArcHandle", "moDetailView"), "Unexpected parent class allocation order")
    return DefinitionPlan(context, header.header2, HISTORY["expand_front_keywords"](keywords), prefix,
                          terminal.result + suffix.result, tuple(spans))


def check_child(child, context):
    """Check the complete measured child run and its links to the parent and model."""
    require(type(child) is bytes and len(child) == CHILD_LENGTH, "Unexpected generated child boundary")
    require(classes(child) == CHILD_CLASSES, "Unexpected generated child class allocation order")
    linked_crop = CHILD_CLASSES[-1][0] + 111
    require(child[linked_crop:linked_crop + 8] == context.producer_token,
            "Generated child does not bind to this crop's history entry")
    owners = NODES["read_front_owners"](context.front_definition, context.front_body_at)
    typed_nodes = NODES["emit_nodes"](owners, context.creation_stamp)
    for name, at in (("model", 3806), ("plane4", 4598), ("sketch4", 5078), ("plane5", 5739), ("sketch5", 6185)):
        expected = typed_nodes[f"child-{name}-identity.bin"]
        actual = child[at:at + len(expected)]
        if name != "model":
            flag = len(expected) - 13
            require(actual[flag] in (0x40, 0xC0), f"Unexpected child {name} feature flags")
            actual = actual[:flag] + b"\xc0" + actual[flag + 1:]
        require(actual == expected, f"Generated child {name} identity changed shape")
    for offset, text in ((1337, "A"), (2271, "4 : 1"), (3637, "A"), (3657, "4 : 1")):
        require(child.startswith(WIDE(text), offset), "Generated child label or scale differs from the planned view")
    require(child.startswith(typed_nodes["child-view-transform.bin"], 6966),
            "Generated child transform differs from the measured view")


def materialize(plan, build_child):
    """Use a generated child callback and finish the three expanded archive streams."""
    require(isinstance(plan, DefinitionPlan) and callable(build_child), "Expected a qualified plan and child encoder")
    child = build_child(plan.context)
    check_child(child, plan.context)
    output = plan.before_child + child + plan.after_child
    require(len(output) == plan.spans[-1][2] and
            output.startswith(TAG("moRelMgr_c"), plan.spans[-1][1]), "Generated Definition suffix boundary moved")
    front_classes = tuple(name for _, name in classes(plan.context.front_definition))
    assembled_classes = tuple(name for _, name in classes(output))
    insert = front_classes.index("moRelMgr_c")
    expected = front_classes[:insert] + SUFFIX["DETAIL_DECLARATIONS"] + front_classes[insert:]
    require(assembled_classes == expected, "Unexpected completed Definition class allocation order")
    return DefinitionDraft(output, plan.header2, plan.keywords, plan.spans)


def assemble_definition(definition, header2, keywords, *, build_child, **options):
    """Assemble one qualified native Detail from explicit child encoder and source streams."""
    return materialize(plan_definition(definition, header2, keywords, **options), build_child)

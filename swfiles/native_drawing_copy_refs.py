# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bind native drawing view history to an authenticated adjacent part."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import PureWindowsPath
from struct import pack, unpack_from

from .native_nested_copy_refs import NS, XML_PART, _wide
from .sldtree.archive import read_classes, read_names
from .sldtree.container import read_streams
from .sldtree.keywords import _parse_xml


HEADER = "Header2"
DEFINITION = "Contents/Definition"
KEYWORDS = "swXmlContents/KeyWords"
REPLACE = "SwDocMgrTempStorage/ReplaceRef"
ORIGINAL_MODEL = "FreeWorks-Drawing-Cylinder-R10.SLDPRT"
TOP = "FreeWorks-Top01"
MARKER = "FreeWorksNativeRenamedDrawing"
SOURCE_DIGEST = "FreeWorksRenamedDrawingDigest"
MODEL_DIGEST = "FreeWorksRenamedDrawingModelDigest"
_ORIGINAL_PART_SHA = "e226343a00019e2a43e37e8dbfdf621cf49468f7fa7cdebe62c7c3384da765ed"
_CLASSES = ("moHeader_c", "suObList", "moLogs_c", "moStamp_c", "moExtObjectList_c",
            "moExtObject_c", "moCStringHandle_c")


@dataclass(frozen=True)
class Owner:
    model: PureWindowsPath
    drawing: PureWindowsPath
    model_start: int
    model_title_end: int
    model_alias: bytes


@dataclass(frozen=True)
class DrawingReference:
    model: PureWindowsPath
    logical_model: PureWindowsPath
    logical_drawing: PureWindowsPath
    redirected: bool


def require(result, reason):
    if not result:
        raise ValueError(reason)


def _path(text, suffix, *, permit_leaf=False):
    path = PureWindowsPath(text)
    leaf = text == path.name and not path.anchor
    require((path.is_absolute() or (permit_leaf and leaf)) and ".." not in path.parts
            and path.suffix.casefold() == suffix and not path.is_reserved() and text.isprintable()
            and not any(char in path.name for char in '<>:"|?*'),
            "Invalid native drawing reference path")
    return path


def _header(payload, *, embedded=False, relative_model=False):
    base = 53 if embedded else 0
    classes = tuple((pos, name) for pos, name in read_classes(payload) if pos >= base)[:len(_CLASSES)]
    require(tuple(name for _, name in classes) == _CLASSES and classes[0][0] == base,
            "Unexpected drawing external model record classes")
    list_end = classes[4][0] + 6 + len(_CLASSES[4])
    ext_end = classes[5][0] + 6 + len(_CLASSES[5])
    require(payload[list_end:classes[5][0]] == b"\x01\x00" and ext_end == classes[6][0],
            "Expected one external model in the drawing header")
    start = classes[6][0] + 6 + len(_CLASSES[6])
    model, end = _wide(payload, start)
    model = _path(model, ".sldprt", permit_leaf=relative_model)
    alias = payload[end:end+2]
    title, title_end = _wide(payload, end + 2)
    expected_alias = b"\x3b\x80" if embedded else b"\x39\x80"
    require(alias == expected_alias and title == model.stem, "The drawing model title and path disagree")
    drawing, owner_end = _wide(payload, title_end + 65)
    drawing = _path(drawing, ".slddrw")
    drawing_title, finish = _wide(payload, owner_end + 2)
    require(payload[owner_end:owner_end+2] == alias and drawing_title == drawing.stem,
            "The drawing owner title and path disagree")
    if not embedded:
        require(len(payload) - finish == 275, "Unexpected drawing header tail size")
    return Owner(model, drawing, start, title_end, alias)


def _pair(payload):
    require(len(payload) >= 4 and unpack_from("<I", payload) == (1,),
            "Expected one typed drawing CopyDocument pair")
    before, pos = _wide(payload, 4)
    after, end = _wide(payload, pos)
    require(end == len(payload), "Unexpected trailing data in the drawing CopyDocument pair")
    return _path(before, ".sldprt"), _path(after, ".sldprt", permit_leaf=True)


def _resolve(streams, views, keywords):
    raw = REPLACE in streams
    header = _header(streams[HEADER], relative_model=raw)
    internal = _header(streams[DEFINITION], embedded=True)
    part = internal.model
    require(header.drawing == internal.drawing and keywords.attrib.get("Name") == internal.drawing.stem
            and len(views) == 2 and {view.attrib["Name"] for view in views} == {"Fresh Front", TOP}
            and all(PureWindowsPath(view.text or "").name.casefold() == part.name.casefold()
                    and view.attrib.get("Description") == "Default" for view in views),
            "Drawing projection and owner paths disagree")
    if raw:
        old, new = _pair(streams[REPLACE])
        require(old.name.casefold() == part.name.casefold() and new == header.model
                and new.name.casefold() != part.name.casefold() and streams[HEADER][16] == 0,
                "The drawing redirect conflicts with its external model records")
    else:
        require(header.model == part, "The drawing Header2 and Definition model paths disagree")
    return DrawingReference(header.model, part, internal.drawing, raw)


def discover_reference(streams, views, keywords):
    """Handle the measured rename family without changing ordinary drawing routes."""
    if not any(view.attrib.get("Name") == TOP for view in views):
        return None
    if REPLACE not in streams and all(PureWindowsPath(view.text or "").name.casefold() == ORIGINAL_MODEL.casefold()
                                      for view in views):
        return None
    return _resolve(streams, views, keywords)


def verify_sidecar(reference, source):
    """Check the exact historical model or the normalized saved owner and feature lineage."""
    require(not source.is_symlink() and source.name.casefold() == reference.model.name.casefold(),
            "Expected the renamed drawing model as one physical adjacent file")
    data = source.read_bytes()
    if reference.redirected:
        require(sha256(data).hexdigest() == _ORIGINAL_PART_SHA,
                "The renamed drawing's historical part identity differs")
        return data
    _, streams = read_streams(data)
    root = _parse_xml(streams[XML_PART])
    part, = root.findall(f"{NS}swHeader/{NS}swFile")
    declared = PureWindowsPath(part.attrib["swPath"])
    history = streams["Contents/Config-0-ResolvedFeatures"]
    identities = {(entry.value, entry.object_id) for entry in read_names(history)}
    # SOLIDWORKS can rewrite the drawing's path when it saves beside an unchanged model.
    require(declared.name.casefold() == reference.logical_model.name.casefold()
            and part.attrib.get("swDocType") == "PART"
            and part.attrib.get("swCreationTime") == "1795852175"
            and {("Sketch1", 26), ("Boss-Extrude1", 33)} <= identities
            and history.count(pack("<II", 33, 0x6b0a8791)) == 5,
            "The renamed drawing's native saved part owner or feature identity differs")
    return data


def _write_wide(text):
    value = text.encode("utf-16-le")
    units = len(value) // 2
    require(0 < units < 255, "Drawing reference exceeds the native compact path limit")
    return b"\xff\xfe\xff" + bytes((units,)) + value


def renamed_streams(streams, model):
    """Encode the two native copy changes from a measured marked drawing."""
    keywords = _parse_xml(streams[KEYWORDS])
    sheet, = keywords.findall("Sheet")
    source = _resolve(streams, sheet.findall("View"), keywords)
    model = _path(str(model), ".sldprt", permit_leaf=True)
    require(source.logical_model.name.casefold() == ORIGINAL_MODEL.casefold()
            and source.logical_model.name.casefold() != model.name.casefold()
            and b"moDisplayCenterMarkSym_c" in streams[DEFINITION],
            "Expected the measured marked Front and Top drawing and a new adjacent model name")
    header = streams[HEADER]
    owner = _header(header, relative_model=source.redirected)
    new_header = (header[:16] + b"\x00" + header[17:owner.model_start]
                  + _write_wide(str(model)) + owner.model_alias + _write_wide(model.stem)
                  + header[owner.model_title_end:])
    redirect = pack("<I", 1) + _write_wide(str(source.logical_model)) + _write_wide(str(model))
    result = {**streams, HEADER: new_header, REPLACE: redirect}
    checked = _resolve(result, sheet.findall("View"), keywords)
    require(checked.model == model and checked.logical_model == source.logical_model,
            "The authored drawing redirect did not read back")
    return result

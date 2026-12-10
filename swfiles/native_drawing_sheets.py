# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read physical sheet order and sheet-owned views from native drawings."""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
from struct import unpack_from

from .sldtree.keywords import _parse_xml

SHEET_NAMES = "SheetPreviews/SheetNames"
WIDE = b"\xff\xfe\xff"
A4_SIZE = (297.0, 210.0)
MARKER = "FreeWorksNativeDrawingSheets"
SOURCE_SHA = "FreeWorksNativeDrawingSheetsSourceSHA"
MODEL_SHA = "FreeWorksNativeDrawingSheetsModelSHA"
MODEL_TREE_SHA = "FreeWorksNativeDrawingSheetsTreeSHA"
MODELS = "FreeWorksNativeDrawingSheetModels"
ACTIVE_SHEET = "FreeWorksNativeDrawingActiveSheet"


@dataclass(frozen=True)
class View:
    name: str
    model: str
    center: tuple[float, float]
    scale: float


@dataclass(frozen=True)
class Note:
    text: str
    center: tuple[float, float]


@dataclass(frozen=True)
class Sheet:
    name: str
    object_id: int
    scale: float
    views: tuple[View, ...]
    notes: tuple[Note, ...]


@dataclass(frozen=True)
class Layout:
    sheets: tuple[Sheet, ...]
    active_sheet: str


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _offsets(data, pattern):
    offset = data.find(pattern)
    while offset >= 0:
        yield offset
        offset = data.find(pattern, offset + len(pattern))


def _unique(items, reason):
    items = tuple(items)
    _require(len(items) == 1, reason)
    return items[0]


def _cstring(value):
    payload = value.encode("utf-16-le")
    units = len(payload) // 2
    _require(0 < units < 255, "Unsupported native drawing string length")
    return WIDE + bytes((units,)) + payload


def _tab_order(data):
    _require(len(data) >= 6, "Truncated native drawing tab list")
    count = int.from_bytes(data[:2], "little")
    names = []
    offset = 2
    for _ in range(count):
        _require(data[offset:offset + 3] == WIDE and offset + 4 <= len(data),
                 "Unexpected native drawing tab record")
        end = offset + 4 + 2 * data[offset + 3]
        _require(end <= len(data), "Truncated native drawing tab name")
        names.append(data[offset + 4:end].decode("utf-16-le"))
        offset = end
    _require(len(data) - offset == 4 and all(names) and len(set(names)) == count,
             "Inconsistent native drawing tab records")
    selected, = unpack_from("<I", data, offset)
    _require(selected < count, "Native drawing's selected sheet does not exist")
    return tuple(names), names[selected]


def has_multiple_sheets(streams):
    index = streams.get(SHEET_NAMES, b"")
    return len(index) >= 2 and int.from_bytes(index[:2], "little") > 1


def _object_fields(data, name, alias, owner_id=None):
    token = _cstring(name)
    candidates = []
    for start in _offsets(data, token):
        end = start + len(token)
        if start < 4 or end + 16 > len(data) or data[start - 2:start] != alias:
            continue
        flag, object_id, reserved = unpack_from("<dII", data, end)
        if abs(flag) != 2 or object_id == 0 or reserved != 0:
            continue
        if owner_id is None or owner_id == object_id:
            candidates.append((start, object_id))
    return _unique(candidates, f"Cannot identify native drawing object {name!r}")


def _header_has_owner(header, name, object_id):
    entry = object_id.to_bytes(4, "little") + _cstring(name)
    return header.count(entry) == 1


def _center(data, offset):
    x, y = (value * 1000 for value in unpack_from("<2d", data, offset))
    _require(0 <= x <= A4_SIZE[0] and 0 <= y <= A4_SIZE[1],
             "Native drawing position is outside its A4 sheet")
    return x, y


def _read_view(section, element, header, alias):
    name = element.attrib["Name"]
    _, view_id = _object_fields(section, name, alias)
    _require(_header_has_owner(header, name, view_id) and element.get("Description") == "Default",
             "A native Front view has an unsupported model reference")
    orientation = _unique(_offsets(section, _cstring("*Front")),
                          "Expected one native Front orientation on the sheet") + 4
    _require(orientation >= 3576 and orientation + 178 <= len(section),
             "Truncated native Front view")
    _require(unpack_from("<2d", section, orientation + 162) == (.210, .297),
             "Expected a landscape A4 native Front view")
    center = _center(section, orientation - 757)
    scale, = unpack_from("<d", section, orientation - 733)
    _require(_center(section, orientation - 592) == center and
             _center(section, orientation - 3576) == center and
             unpack_from("<d", section, orientation - 568) == (scale,) and
             0 < scale < 100, "Conflicting native Front view center or scale")
    model = PureWindowsPath((element.text or "").strip()).name
    _require(PureWindowsPath(model).suffix.lower() == ".sldprt",
             "Expected an editable native part on each populated sheet")
    return View(name, model, center, scale)


def _read_notes(section, text):
    marker = _cstring(text)
    encoded = marker[4:]
    units = len(encoded) // 2
    anchors = []
    for start in _offsets(section, marker):
        end = start + len(marker)
        for displacement in (322, 402):
            glyphs = end + displacement
            glyph_text = b"".join(section[offset:offset + 2] for offset in
                                  range(glyphs, glyphs + 40 * units, 40))
            if glyph_text != encoded:
                continue
            _require(abs(unpack_from("<d", section, end + 16)[0]) < 1e-12,
                     "Native note is outside the sheet plane")
            anchors.append((start, Note(text, _center(section, end))))
    _require(len(anchors) <= 1, "Multiple identical notes on one native sheet")
    return anchors


def note_length_changes(layout):
    """Tagged text units relative to the measured two-sheet drawing."""
    _require(len(layout.sheets) == 2 and all(len(sheet.notes) == 1 for sheet in layout.sheets),
             "Expected one native note on each of the two sheets")
    return tuple(len(sheet.notes[0].text.encode("utf-16-le")) // 2 - original
                 for sheet, original in zip(layout.sheets, (9, 10), strict=True))


def _sheet_ranges(definition, header, owners):
    sheet_class = b"moDrSheet"
    class_end = _unique(_offsets(definition, sheet_class), "Expected one native sheet class") + len(sheet_class)
    alias = definition[class_end:class_end + 2]
    _require(len(alias) == 2 and alias[1] == 0x80, "Unexpected native drawing object class reference")
    starts = []
    for name, object_id in owners:
        _require(_header_has_owner(header, name, object_id), f"Unbound native sheet {name!r}")
        start, _ = _object_fields(definition, name, alias, object_id)
        starts.append(start)
    _require(starts == sorted(starts) and len(set(starts)) == len(starts),
             "Definition sheet order differs from the native tab order")
    _require(starts[0] == class_end + 2, "Unexpected first native drawing sheet record")
    return alias, tuple(zip(starts, starts[1:] + [len(definition)], strict=True))


def read_sheets(streams):
    _require("_MO_VERSION_17000/History" in streams, "Unsupported native drawing sheet record version")
    names, active = _tab_order(streams[SHEET_NAMES])
    keywords = _parse_xml(streams["swXmlContents/KeyWords"])
    nodes = [element for element in keywords.findall("Sheet") if element.get("Type") == "Sheet"]
    _require(Counter(names) == Counter(element.attrib["Name"] for element in nodes),
             "Physical sheets and searchable drawing sheets disagree")
    by_name = {element.attrib["Name"]: element for element in nodes}
    ids = tuple(int(by_name[name].attrib["id"]) for name in names)
    _require(len(set(ids)) == len(names) and all(0 < i <= 0xffffffff for i in ids),
             "Native drawing sheet IDs must be unique and positive")
    definition = streams["Contents/Definition"]
    header = streams["Header2"]
    alias, ranges = _sheet_ranges(definition, header, zip(names, ids, strict=True))

    note_text = [element.text for element in keywords.findall("Note")]
    _require(all(note_text), "Empty native drawing note")
    sheets = []
    for name, object_id, (start, end) in zip(names, ids, ranges, strict=True):
        element = by_name[name]
        _require(element.findtext("PaperSize") == "A4" and not element.findtext("TemplateName"),
                 "Expected a blank A4 landscape sheet format")
        numerator = float(element.findtext("ScaleNumerator"))
        denominator = float(element.findtext("ScaleDenominator"))
        _require(0 < numerator < 100 and 0 < denominator < 100, "Invalid native drawing sheet scale")
        view_nodes = element.findall("View")
        _require(len(view_nodes) <= 1, "Expected at most one native Front view per sheet")
        section = definition[start:end]
        views = tuple(_read_view(section, node, header, alias) for node in view_nodes)
        notes = sorted(entry for text in set(note_text) for entry in _read_notes(section, text))
        sheets.append(Sheet(name, object_id, numerator / denominator, views, tuple(note for _, note in notes)))
    _require(Counter(note_text) == Counter(note.text for sheet in sheets for note in sheet.notes),
             "Could not verify native drawing note ownership")
    layout = Layout(tuple(sheets), active)
    from . import native_drawing_sheet_references as references

    if len(model_roster(layout)) > 1 or references.index_has_distinct_models(streams):
        verified = references.qualify(streams)
        _require({(row["sheet"], row["view"], row["leaf"].casefold()) for row in verified["views"]} ==
                 {(sheet.name, view.name, view.model.casefold()) for sheet in sheets for view in sheet.views},
                 "Sheet views and native model references disagree")
    return layout


def model_tree_sha(body):
    # FreeCAD serializes placement quaternions when saving an FCStd document.
    # Normalize the resulting matrix at precision beyond the model tolerance.
    records = [
        (obj.TypeId, obj.Label, [round(value, 12) + 0.0 for value in obj.Placement.toMatrix().A],
         obj.ExpressionEngine)
        for obj in [body, *body.Group]
    ]
    return sha256(json.dumps(records, ensure_ascii=False).encode("utf-8")).hexdigest()


def model_roster(layout):
    return {view.model.casefold(): view.model for sheet in layout.sheets for view in sheet.views}


def open_sheets(path, payload, streams):
    import FreeCAD as App

    from . import doc_name, native_drawing, part

    layout = read_sheets(streams)
    paths = {key: native_drawing._model_path(path, name) for key, name in model_roster(layout).items()}
    _require(paths, "The drawing has no editable native part")
    fingerprints = {key: sha256(model.read_bytes()).hexdigest() for key, model in paths.items()}
    doc = App.newDocument(doc_name(path.stem))
    try:
        imported = {}
        for key, model in paths.items():
            previous = {obj.Name for obj in doc.Objects}
            _, how = part.open_part(str(model), doc, read_tree=True)
            _require(how == "tree", f"Could not reconstruct the feature tree in {model.name}")
            body = _unique((obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body" and obj.Name not in previous),
                           f"Expected one editable body in {model.name}")
            body.Visibility = False
            imported[key] = body
        blank_template = (Path(App.getResourceDir()) / "Mod" / "TechDraw" / "Templates" /
                          "ISO" / "A4_Landscape_blank.svg")
        for sheet in layout.sheets:
            page = doc.addObject("TechDraw::DrawPage", "Sheet")
            page.Label = sheet.name
            template = doc.addObject("TechDraw::DrawSVGTemplate", "DrawingTemplate")
            template.Template = str(blank_template)
            page.Template = template
            page.Scale = sheet.scale
            for data in sheet.views:
                view = doc.addObject("TechDraw::DrawViewPart", "FrontView")
                view.Label = data.name
                view.Source = [imported[data.model.casefold()]]
                view.Direction = App.Vector(0, 0, 1)
                view.XDirection = App.Vector(1, 0, 0)
                view.ScaleType = "Custom"
                view.Scale = data.scale
                page.addView(view)
                view.X, view.Y = data.center
            for data in sheet.notes:
                note = doc.addObject("TechDraw::DrawViewAnnotation", "Note")
                note.Label = "Drawing Note"
                note.Text = [data.text]
                page.addView(note)
                note.X, note.Y = data.center
        doc.recompute()
        _require(all(sha256(model.read_bytes()).hexdigest() == fingerprints[key] for key, model in paths.items()),
                 "A referenced native part changed during Open")
        bindings = {key: [body.Name, fingerprints[key], model_tree_sha(body)] for key, body in imported.items()}
        metadata = {**doc.Meta, MARKER: "1", "FreeWorksSource": str(path.resolve()),
                    "FreeWorksSourceKind": "slddrw", ACTIVE_SHEET: layout.active_sheet,
                    SOURCE_SHA: sha256(payload).hexdigest(), MODELS: json.dumps(bindings, ensure_ascii=False)}
        if len(bindings) == 1:
            _, metadata[MODEL_SHA], metadata[MODEL_TREE_SHA] = next(iter(bindings.values()))
        doc.Meta = metadata
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise

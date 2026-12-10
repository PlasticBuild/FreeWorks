# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resolve independent native drawing models by owned configuration records."""

from collections import Counter
from dataclasses import dataclass
from pathlib import PureWindowsPath
from struct import pack, unpack_from

from .native_drawing_sheets import _cstring, _object_fields, _require as require, _tab_order, _unique as unique
from .sldtree.archive import read_classes
from .sldtree.keywords import _parse_xml

DEFINITION = "Contents/Definition"
HEADER = "Header2"
KEYWORDS = "swXmlContents/KeyWords"
TABS = "SheetPreviews/SheetNames"


def class_tag(label):
    encoded = label.encode("ascii")
    return b"\xff\xff\x01\x00" + pack("<H", len(encoded)) + encoded


def occurrences(data, token, begin=0, end=None):
    while (at := data.find(token, begin, end)) >= 0:
        yield at
        begin = at + len(token)


def wide_at(data, offset):
    require(0 <= offset <= len(data) - 4 and data[offset:offset + 3] == b"\xff\xfe\xff",
            "Missing native Unicode drawing reference")
    end = offset + 4 + 2 * data[offset + 3]
    require(end <= len(data), "Truncated native drawing reference")
    return data[offset + 4:end].decode("utf-16-le"), end


def index_has_distinct_models(streams):
    header = streams["Header2"]
    tag = class_tag("moExtObjectList_c")
    start = header.find(tag)
    if start < 0:
        return False
    end = start + len(tag)
    return int.from_bytes(header[end:end + 2], "little") > 1


@dataclass(frozen=True)
class Dependency:
    path: PureWindowsPath
    title: str
    clock: int
    creation: int
    offset: int


@dataclass(frozen=True)
class OwnerModel:
    dependency: Dependency
    config: str
    config_ordinal: int
    revision: int
    config_at: int


def declaration(payload, label):
    return unique((at for at, name in read_classes(payload) if name == label), f'Expected one {label} declaration')


def native_headers(payload, base):
    require(payload.startswith(class_tag('moHeader_c'), base), 'Expected a drawing header')
    end = declaration(payload, 'moExtObjectList_c') + len(class_tag('moExtObjectList_c'))
    count, = unpack_from('<H', payload, end)
    lead = class_tag('moExtObject_c') + class_tag('moCStringHandle_c')
    require(count in (1, 2) and payload.startswith(lead, end + 2), 'Unmeasured native external model list')
    pos = end + 2 + len(lead)
    rows = []
    title_handle = None
    for index in range(count):
        at = pos
        text, path_end = wide_at(payload, at)
        tag = unpack_from('<H', payload, path_end)[0]
        title, title_end = wide_at(payload, path_end + 2)
        path = PureWindowsPath(text)
        require(path.is_absolute() and path.suffix.casefold() == '.sldprt' and path.stem == title
                and not path.is_reserved() and '..' not in path.parts and 0x8002 <= tag < 0x8100
                and (title_handle is None or tag == title_handle), 'Unmeasured drawing model path or title tag')
        title_handle = tag
        record_size = 65 if index == count - 1 else 61
        meta = payload[title_end:title_end + record_size]
        require(len(meta) == record_size and meta[:3] == b'\x02\x00\x00' and meta[-4:] == pack('<2H', tag - 2, tag)
                and unpack_from('<I', meta, 21)[0] == unpack_from('<I', meta, 49)[0], 'Unmeasured drawing external-model framing')
        rows.append(Dependency(path, title, unpack_from('<I', meta, 21)[0], unpack_from('<I', meta, 3)[0], at))
        pos = title_end + record_size
    owner, owner_end = wide_at(payload, pos)
    path = PureWindowsPath(owner)
    title, end = wide_at(payload, owner_end + 2)
    require(path.is_absolute() and path.suffix.casefold() == '.slddrw' and path.stem == title
            and unpack_from('<H', payload, owner_end)[0] == title_handle and payload[end:end + 3] == b'\x04\x00\x00'
            and len({row.path.name.casefold() for row in rows}) == count,
            'Ambiguous drawing owner or adjacent model leaves')
    return path, title_handle, tuple(rows)


def header_roster(streams):
    header, tag, head = native_headers(streams[HEADER], 0)
    owner, alias, embedded = native_headers(streams[DEFINITION], 53)
    require(header == owner and alias == tag + 2 and len(head) == len(embedded), 'The drawing external headers disagree')
    for start, local in zip(head, embedded, strict=True):
        require(start.path == local.path and start.title == local.title and start.creation == local.creation
                and start.clock == local.clock and start.offset + 53 == local.offset, 'Native model registries disagree')
    return alias, embedded


def manager_roster(data, dependencies, str_alias):
    model_class = class_tag('moReferenceModel_c')
    start = declaration(data, 'moDrwCompPropMgr_c')
    pos = start + len(class_tag('moDrwCompPropMgr_c'))
    require(unpack_from('<HI', data, pos) == (2, len(dependencies)), 'Unexpected native model manager count')
    pos += 6
    models = {}
    by_title = {row.title: row for row in dependencies}
    for index in range(len(dependencies)):
        lead = model_class if index == 0 else data[pos:pos + 2]
        require(data.startswith(lead, pos) and (index == 0 or lead in (b'\x85\x81', b'\x86\x81')),
                'Unexpected native model row class')
        title, end = wide_at(data, pos + len(lead) + 77)
        config_at = end + 110
        config, following = wide_at(data, config_at)
        ordinal, kind, revision = unpack_from('<HII', data, config_at - 10)
        require(title in by_title and title not in models and config == 'Default' and kind == 3 and revision > 0,
                'Unexpected native model manager title or configuration')
        models[title] = OwnerModel(by_title[title], config, ordinal, revision, config_at)
        pos = following + 126
    # The ordinal set is scoped to the observed registry layout. Row order may reverse.
    require({model.config_ordinal for model in models.values()} ==
            {str_alias - 0x8001 + 4 * index for index in range(len(dependencies))}, 'Unexpected model configuration ordinals')
    return start, models


def owned_view(data, begin, end, view, owner_alias, string_alias, models, occurrence_rows, first):
    configs = {model.config_ordinal: model for model in models.values()}
    selected = []
    for ident, row in occurrence_rows.items():
        name = row.attrib['Name']
        marker = _cstring(name)
        for at in occurrences(data, marker, begin, end):
            if data[at - 11:at - 7] == b'\xff\xff\xff\xff' and data[at - 6:at] == pack('<IH', ident, string_alias):
                selected.append((ident, marker, at, name))
    ident, marker, at, name = unique(selected, 'Expected one binary occurrence owned by this view')
    ext_class = class_tag('moExtFeature_c') if first else (b'\xce\x80' if len(models) == 2 else b'\xcb\x80')
    inner_class = class_tag('moReferenceInternal_c') if first else (b'\xd1\x80' if len(models) == 2 else b'\xce\x80')
    later = at + len(marker)
    internal = later + len(inner_class) + len(owner_alias)
    require(data.startswith(ext_class, at - 39 - len(ext_class)) and data.startswith(inner_class + owner_alias + marker, later)
            and unpack_from('<d2I', data, internal + len(marker)) == (2., ident, 0),
            'External and internal view occurrence ownership differs')
    config_at = internal + len(marker) + 269
    ordinal, kind, revision = unpack_from('<HII', data, config_at - 10)
    model = configs.get(ordinal)
    require(model is not None and begin < at < internal < config_at < end and kind == 3 and revision == model.revision
            and wide_at(data, config_at)[0] == model.config and view.get('Description') == model.config,
            'View and model manager configuration records disagree')
    role = model.dependency.title + '-'
    suffix = name.removeprefix(role)
    require(occurrence_rows[ident].get('Type') == role and suffix != name and suffix.isascii() and suffix.isdecimal()
            and int(suffix) > 0 and PureWindowsPath((view.text or '').strip()).name.casefold() == model.dependency.path.name.casefold(),
            'The indexed view model and typed model registry disagree')
    return {'occurrence_id': ident, 'occurrence': name, 'external_at': at, 'internal_at': internal,
            'leaf': model.dependency.path.name, 'ordinal': ordinal, 'revision': revision, 'config_at': config_at}


def qualify(streams):
    data = streams[DEFINITION]
    alias, dependencies = header_roster(streams)
    manager, models = manager_roster(data, dependencies, alias)
    xml = _parse_xml(streams[KEYWORDS])
    ref_nodes = xml.findall('Reference')
    root_entry = unique((row for row in ref_nodes if row.get('id') == '-1'), 'Expected one indexed reference sentinel')
    root_title = root_entry.get('Description')
    require(root_title in models and root_entry.get('Type') == root_title + '-', 'Unrecognized indexed model sentinel')
    refs = {int(row.attrib['id']): row for row in ref_nodes if row is not root_entry}
    require(len(ref_nodes) == len(refs) + 1 and all(ident > 0 for ident in refs), 'Ambiguous indexed native occurrence IDs')

    sheets = {sheet.attrib['Name']: sheet for sheet in xml.findall('Sheet') if sheet.get('Type') == 'Sheet'}
    names, selected = _tab_order(streams[TABS])
    require(set(names) == set(sheets), 'Indexed drawing sheets and native tab order disagree')
    alias_at = declaration(data, 'moDrSheet') + len(class_tag('moDrSheet'))
    object_alias = data[alias_at:alias_at + 2]
    ranges = [_object_fields(data, name, object_alias, int(sheets[name].attrib['id'])) for name in names]
    require(ranges == sorted(ranges), 'Native sheet ownership order disagrees')
    views = []
    for name, (sheet, _), end in zip(names, ranges, [at for at, _ in ranges[1:]] + [manager], strict=True):
        nodes = sheets[name].findall('View')
        require(len(nodes) <= 1, 'Unmeasured native view count per sheet')
        for node in nodes:
            at, view_id = _object_fields(data[sheet:end], node.attrib['Name'], object_alias)
            at += sheet
            front = unique(occurrences(data, _cstring('*Front'), at, end), 'Expected one native Front view')
            require(streams[HEADER].count(pack('<I', view_id) + _cstring(node.attrib['Name'])) == 1,
                    'View ownership differs between the geometry and header')
            reference = owned_view(data, at, front, node, object_alias, alias, models, refs, first=not views)
            views.append({'sheet': name, 'view': node.attrib['Name'], 'view_id': view_id, 'front_at': front, **reference})
    require(Counter(view['occurrence_id'] for view in views) == Counter(refs.keys()) and
            {view['leaf'] for view in views} == {model.dependency.path.name for model in models.values()},
            'Native model views and indexed occurrences do not match')
    return {'active_sheet': selected, 'indexed_model_sentinel': root_title,
            'header_order': [row.title for row in dependencies], 'manager_order': list(models),
            'models': {title: {'leaf': row.dependency.path.name, 'creation': row.dependency.creation,
                               'ordinal': row.config_ordinal, 'revision': row.revision, 'config_at': row.config_at}
                       for title, row in models.items()}, 'views': views}




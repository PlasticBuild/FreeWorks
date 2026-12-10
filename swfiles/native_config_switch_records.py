# SPDX-License-Identifier: LGPL-2.1-or-later
"""Select a stored, resolved configuration of the measured native part family."""

from dataclasses import dataclass
import re
from struct import error as StructError, pack, pack_into, unpack_from
from xml.etree.ElementTree import ParseError
from xml.parsers import expat


HEADER = 'Contents/CMgrHdr2'
MANAGER = 'Contents/CMgr'
FEATURES = 'swXmlContents/Features'
KEYWORDS = 'swXmlContents/KeyWords'
DOC_CONTENT = 'SwDocContentMgr/SwDocContentMgrInfo'
DL_STAMP = '_DL_VERSION_17000/DLUpdateStamp'
ACTIVE_ATTRIBUTE = b'swMostRecentConfiguration'


@dataclass(frozen=True)
class Switch:
    saved: int
    selected: int
    configurations: dict
    header: object


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def cut_off(configuration):
    cut = configuration.features.get(42)
    return cut is not None and cut.suppressed


def native_scope(streams, selected_slot):
    """Bind both slot IDs and permit only an existing resolved stored target."""
    from swfiles.native_configured_cut_header import SLOTS, read_header
    from swfiles.native_named_configuration_records import config_records
    from swfiles.sldtree.configuration_objects import part_configuration_objects

    require(type(selected_slot) is int and selected_slot in range(3), 'Unmeasured selected configuration slot')
    try:
        _, saved, _, files = config_records(streams, FEATURES, 'PART', expected_slots=(0, 1, 2))
        configs = part_configuration_objects(streams)
        header = read_header(streams[HEADER])
        require(tuple(config.name for config in configs.values()) == SLOTS and header.active == saved
                and tuple(index for index, config in configs.items() if config.active) == (saved,) and len(files) == 1,
                'Native active configuration indexes disagree')
        for index, config in configs.items():
            expected = .018 if index == 1 else .012
            pad = config.features.get(34)
            require(pad is not None and not pad.suppressed and pad.parameters.keys() == {'D1'}
                    and abs(pad.parameters['D1'].value - expected) < 1e-12
                    and all(not row.parameters and (object_id == 42 or not row.suppressed)
                            for object_id, row in config.features.items() if object_id != 34),
                    'Unmeasured native configuration parameters')
        scope = Switch(saved, selected_slot, configs, header)
        feature_flags(streams[FEATURES], scope)
        return scope
    except (KeyError, ParseError, StructError) as error:
        raise ValueError('Missing measured native configuration records') from error


def feature_flags(data, scope):
    """Edit exact active literals while preserving all XML rows and formatting."""
    from swfiles.native_configured_cut_xml import ATTRIBUTE, CONFIG_PATH, MODEL_PATH, ROOT, START_TAG

    parser = expat.ParserCreate(namespace_separator='}')
    stack = []
    names = (scope.configurations[scope.saved].name, scope.configurations[scope.selected].name)
    configurations, models = {}, {}

    def start(tag, attributes):
        stack.append(tag)
        path = tuple(stack)
        if len(path) == 1:
            require(tag == ROOT and attributes.get('swVersion') == '17000', 'Unmeasured native Features XML')
        if path == CONFIG_PATH:
            slot = attributes.get('swID')
            require(slot not in configurations, 'Duplicate native XML configuration')
            configurations[slot] = attributes, parser.CurrentByteIndex
        elif path == MODEL_PATH:
            slot = attributes.get('swConfigurationId')
            require(slot not in models, 'Duplicate native XML model')
            models[slot] = attributes

    def refuse_doctype(*_args):
        raise ValueError('Unexpected native configuration document type')

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda _tag: stack.pop()
    parser.StartDoctypeDeclHandler = refuse_doctype
    try:
        parser.Parse(data, True)
    except expat.ExpatError as error:
        raise ValueError('Malformed native configuration XML') from error

    selected = str(scope.selected)
    require(configurations.keys() == models.keys() == {'0', '1', '2'}, 'Unexpected XML configuration roster')
    attributes, _ = configurations[selected]
    model = models[selected]
    require(attributes.get('swConfigurationNeedsUpdate') == 'NO' and attributes.get('swDefeatureConfiguration') == 'NO'
            and attributes.get('swModelRef') == model.get('id'),
            'Selected native configuration needs an authoring rebuild before Save As')
    stamp = model.get('swLastModifiedStamp', '')
    require(stamp.isascii() and stamp.isdecimal() and int(stamp) == scope.header.rows[scope.selected].save_stamp,
            'Selected native configuration has no matching model revision')
    if scope.saved == scope.selected:
        return data

    changes = []
    for slot, name, before, after in zip((scope.saved, scope.selected), names, (b'YES', b'NO'), (b'NO', b'YES'), strict=True):
        row, offset = configurations[str(slot)]
        require(row.get('swName') == name and row.get(ACTIVE_ATTRIBUTE.decode()) == before.decode(),
                'Native configuration identity changed')
        start_tag = START_TAG.match(data, offset)
        fields = [] if start_tag is None else [field for field in ATTRIBUTE.finditer(start_tag[0])
                                               if field['name'] == ACTIVE_ATTRIBUTE]
        require(len(fields) == 1, 'Unbound native active configuration field')
        field = fields[0]
        syntax = 'double' if field['double'] is not None else 'single'
        require(field[syntax] == before, 'Native active configuration field is not literal')
        start_offset, end_offset = field.span(syntax)
        changes.append((offset + start_offset, offset + end_offset, after))
    for start_offset, end_offset, after in sorted(changes, reverse=True):
        data = data[:start_offset] + after + data[end_offset:]
    return data


def header_flags(data, scope):
    from swfiles.native_configured_cut_header import read_header
    from swfiles.sldtree.configuration_objects import _Archive

    output = bytearray(data)
    for index in (scope.saved, scope.selected):
        archive = _Archive(data)
        row = scope.header.rows[index]
        archive.offset = row.start
        token, = archive.fields('<H')
        if token == 0xffff:
            schema, length = archive.fields('<HH')
            require(schema == 1 and archive.take(length) == b'dmConfigHeader_c', 'Unsupported configuration header owner')
        else:
            require(token == 0x8003, 'Unexpected configuration header alias')
        require(unpack_from('<I', data, archive.offset)[0] == int(index == scope.saved), 'Incorrect source header active flag')
        pack_into('<I', output, archive.offset, int(index == scope.selected))
    require(read_header(bytes(output)).active == scope.selected, 'Failed native active header rewrite')
    return bytes(output)


def keyword_state(data, scope):
    from swfiles.native_configured_cut_records import OFF_CUT, ON_CUT
    from swfiles.native_tall_depth import writer

    before, after = [scope.configurations[index] for index in (scope.saved, scope.selected)]
    initial, dest = [OFF_CUT if cut_off(config) else ON_CUT for config in (before, after)]
    require(data.count(initial) == 1, 'Native cut keyword differs from saved active parameters')
    depths = [config.features[34].parameters['D1'].value for config in (before, after)]
    return writer()['retarget_keywords'](data, *depths).replace(initial, dest)


def wide(value):
    data = value.encode('utf-16-le')
    return b'\xff\xfe\xff' + bytes([len(data) // 2]) + data


def declare(name):
    return pack('<3H', 0xffff, 1, len(name)) + name


def row_stamp(history, object_id, name, displacement):
    from swfiles.sldtree.archive import read_names

    candidates = [row for row in read_names(history) if row.object_id == object_id and row.value == name]
    require(len(candidates) == 1, 'Missing active native feature stamp owner')
    stamp = candidates[0].offset + displacement
    require(history[stamp - 4:stamp] == b'\xff' * 4 and history[stamp + 8:stamp + 10] == b'\x02\x00',
            'Unrecognized active native feature stamp')
    return pack('<I', object_id) + history[stamp:stamp + 8]


def manager_tail(data, before, after, before_cut, after_cut):
    entry = declare(b'suObList') + bytes(2)
    require(data.count(entry) == 1, 'Unbound native manager active feature list')
    count_offset = data.index(entry) + len(entry)
    original_count = 1 if before_cut else 2
    selected_count = 1 if after_cut else 2
    ids = ((34, 'Boss-Extrude1', 159), (42, 'Cut-Extrude1', 157))
    old_rows = pack('<I', original_count) + b''.join(row_stamp(before, *owner) for owner in ids[:original_count])
    require(data.startswith(old_rows + bytes(8) + pack('<I', 1), count_offset),
            'Native manager active object list disagrees with history/suppression')
    new_rows = pack('<I', selected_count) + b''.join(row_stamp(after, *owner) for owner in ids[:selected_count])
    return data[:count_offset] + new_rows + data[count_offset + len(old_rows):]


def manager_suffix(active, index):
    if index == 0:
        return bytes.fromhex('0400 03000000 0300') + (b'\x04\x00' if active == 0 else b'')
    if active == 1 and index == 1 or active == 2 and index == 2:
        return b'\x04\x00'
    return b''


def canonical_manager_row(data, name, is_active, stamp):
    """Decode position-sensitive record headers while preserving the saved view."""
    visual = declare(b'moVisualProperties_c')
    linked = declare(b'moLinkedAtomIdNode_c')
    visual_at = len(wide(name)) + 24
    visual_token = visual if is_active else b'\x07\x80'
    linked_token = linked if is_active else b'\x09\x80'
    tail_link = pack('<I', 101) + linked_token + pack('<I', 101)
    require(data[visual_at:visual_at + len(visual_token)] == visual_token and data.count(tail_link) == 1,
            'Unmeasured native configuration view or loaded-body map')
    linked_at = data.index(tail_link) + 4
    active_at = linked_at - 591
    require(data[active_at - 12:active_at] == bytes(12)
            and data[active_at:active_at + 7] == bytes([int(not is_active)]) + bytes(6)
            and unpack_from('<I', data, linked_at - 460)[0] == stamp,
            f'Unexpected saved active or revision field for {name}')
    # Put both object headers in their known class-reference form. The caller
    # may reintroduce the declarations where the selected row moves to first.
    row = data[:linked_at] + b'\x09\x80' + data[linked_at + len(linked_token):]
    row = row[:visual_at] + b'\x07\x80' + row[visual_at + len(visual_token):]
    linked_at -= len(visual_token) - 2
    return row, visual_at, linked_at


def reorder_manager(streams, scope):
    data = streams[MANAGER]
    prefix = declare(b'moConfigurationMgr_c')
    first_declared = declare(b'moPartConfiguration_c') + declare(b'moNodeName_c')
    later_alias = bytes.fromhex('0380 0580')
    ext_objects = declare(b'moExtObject_c')
    require(data.startswith(prefix) and data.count(first_declared) == 1 and data.count(ext_objects) == 1,
            'Unmeasured native configuration manager object table')
    initial = data.index(first_declared)
    end = data.index(ext_objects)
    require(initial == 165 and end > initial, 'Unmeasured native manager frame')
    positions = {}
    for slot, config in scope.configurations.items():
        row_prefix = wide(config.name) + bytes(7) + b'\x40' + pack('<I', slot) + bytes(1) + b'\x02\x00\x00'
        require(data.count(row_prefix, initial, end) == 1, 'Ambiguous native manager configuration row')
        positions[slot] = data.index(row_prefix, initial, end)
    ordered = (scope.saved, *(i for i in range(3) if i != scope.saved))
    chosen = (scope.selected, *(i for i in range(3) if i != scope.selected))
    require(list(ordered) == sorted(positions, key=positions.get), 'Unexpected native manager configuration ordering')
    next_rows = [positions[slot] - len(later_alias) for slot in ordered[1:]] + [end]
    suffix = bytes(4)
    numbered_rows = {}
    for position, (slot, stop) in enumerate(zip(ordered, next_rows, strict=True)):
        start = positions[slot]
        tag = first_declared if position == 0 else later_alias
        require(data[start - len(tag):start] == tag, 'Unbound manager configuration class')
        terminal = manager_suffix(scope.saved, position)
        if position == 2:
            suffix = data[stop - 4:stop]
            require(unpack_from('<I', suffix) in ((4,), (5,)), 'Unmeasured manager enumeration stamp')
            stop -= 4
        require(data[stop - len(terminal) - 16:stop] == b'\xff' * 8 + bytes(8) + terminal,
                'Unrecognized part configuration row trailer')
        row = data[start:stop - len(terminal)]
        config = scope.configurations[slot]
        numbered_rows[slot] = canonical_manager_row(row, config.name, position == 0,
                                                    scope.header.rows[slot].save_stamp)

    output = [data[:initial]]
    for position, slot in enumerate(chosen):
        row, visual_at, linked_at = numbered_rows[slot]
        row = bytearray(row)
        row[linked_at - 591] = int(position != 0)
        if position == 0:
            row[linked_at:linked_at + 2] = declare(b'moLinkedAtomIdNode_c')
            row[visual_at:visual_at + 2] = declare(b'moVisualProperties_c')
        output.extend((first_declared if position == 0 else later_alias, row, manager_suffix(scope.selected, position)))
    original = streams[f'Contents/Config-{scope.saved}-ResolvedFeatures']
    selected = streams[f'Contents/Config-{scope.selected}-ResolvedFeatures']
    tail = manager_tail(data[end:], original, selected,
                        cut_off(scope.configurations[scope.saved]), cut_off(scope.configurations[scope.selected]))
    output.extend((suffix, tail))
    return b''.join(output)


def external_active_name(data, scope):
    declaration = b'\xff\xff\x00\x00\x0f\x00su_CStringArray'
    require(data.startswith(b'\xff\xff\x01\x00\x0e\x00moBCModeInfo_c') and data.count(declaration) == 1,
            'Unmeasured native document content manager')
    context = pack('<I', 3) + b''.join(wide(scope.configurations[slot].name) + pack('<I', slot)
                                     for slot in (2, 0, 1))
    old = wide(scope.configurations[scope.saved].name)
    new = wide(scope.configurations[scope.selected].name)
    at = data.index(declaration) - len(old)
    require(data[at - len(context):at] == context and data[at:at + len(old)] == old,
            'Unbound native selected document content record')
    return data[:at] + new + data[at + len(old):]


def stamp_changes(data, scope):
    old, new = [scope.header.rows[index].save_stamp for index in (scope.saved, scope.selected)]
    stamps, display = data['ModelStamps'], data[DL_STAMP]
    require(len(stamps) == 12 and unpack_from('<I', stamps, 4) == (old,)
            and any(display == pack('<IH', row.save_stamp, 0) for row in scope.header.rows),
            'Unmeasured model or display cache stamp')
    return {'ModelStamps': stamps[:4] + pack('<I', new) + stamps[8:]}


def replacements_for(streams, xt, selected_slot, *, presentation=True):
    from swfiles.native_configured_cut_records import tools, validate_partitions

    scope = native_scope(streams, selected_slot)
    _, graph = tools()
    validate_partitions(streams, xt, graph, scope)
    if scope.saved == scope.selected:
        return {}
    result = {HEADER: header_flags(streams[HEADER], scope), FEATURES: feature_flags(streams[FEATURES], scope),
              'Header2': streams[f'Contents/Config-{selected_slot}-ModelHeader'],
              KEYWORDS: keyword_state(streams[KEYWORDS], scope)}
    if presentation:
        result[MANAGER] = reorder_manager(streams, scope)
        result[DOC_CONTENT] = external_active_name(streams[DOC_CONTENT], scope)
        result.update(stamp_changes(streams, scope))
        for name in ('Preview', 'PreviewPNG'):
            key = f'Config-{selected_slot}-{name}'
            if key in streams:
                result[name] = streams[key]
    observed = native_scope({**streams, **result}, selected_slot)
    require(observed.saved == selected_slot, 'Rewritten native selection did not survive typed readback')
    return {key: data for key, data in result.items() if streams[key] != data}


def write(archive, target, xt, selected_slot):
    from swfiles.native_configured_cut_records import tools

    codec, _ = tools()
    original = {name: row.expanded for name, row in archive.streams.items()}
    changes = replacements_for(original, xt, selected_slot)
    output = codec['rewrite_archive'](archive, changes, relocate=True) if changes else archive.data
    observed = codec['parse_archive'](output)
    require({key: row.expanded for key, row in observed.streams.items()} == {**original, **changes},
            'Configuration switch archive failed exact stream readback')
    with target.open('xb') as destination:
        destination.write(output)

# SPDX-License-Identifier: LGPL-2.1-or-later
"""Toggle the measured active cut using qualified native state carriers."""

from base64 import b85decode
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from math import isclose
from pathlib import Path
from runpy import run_path
from struct import error as StructError, pack, pack_into, unpack_from
import json
from xml.etree.ElementTree import ParseError
from zlib import decompress, decompressobj, error as ZlibError

from .native_configured_cut_header import merge_active_cmgr_header
from .native_configured_cut_history import normalized_digest
from .native_configured_cut_xml import merge_active_features


HERE = Path(__file__).resolve().with_name("native_trial")
OBJECTS = 'Contents/CnfgObjs'
KEYWORDS = 'swXmlContents/KeyWords'
FEATURES = 'swXmlContents/Features'
CONFIG_MANAGER_HEADER = 'Contents/CMgrHdr2'
TAG = 'Contents/Config-'
SLOTS = ('Default', 'Tall', 'Blank')
CORE_SUFFIXES = ('', '-ResolvedFeatures', '-Partition')
GLOBAL_VIEW = ('Contents/CMgr', CONFIG_MANAGER_HEADER, 'Contents/DisplayLists', 'Header2', 'ModelStamps',
               '_DL_VERSION_17000/DLUpdateStamp', 'Preview', 'PreviewPNG', FEATURES)
ACTIVE_VIEW_SUFFIXES = ('-LWDATA', '-ModelHeader')
ON_CUT = b'<Extrusion id="42" Name="Cut-Extrude1" Dissectable="true" DissectableChildren="35" DissectableRoot="true"/>'
OFF_CUT = b'<Extrusion id="42" Name="Cut-Extrude1" Type="Cut-Extrude"/>'
DRIVE_OWNERS = {26: 'Sketch1', 34: 'Boss-Extrude1', 35: 'Sketch2', 42: 'Cut-Extrude1'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def near(a, b):
    return isclose(a, b, abs_tol=1e-12, rel_tol=1e-12)


@dataclass(frozen=True)
class Scope:
    slot: int
    name: str
    suppressed: bool
    depth_m: float
    configurations: dict


@lru_cache(maxsize=1)
def tools():
    archive = run_path(str(HERE / 'standalone-feature-writer.py'))
    graph = run_path(str(HERE / 'parasolid-13006-graph.py'))
    return archive, graph


@lru_cache(maxsize=1)
def captured():
    manifest = json.loads((HERE / 'active-cut-toggle-records-clean.json').read_text(encoding='utf-8'))
    require(manifest['schema'] == 1, 'Unsupported native suppression asset version')
    return manifest


@lru_cache(maxsize=1)
def admitted_normalized_histories():
    manifest = json.loads((HERE / 'active-cut-normalized-history.json').read_text(encoding='utf-8'))
    require(manifest['schema'] == 1, 'Unsupported normalized native history asset version')
    return manifest['histories']


def matches_history(history, scope, file_path, read_names):
    state = f'{scope.slot}:{int(scope.suppressed)}'
    if sha256(history).hexdigest() in captured()['admitted_history'][state]:
        return True
    if scope.slot == 1 and scope.suppressed:
        from .native_configured_tall_depth_records import HISTORY_FINGERPRINTS, suppressed_tall_history_fingerprint

        try:
            if suppressed_tall_history_fingerprint(history, scope.depth_m) in HISTORY_FINGERPRINTS:
                return True
        except ValueError:
            pass
    return normalized_digest(history, file_path, read_names) in admitted_normalized_histories()[state]


def key_for(scope, suffix=''):
    return TAG + str(scope.slot) + suffix


def native_scope(streams, expected_name=None):
    """Return the admitted active configuration and its actual native cut state."""
    from swfiles.native_named_configuration_records import config_records
    from swfiles.sldtree.archive import read_names, read_scalars
    from swfiles.sldtree.configuration_objects import part_configuration_objects

    try:
        configs = part_configuration_objects(streams)
        xml_slots, slot, _, files = config_records(streams, FEATURES, 'PART', expected_slots=(0, 1, 2))
        require(tuple(conf.name for conf in configs.values()) == SLOTS
                and tuple(item[0] for item in xml_slots.values()) == SLOTS and len(files) == 1
                and configs[slot].active, 'Native XML and binary indexes must agree on Default, Tall and Blank')
        conf = configs[slot]
        require(expected_name is None or conf.name == expected_name, 'The saved active configuration changed')
        cut = conf.features.get(42)
        suppressed = cut is not None and cut.suppressed
        for i, sibling in configs.items():
            kinds = sibling.features
            require(34 in kinds and not kinds[34].suppressed and kinds[34].parameters.keys() == {'D1'}
                    and all(ident in ({2, 5, 26, 34, 35, 42} if i == 2 else {34, 42}) for ident in kinds)
                    and all(not row.parameters and (ident == 42 or not row.suppressed)
                            for ident, row in kinds.items() if ident != 34),
                    'Unexpected feature overrides in the measured three-slot model')
            depth_m = kinds[34].parameters['D1'].value
            if slot == i == 1 and suppressed:
                require(.012 < depth_m < .05, 'Tall Pad depth is outside the measured solid layout')
            else:
                require(near(depth_m, .018 if i == 1 else .012), 'Unexpected sibling or enabled Tall Pad depth')
        scope = Scope(slot, conf.name, suppressed, conf.features[34].parameters['D1'].value, configs)
        history = streams[key_for(scope, '-ResolvedFeatures')]
        require(streams[key_for(scope, '-ModelHeader')] == streams['Header2'],
                'Active cut history or header is outside the measured native layout')
        (file_record,) = files.values()
        require(matches_history(history, scope, file_record.attrib['swPath'], read_names),
                'This native history is outside the measured suppression layouts')
        names = read_names(history)
        owners = {name.object_id: name.value for name in names if name.object_id in DRIVE_OWNERS}
        require(owners == DRIVE_OWNERS, 'Native rectangle, Pad, bore and cut identities changed')
        drives = [entry.value for entry in read_scalars(history, names) if entry.object_id == 29]
        require(len(drives) == 1 and near(drives[0], scope.depth_m), 'Active Pad history differs from its native override')
        require(streams[KEYWORDS].count(OFF_CUT if suppressed else ON_CUT) == 1,
                'Active cut keyword record disagrees with the override')
        return scope
    except (KeyError, TypeError, IndexError, ParseError, StructError) as exc:
        raise ValueError('Missing or unrecognized native configuration records') from exc


def override_payload(stream, scope, expected_suppressed):
    conf = scope.configurations[scope.slot]
    old_cut = conf.features.get(42)
    out = bytearray(stream)
    old_pad = conf.features[34]
    if old_cut is None:
        require(expected_suppressed and scope.slot in (0, 1), 'Expected an existing native cut override in this slot')
        count_at = 0 if scope.slot == 0 else old_pad.state_offset - 4
        insertion = old_pad.parameters['D1'].offset + 62
        require(unpack_from('<H', out, count_at)[0] == 1
                and out[insertion:insertion + 10] == bytes(2) + b'\xff\xfe\xff\x00' * 2,
                'Unexpected native cut override list terminator')
        pack_into('<H', out, count_at, 2)
        out[insertion:insertion] = pack('<HIIIH24xI10x', 0x8001, 1, 42, 0, 0, 0)
    else:
        at = old_cut.state_offset
        require(out[at - 2:at] == b'\x01\x80' and unpack_from('<IIIH', out, at) == (int(scope.suppressed), 42, 0, 0)
                and unpack_from('<I', out, at + 38)[0] in (0, 1), 'Unexpected native cut override record')
        pack_into('<I', out, at, int(expected_suppressed))
        if not expected_suppressed:
            pack_into('<I', out, at + 38, 1)
    return bytes(out)


def geometry(payload, xt, graph, depth, suppressed):
    require(len(payload) >= 36 and payload[4:20] == graph['ZLB_GUID'], 'Missing native primary Parasolid frame')
    length, size, packed = (unpack_from('<I', payload, 0)[0], *unpack_from('<II', payload, 20))
    require(0 < packed <= 200000 and 0 < size <= 200000 and length == packed + 32 and length + 4 <= len(payload)
            and payload[28 + packed:length + 4] == bytes(8), 'Unexpected native primary frame')
    inflater = decompressobj()
    received = inflater.decompress(payload[28:28 + packed], size + 1)
    require(inflater.eof and not inflater.unused_data and len(received) == size,
            'Native primary frame expansion disagrees with its header')
    solid = graph['decode'](xt, received)
    counts = {kind: sum(row.kind == kind for row in solid.nodes.values()) for kind in (12, 14, 29, 31, 51)}
    require(solid.encode(xt) == received and counts == {12: 1, 14: 6 if suppressed else 7, 29: 8,
                                                      31: 0 if suppressed else 2, 51: 0 if suppressed else 1},
            'Native part shape differs from the measured suppressed or through-cut body')
    points = [solid.value(node, 'pvec') for node in solid.nodes.values() if node.kind == 29]
    for coordinate, limit in enumerate((.030, .020, depth)):
        observed = [item[coordinate] for item in points]
        require(near(min(observed), 0.) and near(max(observed), limit)
                and all(near(value, 0.) or near(value, limit) for value in observed),
                'Native rectangular body extent changed')
    for node in solid.nodes.values():
        if node.kind in (31, 51):
            point = solid.value(node, 'centre' if node.kind == 31 else 'pvec')
            require(near(point[0], .015) and near(point[1], .010) and near(solid.value(node, 'radius'), .003),
                    'Native through bore centre or radius changed')


def validate_partitions(streams, xt, graph, scope):
    """Check every saved body against its own typed Pad and Cut overrides."""
    for slot, configuration in scope.configurations.items():
        pad = configuration.features[34].parameters['D1'].value
        cut = configuration.features.get(42)
        partition = f'{TAG}{slot}-Partition'
        try:
            geometry(streams[partition], xt, graph, pad, cut is not None and cut.suppressed)
        except (KeyError, TypeError, ValueError, StructError, ZlibError) as exc:
            raise ValueError(f'Native {configuration.name} partition disagrees with its configuration: {exc}') from exc


def replacements_for(streams, xt, graph, scope, target_suppressed, *, mode='views'):
    require(type(target_suppressed) is bool and mode in ('core', 'views'), 'Unsupported native suppression request')
    validate_partitions(streams, xt, graph, scope)
    if scope.suppressed == target_suppressed:
        return {}
    reference = captured()['records'][f'{scope.slot}:{int(target_suppressed)}']
    keys = [key_for(scope, suffix) for suffix in CORE_SUFFIXES]
    if mode == 'views':
        keys += [key_for(scope, suffix) for suffix in ACTIVE_VIEW_SUFFIXES] + list(GLOBAL_VIEW)
    replacements = {key: decompress(b85decode(reference[key])) for key in keys}
    if mode == 'views':
        replacements[FEATURES] = merge_active_features(streams[FEATURES], replacements[FEATURES], scope.slot)
        replacements[CONFIG_MANAGER_HEADER] = merge_active_cmgr_header(
            streams[CONFIG_MANAGER_HEADER], replacements[CONFIG_MANAGER_HEADER], scope.slot)
    replacements[OBJECTS] = override_payload(streams[OBJECTS], scope, target_suppressed)
    initial, updated = (OFF_CUT, ON_CUT) if scope.suppressed else (ON_CUT, OFF_CUT)
    replacements[KEYWORDS] = streams[KEYWORDS].replace(initial, updated)
    updated = {**streams, **replacements}
    observed = native_scope(updated, scope.name)
    require(observed.slot == scope.slot and observed.suppressed == target_suppressed,
            'The requested active native state failed typed readback')
    validate_partitions(updated, xt, graph, observed)
    for number in observed.configurations.keys() - {scope.slot}:
        old, new = scope.configurations[number], observed.configurations[number]
        semantic = lambda item: {ident: (row.suppressed, {name: field.value for name, field in row.parameters.items()})
                                 for ident, row in item.features.items()}
        require(old.name == new.name and old.active == new.active and semantic(old) == semantic(new),
                'A sibling configuration override changed')
    return replacements


def write(archive, target, xt, expected_suppressed, *, depth_m=None, mode='views', codecs=None):
    """Write a staged copy with one measured active cut suppression change."""
    repacker, graph = tools() if codecs is None else codecs
    streams = {name: row.expanded for name, row in archive.streams.items()}
    scope = native_scope(streams)
    if scope.slot == 1 and not expected_suppressed and not near(scope.depth_m, .018):
        raise ValueError('The supported enabled Tall history uses an 18 mm Pad')
    changes = replacements_for(streams, xt, graph, scope, expected_suppressed, mode=mode)
    if depth_m is not None and not near(depth_m, scope.depth_m):
        require(scope.slot == 1 and expected_suppressed, 'Combined depth editing needs the measured suppressed Tall layout')
        from .native_configured_tall_depth_records import retarget_suppressed_tall

        changes.update(retarget_suppressed_tall({**streams, **changes}, xt, scope.depth_m, depth_m))
        updated = {**streams, **changes}
        observed = native_scope(updated, scope.name)
        require(near(observed.depth_m, depth_m), 'Changed Tall Pad depth did not persist')
        validate_partitions(updated, xt, graph, observed)
    result = repacker['rewrite_archive'](archive, changes, relocate=True) if changes else archive.data
    observed = repacker['parse_archive'](result)
    require({name: member.expanded for name, member in observed.streams.items()} == {**streams, **changes},
            'Repacked suppression archive failed exact readback')
    with Path(target).open('xb') as output:
        output.write(result)

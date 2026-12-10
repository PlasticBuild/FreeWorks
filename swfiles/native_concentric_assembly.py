# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the measured concentric joint with its original editable components."""

from dataclasses import replace
from hashlib import sha256
import json
from math import isclose
from pathlib import Path, PureWindowsPath
import re
from struct import pack_into, unpack_from

from . import native_concentric_mates
from .native_complex_assembly_records import (
    CONFIG, HEADER, MANAGER, MATES, TREE, bindings, codecs, compact_streams, replace_unique, require, wide, xml_attr,
)


MARKER = 'FreeWorksNativeConcentricAssembly'


def _source(body):
    return Path(body.FwSourceFile).resolve(strict=True)


def _digest(data):
    return sha256(data).hexdigest()


def _pose(placement):
    return [*placement.Base, *placement.Rotation.Q]


def remember(doc, path, links, mate):
    """Record the exact source bundle and accepted component placements."""
    from .native_export import _combined_fillet_dimensions

    try:
        pattern = links[mate.references[0].component].LinkedObject
        dimensions = _combined_fillet_dimensions(pattern, driving_cut=True, instances=pattern.Tip.Base[0].BaseFeature.Occurrences)
        source = Path(path).resolve()
        members = {}
        for reference in mate.references:
            link = links[reference.component]
            part = _source(link.LinkedObject)
            require(part.parent == source.parent and part.name.casefold() == reference.part.name.casefold(),
                    'Expected the two adjacent part sources')
            members[reference.component] = dict(sha256=_digest(part.read_bytes()), pose=_pose(link.Placement))
        state = dict(source=_digest(source.read_bytes()), parts=members, dimensions=dimensions)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return
    doc.Meta = {**doc.Meta, MARKER: json.dumps(state, sort_keys=True)}


def _portable(payload, title):
    """Use relative sibling records without changing mate or occurrence identity."""
    reader, build = codecs()
    archive = reader['parse_archive'](payload)
    streams = {name: record.expanded for name, record in archive.streams.items()}
    require(not any(re.match(r'Contents/Config-(?!0(?:-|$))\d+(?:-|$)', name) for name in streams),
            'The native concentric assembly writer needs a single configuration')
    files, models, references = bindings(streams[TREE])
    original = {key: files[key].attrib['swPath'] for key in ('3', '6', '9')}
    leaves = {key: PureWindowsPath(path).name for key, path in original.items()}
    require(leaves['3'].casefold() == title.casefold() and len(set(leaves.values())) == len(leaves),
            'Keep the original native assembly and distinct companion names')
    if original == leaves:
        return payload

    result = compact_streams(streams)
    config = result[CONFIG]
    boundary = unpack_from('<I', config, 18)[0] + 22
    require(22 <= boundary <= len(config)-4 and unpack_from('<I', config, boundary)[0] == len(config)-boundary-4,
            'The native assembly configuration length does not match its records')
    owner, relative = wide(original['3']), wide(leaves['3'])
    require(owner not in config[boundary:], 'Unexpected assembly owner reference in the configuration tail')
    prefix = bytearray(replace_unique(config[:boundary], owner, relative, CONFIG))
    pack_into('<I', prefix, 18, len(prefix)-22)
    result[CONFIG] = bytes(prefix) + config[boundary:]
    for stream, keys in ((MANAGER, ('3', '6', '9')), (HEADER, ('3', '6', '9')), (MATES, ('6', '9'))):
        for key in keys:
            data = result[stream]
            path, leaf = wide(original[key]), wide(leaves[key])
            if data.count(path) == 1:
                result[stream] = replace_unique(data, path, leaf, stream)
            else:
                require(path not in data and data.count(leaf) == 1,
                        f'Expected the original or relative owner in {stream}')
    for key, path in original.items():
        result[TREE] = xml_attr(result[TREE], b'swFile', key, b'swPath', path, leaves[key])
    saved = build(result)
    require({name: record.expanded for name, record in reader['parse_archive'](saved).streams.items()} == result,
            'The portable assembly failed archive readback')
    resolved, out_models, out_refs = bindings(result[TREE])
    require(all(resolved[key].attrib['swPath'] == leaf for key, leaf in leaves.items())
            and all(out_models[key].attrib == model.attrib for key, model in models.items())
            and all(out_refs[key].attrib == row.attrib for key, row in references.items()),
            'The portable assembly changed native component identities or placements')
    return saved


def write(doc, target, published):
    import FreeCAD as App
    from swstyle import asmcore

    from .native_export import _combined_fillet_dimensions, _same_solid
    from .native_patterned_cut_layout import Layout
    from .native_patterned_cut_radius_records import rewrite
    from .sldtree.container import read_streams

    state = json.loads(doc.Meta[MARKER])
    source = Path(doc.Meta['FreeWorksSource']).resolve(strict=True)
    require(published is not None and published.name.casefold() == source.name.casefold()
            and published.parent.resolve() != source.parent,
            'Save the concentric assembly with its original name in a different folder')
    original = source.read_bytes()
    require(_digest(original) == state['source'], 'The native assembly changed after Open')
    _, streams = read_streams(original)
    mate = native_concentric_mates.decode(streams.get(MATES, b''))
    require(mate is not None, 'Expected the original typed concentric mate')

    assembly = asmcore.assembly_of(doc)
    require(assembly is not None and assembly.Placement.isIdentity() and not assembly.ExpressionEngine,
            'Keep the original assembly at the document origin')
    components = asmcore.components(assembly)
    expected = {item.component.rpartition('-')[0] + '<' + item.component.rpartition('-')[2] + '>': item
                for item in mate.references}
    require(len(components) == 2 and {link.Label for link in components} == expected.keys(),
            'Keep the two original concentric component instances')
    links = {expected[link.Label].component: link for link in components}
    joint_group = asmcore.joint_group(assembly)
    ground = [item for item in joint_group.Group if hasattr(item, 'ObjectToGround')]
    mates = [item for item in joint_group.Group if item not in ground]
    require(len(ground) == len(mates) == 1 and ground[0].ObjectToGround == links[mate.references[0].component],
            'Keep the original grounded patterned component and its single concentric mate')
    joint, = mates
    held = {(ref[0], ref[1][0]) for ref in (joint.Reference1, joint.Reference2) if ref[1]}
    native = {native_concentric_mates._cylinder_face(links[ref.component], ref) for ref in mate.references}
    require(joint.Label == mate.name and asmcore.mate_type(joint) == 'Concentric'
            and not joint.ExpressionEngine and joint.Offset1.isIdentity() and joint.Offset2.isIdentity()
            and held == native and asmcore.satisfied(joint), 'Keep the solved concentric mate on the original faces')

    part_inputs = []
    for reference in mate.references:
        component = links[reference.component]
        body = component.LinkedObject
        part = _source(body)
        before = state['parts'][reference.component]
        part_data = part.read_bytes()
        require(part.parent == source.parent and part.name.casefold() == reference.part.name.casefold()
                and _digest(part_data) == before['sha256'] and body.Placement.isIdentity()
                and component.ScaleVector == App.Vector(1, 1, 1) and component.Visibility and not component.ExpressionEngine
                and all(isclose(a, b, rel_tol=0, abs_tol=1e-7) for a, b in zip(_pose(component.Placement), before['pose'], strict=True)),
                'Keep the original adjacent component files and stored placements')
        part_inputs.append((body, part, part_data))
    (pattern, pattern_file, pattern_data), (pin, pin_file, pin_data) = part_inputs
    require(_same_solid(pin, pin_file), 'The original pin cannot change in this assembly layout')
    occurrences = int(pattern.Tip.Base[0].BaseFeature.Occurrences)
    measurements = _combined_fillet_dimensions(pattern, driving_cut=True, instances=occurrences)
    require(all(isclose(a, b, rel_tol=0, abs_tol=1e-7) for a, b in zip(measurements, state['dimensions'], strict=True)),
            'Keep the bore positions, pitch and part dimensions while changing the assembly pattern count')
    outer, depth, x, y, radius, pitch, fillet = measurements
    layout = Layout(*(value/1000 for value in (outer, depth, x, y, pitch, fillet)))
    part_target = target.with_name(pattern_file.name)
    part_target.write_bytes(rewrite(pattern_data, radius, layout, instances=occurrences))
    require(_same_solid(pattern, part_target), 'The saved concentric component does not match its editable tree')
    target.with_name(pin_file.name).write_bytes(pin_data)
    output = _portable(original, published.name)
    _, saved_streams = read_streams(output)
    saved_mate = native_concentric_mates.decode(saved_streams.get(MATES, b''))
    references = tuple(replace(reference, part=PureWindowsPath(reference.part.name)) for reference in mate.references)
    require(saved_mate == replace(mate, references=references),
            'The portable assembly did not retain the original mate')
    require(source.read_bytes() == original and all(part.read_bytes() == data for _, part, data in part_inputs),
            'An original assembly component changed during Save As')
    target.write_bytes(output)

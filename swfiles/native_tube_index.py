# SPDX-License-Identifier: LGPL-2.1-or-later
"""Owned document titles and active dimension indexes of the four-configuration tube."""
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite
from pathlib import PureWindowsPath
import re
from struct import unpack_from
from xml.etree.ElementTree import fromstring
from xml.sax.saxutils import escape, quoteattr

from .native_body_position import KEYWORDS, require
from .native_configured_part_index import _stored_header_matches
from .native_corner_mirror_labels import _declaration, _string
from .native_file_title_metadata import property_spans
from .native_stepped_pad_identity import FILE_INFO, INDEX, MANAGER, _appearance, _attribute, _config, _handle
from .native_stepped_pad_properties import _CURRENT, rewrite_properties


_NAMES = ("100mm", "Default", "Default_New2", "Default_New3")
_OWNERS = (("Sketch", "23", "Sketch1", ("D1", "D2", "D3")),
           ("Extrusion", "38", "Boss-Extrude1", ("D1",)))


def _formatted(value):
    require(isfinite(value) and value > 0, "Invalid configured tube dimension")
    return format(Decimal(str(value)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP).normalize(), "f")


def retarget_keywords(data, before_mm, after_mm):
    """Replace exactly the four indexed dimensions belonging to the active sketch and Pad."""
    require(len(before_mm) == len(after_mm) == 4 and data.startswith(b'\x86<?xml '),
            "Unrecognized tube keyword index")
    root = fromstring(data[1:])
    require(root.tag == "Keywords" and [(r.get("id"), r.get("Name")) for r in root.findall("Configuration")]
            == [(str(i), n) for i,n in enumerate(_NAMES)] and
            {(r.tag, r.get("id")) for r in root if len(r)} == {(tag, oid) for tag, oid, _, _ in _OWNERS},
            "Unexpected tube keyword configuration or feature roster")
    offsets = []
    position = 0
    for tag, oid, name, drivers in _OWNERS:
        rows = [r for r in root if r.tag == tag and r.get("id") == oid]
        require(len(rows) == 1 and rows[0].get("Name") == name and len(rows[0]) == len(drivers)
                and {(d.tag, d.get("Name")) for d in rows[0]} == {("Dimension", n) for n in drivers},
                "Ambiguous indexed tube feature or dimension")
        anchor = f'<{tag} id="{oid}" Name="{name}"'.encode()
        require(data.count(anchor) == 1, "Ambiguous tube dimension XML owner")
        start = data.index(anchor)
        end = data.index(f'</{tag}>'.encode(), start)
        for driver in drivers:
            old = _formatted(before_mm[position]).encode()
            new = _formatted(after_mm[position]).encode()
            position += 1
            prefix = f'<Dimension Name="{driver}">'.encode()
            match = prefix + old + b'</Dimension>'
            require(data.count(match, start, end) == 1, "Tube keyword and native dimension disagree")
            at = data.index(match, start, end) + len(prefix)
            offsets.append((at, at + len(old), new))
    for start, end, replacement in sorted(offsets, reverse=True):
        data = data[:start] + replacement + data[end:]
    return data


def retarget_bom(data, old_slot, new_slot, previous_stem):
    """Change the native BOM display when activating a different stored configuration."""
    require(old_slot in range(4) and new_slot in range(4), "Unknown tube billing configuration")
    def value(slot):
        return previous_stem if slot == 0 else _NAMES[slot]
    aliases = {f"{name}({name.removeprefix('SW-')})": pid for name, pid in _CURRENT.items()}
    start, end, previous = property_spans(data, _CURRENT, dictionary_aliases=aliases)["SW-BOM Part Number"]
    require(previous == value(old_slot), "Custom tube BOM part-number mode")
    return data[:start] + escape(value(new_slot)).encode() + data[end:]


def _index_identity(data):
    root = fromstring(data)
    require(root.get("swVersion") in ("9000", "17000") and root.get("swObjCount") == "9",
            "Unexpected tube document generation")
    file, = root.findall("./{*}swHeader/{*}swFile")
    models = root.findall("./{*}swModelList/{*}swModel")
    configs = root.findall("./{*}swConfigurationList/{*}swConfiguration")
    ext, = root.findall("./{*}swExtFeatureList")
    attributes = (("swConfigurationId", "swConfigurationName"), ("swID", "swName"))
    for nodes, (id_key, name_key) in zip((models, configs), attributes):
        require([(n.get(id_key), n.get(name_key)) for n in nodes] == [(str(i), n) for i,n in enumerate(_NAMES)],
                "Unexpected tube configuration identity")
    path = file.attrib["swPath"]
    current = PureWindowsPath(path)
    previous = configs[0].attrib["swReference"]
    require(file.get("id") == "3" and file.get("swDocType") == "PART" and current.stem and previous
            and current.suffix.casefold() == ".sldprt" and len(ext) == 0 and ext.get("swObjCount") == "0",
            "Unknown tube file or external feature reference")
    require(len({file.get("id"), *(m.get("id") for m in models), *(c.get("id") for c in configs)}) == 9
            and all(n.get("id") for n in (*models, *configs)), "Ambiguous tube index object IDs")
    for m, c in zip(models, configs):
        require(not len(m) and m.get("swFileRef") == "3" and m.get("id") == c.get("swModelRef")
                and c.get("swReference") == previous and m.get("swName") in (current.stem, path),
                "Tube model ownership or document name disagrees")
    active, = [i for i, c in enumerate(configs) if c.get("swMostRecentConfiguration") == "YES"]
    return current, previous, path, active, models, configs, root.get("swVersion") == "9000"


def _indexed_names(data, tag, rows, attribute, new):
    elements = list(re.finditer(rb'<' + tag.encode() + rb'(?=[\s/>])[^>]*>', data))
    require(len(elements) == len(rows), "Unexpected number of indexed file references")
    for row, element in reversed(list(zip(rows, elements))):
        text = element.group()
        id_tag = (' id=' + quoteattr(row.attrib["id"])).encode()
        before = (' ' + attribute + '=' + quoteattr(row.attrib[attribute])).encode()
        after = (' ' + attribute + '=' + quoteattr(new)).encode()
        require(text.count(id_tag) == text.count(before) == 1, "Unrecognized indexed native document reference")
        data = data[:element.start()] + text.replace(before, after) + data[element.end():]
    return data


def _retained_slot(streams, prefix, slot):
    """A stale stored snapshot has its own historical filename and the same document creation stamp."""
    created, = unpack_from("<I", streams["ModelStamps"])
    header = streams[prefix + "-ModelHeader"]
    require(_stored_header_matches(header, _NAMES[slot], slot, created),
            "The retained tube snapshot refers to a different configuration")
    names = []
    for data in (header, streams[prefix + "-ResolvedFeatures"]):
        at = _declaration(data, b"moCStringHandle_c")
        path, alias = _string(data, at)
        stem, end = _string(data, alias + 2)
        leaf = PureWindowsPath(path)
        require(0x8000 <= int.from_bytes(data[alias:alias+2], "little") < 0xffff and
                leaf.suffix.casefold() == ".sldprt" and leaf.stem == stem and
                data[end:end+3] == b"\x02\x00\x00" and unpack_from("<I", data, end+3) == (created,),
                "The retained native tube snapshot belongs to another document")
        names.append((leaf,stem))
    require(names[0] == names[1], "The retained tube history and model header have different filenames")
    leaf, stem = names[0]
    _config(streams[prefix], stem, leaf, False, body_record=(101, 1))


def sibling_history_matches(original, exported, source_index, target_leaf, *, edited, slot=None):
    """A sibling may advance only its own document handle on the next Save As."""
    current, previous, _, active, _, configs, legacy = _index_identity(source_index)
    retained = slot is not None and slot != active and configs[slot].get("swConfigurationNeedsUpdate") == "YES"
    if legacy or retained or previous == current.stem or (target_leaf == current.name and not edited):
        return original == exported
    return _handle(original, previous, current) == exported


def rewrite_index(streams, slot, before_mm, after_mm, leaf, *, source_streams=None):
    """Return changed streams only. Slot dimensions are wall, height, width and Pad length in mm."""
    from .native_counterbore_pmi import PMI

    require(slot in range(4) and len(before_mm) == len(after_mm) == 4 and
            all(isfinite(x) and x > 0 for dims in (before_mm, after_mm) for x in dims),
            "Invalid tube configuration or driving dimensions")
    current, prior, path, active, models, configs, legacy = _index_identity(streams[INDEX])
    target = PureWindowsPath(leaf)
    require(target.name == leaf and target.suffix.casefold() == ".sldprt"
            and 0 < len(target.stem.encode("utf-16-le")) // 2 <= 90
            and not target.stem.endswith((" ", ".")) and all(ord(c) >= 32 and c not in '<>:"/\\|?*' for c in target.stem),
            "Choose a valid SOLIDWORKS part filename")
    edited = any(abs(x-y) > 1e-8 for x,y in zip(before_mm, after_mm, strict=True))
    result = {}
    if edited:
        if slot == active:
            result[KEYWORDS] = retarget_keywords(streams[KEYWORDS], before_mm, after_mm)
        if not legacy:
            from .native_tube_pmi import rewrite_pmi
            original = streams if source_streams is None else source_streams
            require(original[PMI] == streams[PMI], "Tube PMI changed before its native rows were resolved")
            result[PMI] = rewrite_pmi(original, slot, before_mm, after_mm)
    same = current.name == leaf
    if not same or (edited and prior != current.stem):
        members = [MANAGER, "Header2"]
        for i in range(4):
            prefix = f"Contents/Config-{i}"
            if prefix not in streams:
                continue
            if not legacy and i != active and configs[i].get("swConfigurationNeedsUpdate") == "YES":
                _retained_slot(streams, prefix, i)
                continue
            result[prefix] = _config(streams[prefix], prior, current, legacy, body_record=(101, 1))
            if not legacy:
                members.extend([prefix+"-ModelHeader", prefix+"-ResolvedFeatures"])
        for key in members:
            result[key] = _handle(streams[key], prior, current)
        if not legacy:
            result[MANAGER] = _appearance(result[MANAGER], current.stem, target.stem, offset=52)
        k = result.get(KEYWORDS, streams[KEYWORDS])
        require(k.startswith(b'\x86<?xml ') and fromstring(k[1:]).get("Name") == prior,
                "The tube keyword index belongs to another file")
        result[KEYWORDS] = _attribute(k, "Keywords", "Name", prior, current.stem)
        f = _attribute(streams[INDEX], "swFile", "swPath", path, leaf)
        f = _indexed_names(f, "swModel", models, "swName", leaf if same else target.stem)
        result[INDEX] = _indexed_names(f, "swConfiguration", configs, "swReference", current.stem)
        result[FILE_INFO] = rewrite_properties(streams[FILE_INFO], old_current=current.stem,
                                               previous_stem=prior if active == 0 else None,
                                               target_stem=target.stem, legacy=legacy)
    return {key: data for key, data in result.items() if streams[key] != data}


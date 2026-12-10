# SPDX-License-Identifier: LGPL-2.1-or-later
"""Append native annotation and search records for an obround Pocket's Pattern and Mirror."""
from decimal import Decimal, ROUND_HALF_UP
from math import isclose, isfinite
from struct import unpack_from
from uuid import UUID
from xml.etree.ElementTree import fromstring
from xml.sax.saxutils import escape

from .native_body_position import CONFIG, KEYWORDS, require
from .native_corner_mirror_labels import _declaration, _string as _config_string
from .native_corner_pattern_pitch_xml import update_indexed_pitch
from .native_counterbore_pmi import PMI, VALUE, caption_string
from .native_cylinder_2024_records import _length_format
from .native_obround_pmi_identity import _CONFIG, _OWNER_FIELD, _ROW_HEAD, _string
from .native_obround_pocket_annotations import _pack, localize_pmi
from .native_patterned_pmi import _database, _dimension, _record, read_hash_rows
from .sldtree.archive import read_classes


def _roles(pitch):
    return (("D1", b"", 2.), ("D3", b"Linear", pitch / 1000.),
            ("D2", b"", 1.), ("D4", b"Linear", 0.), ("D5", b"Linear", 0.), ("D6", b"Linear", 0.))


def _name(label):
    require(isinstance(label, str) and label.strip() and "@" not in label
            and all(ord(c) >= 32 for c in label), "Invalid native feature or dimension owner label")
    return escape(label, {'"': "&quot;"}).encode("utf8")


def _prefix(owner):
    return f'<Feature id="{owner}" Name="'.encode("ascii")


def _inspect(streams):
    # Keep all source markup outside the one inserted or renamed feature byte-exact.
    xml, pmi, cfg = streams[KEYWORDS], streams[PMI], streams[CONFIG]
    require(xml.startswith(b'\x86<?xml ') and b"<!DOCTYPE" not in xml, "Unknown native keyword index")
    tree = fromstring(xml[1:])
    title, _ = _config_string(cfg, _declaration(cfg, b"moNodeName_c"))
    require(tree.tag == "Keywords" and tree.get("Name") == title and bool(title), "Foreign native search index")
    require(_length_format(cfg, read_classes(cfg)) == (.0254, 2), "Unknown native search index units")
    nodes = {n.get("id"): n for n in tree}
    require(len(nodes) == len(tree) and nodes.get("0") is not None and nodes["0"].get("Name") == "Default",
            "Unexpected native keyword owners")
    inherited = {}
    for id_, tag, n_dims in (("26", "Sketch", 3), ("35", "Extrusion", 1),
                             ("36", "Sketch", 1), ("44", "Extrusion", 1)):
        node = nodes.get(id_)
        require(node is not None and node.tag == tag and len(node) == n_dims and
                all(d.tag == "Dimension" and d.get("Name") for d in node), "Missing native Pocket or Pad index")
        for dim in node:
            text = dim.text or ""
            if id_ == "26":
                native_id = 12 if text.startswith("<MOD-DIAM>") else 11 if text.startswith("R") else 10
            else:
                native_id = 13 if id_ == "36" else 0
            inherited[(dim.get("Name")+"@"+node.attrib["Name"]).encode()] = native_id
    require(len(inherited) == 6 and nodes["44"].get("DissectableChildren") == "36",
            "Native Pocket index lost its source sketch")
    rows = read_hash_rows(pmi)[::-1]
    require(pmi[15:] == _database(rows)[15:], "Unrecognized native annotation bucket")
    seen, base, extra = set(), [], {}
    for key, row in rows:
        require(str(UUID(key.decode("ascii"))).encode() == key and row.startswith(_ROW_HEAD)
                and row.count(_OWNER_FIELD) == 1, "Unexpected native annotation identity")
        caption, end = _string(row, len(_ROW_HEAD))
        require(caption not in seen, "Duplicate native annotation caption")
        seen.add(caption)
        start = row.index(_OWNER_FIELD) + len(_OWNER_FIELD)
        owner, stop = _string(row, start)
        bare = owner.partition(b">")[0] + b">"
        require(owner in (bare, bare + _CONFIG + (title+".SLDPRT>").encode()), "Foreign native annotation owner")
        if caption in inherited:
            require(bare == f"<objID={inherited[caption]}>".encode(), "Wrong annotation object for indexed dimension")
            base.append((key, row))
        else:
            extra[caption] = (key, row, end, start, stop, bare)
    require(len(base) == 6, "Missing inherited sketch or feature annotations")
    localize_pmi(_pack(pmi, base), title)
    if "51" in nodes:
        pattern = nodes["51"]
        require(pattern.tag == "Feature" and pattern.get("Type") == "LPattern", "Unexpected indexed pattern")
        name = pattern.attrib["Name"]
        pitch_caption = ("D3@"+name).encode()
        require(pitch_caption in extra and len(extra) == 6, "Missing pattern annotation")
        pitch_row = extra[pitch_caption][1]
        require(pitch_row.count(VALUE) == 1, "Missing native pattern pitch")
        pitch = unpack_from(">d", pitch_row, pitch_row.index(VALUE) + len(VALUE))[0]*1000
        require(isfinite(pitch) and pitch > 0, "Invalid native pattern pitch")
        for dimension, subtype, value in _roles(pitch):
            cap = (dimension+"@"+name).encode()
            require(cap in extra, "Incorrect native pattern dimension owner")
            _, row, _, start, stop, bare = extra[cap]
            # Reuse the actual binary D3 scalar, avoiding a round-trip through millimetres.
            if dimension == "D3":
                value = unpack_from(">d", pitch_row, pitch_row.index(VALUE) + len(VALUE))[0]
            require(bare == b"<objID=0>" and row[:start] + caption_string(bare) + row[stop:] ==
                    _dimension(cap, subtype, value, b"<DIM>", 1, 0), "Unrecognized pattern dimension or subtype")
        require(len(pattern) == 2 and {d.get("Name") for d in pattern} == {"D1","D3"},
                "Unexpected native search dimensions")
        update_indexed_pitch(xml, name, 2, pitch, pitch)
    else:
        require(not extra and "52" not in nodes, "Foreign feature annotations or detached Mirror")
        pitch = None
    if "52" in nodes:
        m = nodes["52"]
        require(m.tag == "Feature" and m.get("Type") == "Mirror" and len(m) == 0, "Unexpected indexed Mirror")
    return title, nodes, rows, extra, pitch


def add_indices(streams, *, owner, name, pitch_mm):
    """Append the six Pattern annotations, or add a Mirror while preserving all twelve rows."""
    escaped = _name(name)
    require(owner in (51, 52) and isfinite(pitch_mm) and pitch_mm > 0, "Invalid new pattern or Mirror")
    title, nodes, rows, _, source_pitch = _inspect(streams)
    require(str(owner) not in nodes and ((owner == 51) == (source_pitch is None))
            and all(n.get("Name") != name for n in nodes.values()), "Feature name or owner already exists")
    xml, pmi = streams[KEYWORDS], streams[PMI]
    if owner == 51:
        for dim, subtype, value in _roles(pitch_mm):
            key, row = _record(title, (dim+"@"+name).encode(), subtype, value, b"<DIM>", 1, 0)
            require(all(existing != key for existing, _ in rows), "Duplicate generated native pattern UUID")
            rows.append((key,row))
        pmi = _pack(pmi, rows)
        inches = (Decimal(str(pitch_mm))/Decimal("25.4")).quantize(Decimal(".01"), ROUND_HALF_UP)
        display = format(inches, "f").rstrip("0").rstrip(".") or "0"
        node = (_prefix(owner)+escaped+b'" Type="LPattern"><Dimension Name="D3">'+display.encode()
                +b'</Dimension><Dimension Name="D1">2</Dimension></Feature>')
    else:
        require(isclose(source_pitch,pitch_mm,abs_tol=1e-9,rel_tol=0), "Existing pattern pitch changed")
        node = _prefix(owner)+escaped+b'" Type="Mirror"/>'
    anchor = _prefix(6)
    require(xml.count(anchor) == 1 and nodes["6"].get("Type") == "Lights and Cameras", "Unknown feature index order")
    xml = xml.replace(anchor,node+anchor,1)
    result = {PMI:pmi,KEYWORDS:xml}
    _inspect({**streams, **result})
    return result


def rename_indices(streams, *, owner, before, after):
    """Change only an owned feature caption and its rows, preserving all UUIDs."""
    require(owner in (51,52), "Invalid native operation owner")
    previous, updated = _name(before), _name(after)
    _, nodes, rows, extra, _ = _inspect(streams)
    node = nodes.get(str(owner))
    require(node is not None and node.get("Name") == before and
            all(n.get("Name") != after for n in nodes.values() if n is not node), "Unexpected feature name or owner")
    if before == after:
        return {PMI:streams[PMI], KEYWORDS:streams[KEYWORDS]}
    pmi, xml = streams[PMI], streams[KEYWORDS]
    header = _prefix(owner)
    old = header + previous + b'"'
    require(xml.count(old) == 1, "Ambiguous native XML feature caption")
    xml = xml.replace(old, header+updated+b'"',1)
    if owner == 51:
        changes = {}
        for caption, (key,row,end,_,_,_) in extra.items():
            dim = caption.split(b"@")[0]
            changes[key] = _ROW_HEAD+caption_string(dim+b"@"+after.encode())+row[end:]
        pmi = _pack(pmi, [(key,changes.get(key,row)) for key,row in rows])
    result = {PMI:pmi,KEYWORDS:xml}
    _inspect({**streams, **result})
    return result

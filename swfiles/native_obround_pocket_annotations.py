# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native semantic dimensions and search entries for an imported face-mounted Pocket."""
from math import isclose, isfinite
from struct import pack_into, unpack_from
from xml.etree.ElementTree import Element, SubElement, fromstring, tostring
from uuid import UUID

from .native_body_position import require
from .native_counterbore_pmi import INSTANCE, caption_offset, caption_string
from .native_cylinder_2024_records import _length_format
from .native_obround_pmi_identity import _CONFIG, _OWNER_FIELD, _ROW_HEAD, _local_row, _string, localize_obround_pmi
from .native_patterned_pmi import PAGE_SIZE, _database, _record, read_hash_rows
from .sldtree.archive import read_classes


def _pack(original, rows):
    result = original[:2*PAGE_SIZE] + _database(rows)[2*PAGE_SIZE:]
    require(read_hash_rows(result)[::-1] == rows, "Could not verify the expanded native annotation bucket")
    return result


def localize_pmi(data, source_stem):
    require(source_stem and not any(c in source_stem for c in '<>/\\\x00'), "Unknown local PMI owner")
    component = (source_stem + ".SLDPRT").encode()
    rows = read_hash_rows(data)[::-1]
    require(len(rows) == 6 and data[15:] == _database(rows)[15:], "Unrecognized six-annotation store")
    updated, roles = [], []
    for key, row in rows:
        require(str(UUID(key.decode("ascii"))).encode() == key and row.startswith(_ROW_HEAD),
                "The Pocket PMI has an unknown UUID or record")
        pos = row.index(_OWNER_FIELD) + len(_OWNER_FIELD)
        ref, end = _string(row, pos)
        bare = ref.partition(b">")[0] + b">"
        if bare == b"<objID=13>":
            caption, _ = _string(row, len(_ROW_HEAD))
            require(row[end:] == INSTANCE and len(caption.decode().split("@")) == 2,
                    "Unknown circular sketch annotation")
            require(ref == bare or ref.startswith(bare + _CONFIG) and ref.endswith(b".SLDPRT>"),
                    "Unknown circular sketch annotation reference")
            value = caption_offset(row, caption, b"<MOD-DIAM><DIM>", b"Diameter", object_id=13,
                                   reference_owner=bare, qualified_owner=ref)
            require(isfinite(unpack_from(">d", row, value)[0]) and unpack_from(">d", row, value)[0]>0,
                    "Invalid circular sketch annotation")
            if ref == bare + _CONFIG + component + b">":
                row = row[:pos] + caption_string(bare) + row[end:]
            roles.append(13)
        else:
            row, identifier, _ = _local_row(row, component)
            roles.append(identifier)
        updated.append((key,row))
    require(sorted(roles)==[0,0,10,11,12,13], "Unexpected Pocket annotation owner list")
    return data if rows == updated else _pack(data, updated)


def add_pmi(data, stem, names, diameter, depth):
    data = localize_obround_pmi(data, stem)
    sk, dim, cut = names
    rows = read_hash_rows(data)[::-1]
    for name, subtype, val, text, kind, index in (
            (dim+"@"+sk,b"Diameter",diameter,b"<MOD-DIAM><DIM>",0,13),
            ("D1@"+cut,b"Linear",depth,b"<DIM>",1,0)):
        key, row = _record(stem, name.encode(), subtype, val, text, kind, index)
        require(all(k != key for k,_ in rows), "A Pocket dimension would duplicate a native annotation key")
        rows.append((key,row))
    return _pack(data, rows)


def update_pmi(data, stem, names, before, after):
    sk, dim, cut = names
    local = localize_pmi(data, stem)
    written = bytearray(local)
    for caption, display, subtype, kind, index, old, new in (
            (dim+"@"+sk,b"<MOD-DIAM><DIM>",b"Diameter",0,13,before[0],after[0]),
            ("D1@"+cut,b"<DIM>",b"Linear",1,0,before[1],after[1])):
        at = caption_offset(local, caption.encode(), display, subtype, dimension_type=kind,
                            object_id=index, reference_owner=f"<objID={index}>".encode())
        require(isclose(unpack_from(">d",local,at)[0], old, abs_tol=2e-15,rel_tol=0),
                "The locally owned Pocket dimension no longer matches its PMI")
        if old != new:
            pack_into(">d", written, at, new)
    return bytes(written)


def keywords(data, config, names, before, after):
    sk, dim, cut = names
    start = data.index(b"<?xml ")
    root = fromstring(data[start:])
    nodes = list(root)
    require([n.get("Name") for n in root.findall("Configuration")] == ["Default"],
            "The Pocket requires one active Default configuration")
    unit, places = _length_format(config, read_classes(config))
    for id_, parent, tag, name, caption, prefix, old, new in (
            ("36","26","Sketch",sk,dim,"<MOD-DIAM>",before[0],after[0]),
            ("44","35","Extrusion",cut,"D1","",before[1],after[1])):
        existing = [n for n in root if n.get("id") == id_]
        if old is None:
            require(not existing, "The proposed Pocket already has a native keyword owner")
            old_parent, = [n for n in nodes if n.tag == tag and n.get("id") == parent]
            node = Element(tag, id=id_,Name=name,Dissectable="true")
            if id_ == "44":
                node.set("DissectableChildren","36")
                node.set("DissectableRoot","true")
            root.insert(list(root).index(old_parent)+1,node)
            item = SubElement(node, "Dimension", Name=caption)
        else:
            require(len(existing) == 1 and existing[0].tag == tag and existing[0].get("Name") == name
                    and (id_=="36" or existing[0].get("DissectableChildren")=="36"),
                    "The Pocket keyword owner changed")
            item, = existing[0].findall("Dimension")
            require(item.get("Name") == caption and item.text.startswith(prefix)
                    and abs(float(item.text[len(prefix):])-old/unit)<=.5*10**-places+1e-10,
                    "The indexed Pocket dimension disagrees with its native owner")
            if old == new:
                continue
        number = f"{new/unit:.{places}f}"
        item.text = prefix + (number.rstrip("0").rstrip(".") if places else number)
    return data[:data.index(b"?>",start)+2] + b"\r\n" + tostring(root,encoding="utf-8") + b"\r\n"


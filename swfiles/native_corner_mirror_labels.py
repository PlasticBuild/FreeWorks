# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bind native feature and driving-dimension names by owner for Pocket Mirror insertion."""
from hashlib import sha256
from functools import lru_cache
import json
from pathlib import PureWindowsPath
from struct import pack
from xml.etree.ElementTree import fromstring, tostring
import zlib

from .native_body_position import CONFIG, HISTORY, KEYWORDS, PARTITION, require
from .native_corner_pocket_labels import DIMENSIONS, FEATURES, _located, _names, _replace
from .native_counterbore_pmi import PMI
from .native_grid_labels import DOCUMENT_CONTENTS, MODEL_HEADER, _msgpack, _rewrite_hash, _wide
from .native_loft_author import TRIAL
from .sldtree.archive import read_names, read_scalars


STANDARD = {**FEATURES, **{key: label for rows in DIMENSIONS.values() for key, label in rows.items()}}
SELF = "FreeWorksPart.SLDPRT"
_AUTHOR_ARRAY = (b"\xff\xff\x01\x00\x0a\x00moHeader_c\x01\x00\x00\x00"
                 b"\xff\xff\x00\x00\x0f\x00su_CStringArray")


def document_stamp(streams):
    if "ModelStamps" in streams:
        return streams["ModelStamps"]
    index = fromstring(streams["swXmlContents/Features"])
    doc, = index.findall("./{*}swHeader/{*}swFile")
    model, = index.findall("./{*}swModelList/{*}swModel")
    return pack("<II", int(doc.attrib["swCreationTime"]), int(model.attrib["swLastModifiedStamp"]))


def authors(header, source=None):
    """Preserve author table slots referenced by the native header."""
    p = len(_AUTHOR_ARRAY)
    require(header.startswith(_AUTHOR_ARRAY) and header[p:p+2] in (b"\x01\x00",b"\x02\x00"),
            "Unrecognized native header author list")
    start = p+2
    p = start
    values = []
    for _ in range(header[start-2]):
        value, p = _string(header, p)
        require(bool(value), "Empty author in native header")
        values.append(value)
    require(header[p:p+4] == b"\x03\x80\x01\x00", "Unrecognized end of the author table")
    if source is None:
        replacement = ["Author" + str(i) for i in range(len(values))]
    else:
        require(isinstance(source, (list, tuple)) and 1 <= len(source) <= 2 and
                all(isinstance(v, str) and v for v in source) and len(source) <= len(values) <= len(source)+1 and
                values == ["Author" + str(i) for i in range(len(values))], "The native author slots changed")
        replacement = list(source)
        if len(values) > len(source):
            replacement.append("FreeWorks 0.5.0" if "FreeWorks" in source else "FreeWorks")
    return header[:start] + b"".join(_wide(v) for v in replacement) + header[p:], values


def _string(data, start):
    require(data[start:start+3] == b"\xff\xfe\xff" and start+4 <= len(data), "Unknown native model-name field")
    count = data[start+3]
    end = start+4+2*count
    require(count < 255 and end <= len(data), "Unsupported native model-name length")
    return data[start+4:end].decode("utf-16-le"), end


def _declaration(data, cls):
    prefix = b"\xff\xff\x01\x00" + pack("<H", len(cls)) + cls
    require(data.count(prefix) == 1, "Ambiguous native model-name owner")
    return data.index(prefix) + len(prefix)


def _model_handle(data, leaf):
    start = _declaration(data, b"moCStringHandle_c")
    path, end_path = _string(data, start)
    alias = data[end_path:end_path+2]
    require(len(alias) == 2 and 0x8000 <= int.from_bytes(alias,"little") < 0xffff,
            "Unknown model-name reference class")
    name, end_name = _string(data, end_path+2)
    require(name and (not path or PureWindowsPath(path).stem == name), "Native model handle and name disagree")
    updated = _wide(leaf) + alias + _wide(PureWindowsPath(leaf).stem)
    return data[:start] + updated + data[end_name:], name


def model_leaf(streams, leaf):
    changed = {}
    name = PureWindowsPath(leaf).stem
    stems = []
    for k in (MODEL_HEADER,HISTORY):
        changed[k], stem = _model_handle(streams[k], leaf)
        stems.append(stem)
    config = streams[CONFIG]
    start = _declaration(config, b"moNodeName_c")
    original, end = _string(config, start)
    require(stems == [original, original], "Native configuration and model handles disagree")
    changed[CONFIG] = config[:start] + _wide(name) + config[end:]
    xml = streams[KEYWORDS]
    start = xml.index(b"<?xml ")
    root = fromstring(xml[start:])
    require(root.get("Name") == original, "Native keyword index refers to another model")
    root.set("Name", name)
    changed[KEYWORDS] = xml[:xml.index(b"?>",start)+2] + b"\r\n" + tostring(root,encoding="utf-8") + b"\r\n"
    changed["Header2"] = changed[MODEL_HEADER]
    return {**streams, **changed}


def name_records(history):
    records = read_names(history)
    positions = {row.offset: row for row in records}
    found = {}
    for row in records:
        if row.object_id in FEATURES:
            require(row.object_id not in found, "Ambiguous native Pocket feature ID")
            found[row.object_id] = row
    require(found.keys() == FEATURES.keys(), "Missing native Pocket feature")
    scalar_rows = read_scalars(history, records, sw_version=17000)
    for owner, members in DIMENSIONS.items():
        start = found[owner].offset
        stop = min((row.offset for row in records if row.object_id is not None and row.offset > start),
                   default=len(history))
        for scalar in scalar_rows:
            if scalar.object_id not in members:
                continue
            require(start < scalar.name_offset < stop and scalar.object_id not in found,
                    "Mismatched native sketch or feature dimension ID")
            found[scalar.object_id] = positions[scalar.name_offset]
    require(found.keys() == STANDARD.keys(), "Missing native driving dimension")
    _names([found[identifier].value for identifier in FEATURES])
    for members in DIMENSIONS.values():
        _names([found[identifier].value for identifier in members])
    return found


def history_labels(history, rows, to_labels):
    edits = [(row.offset + 2, _wide(row.value), _wide(to_labels[key])) for key, row in rows.items()
             if row.value != to_labels[key]]
    return _replace(history, edits)


def relabel(streams, rows, labels, *, mirrored, rewrite_captions=_rewrite_hash):
    """Make only typed changes to the ancestor labels, leaving mirror and datum owners intact."""
    old = {key: row.value for key, row in rows.items()}
    changes = {HISTORY: history_labels(streams[HISTORY], rows, labels)}
    header = streams[MODEL_HEADER]
    require(header == streams["Header2"], "The native header copies disagree")
    edits = []
    keyword_source = streams[KEYWORDS]
    xml_start = keyword_source.index(b"<?xml ")
    xml = fromstring(keyword_source[xml_start:])
    captions = {}
    for owner, members in DIMENSIONS.items():
        prior, new = old[owner], labels[owner]
        nodes = [node for node in xml if node.get("id") == str(owner)]
        require(len(nodes) == 1 and nodes[0].get("Name") == prior, "Unrecognized native feature keyword owner")
        entry = nodes[0]
        entry.set("Name", new)
        if prior != new:
            prefix = pack("<I", owner)
            edits.append(_located(header, prefix + _wide(prior), prefix + _wide(new)))
        display = {old[key]: labels[key] for key in members}
        dimensions = entry.findall("Dimension")
        require(len(dimensions) == len(display) and {d.get("Name") for d in dimensions} == display.keys(),
                "The native keyword dimensions disagree with the owning records")
        for item in dimensions:
            item.set("Name", display[item.get("Name")])
        for key in members:
            before = old[key] + "@" + prior
            after = labels[key] + "@" + new
            if before != after:
                captions[b"\xa7cadText" + _msgpack(before)] = b"\xa7cadText" + _msgpack(after)
    declaration, _, _ = keyword_source[xml_start:].partition(b"?>")
    changes[KEYWORDS] = keyword_source[:xml_start] + declaration + b"?>\r\n" + tostring(xml, encoding="utf-8") + b"\r\n"
    changes[MODEL_HEADER] = changes["Header2"] = _replace(header, edits)
    changes[PMI] = rewrite_captions(streams[PMI], captions)
    if not mirrored and old[44] != labels[44]:
        before = pack("<I", 102) + _wide(old[44])
        after = pack("<I", 102) + _wide(labels[44])
        data = streams[DOCUMENT_CONTENTS]
        changes[DOCUMENT_CONTENTS] = _replace(data, [_located(data, before, after)])
    return {**streams, **changes}


def history_key(history):
    rows = name_records(history)
    generic, _ = _model_handle(history_labels(history, rows, STANDARD), SELF)
    return sha256(generic).hexdigest(), rows


_FRESH = "443488189b1f0eebd2fb148cd77bf0bfdde7d842a18ea1279a3e3ffaa46de10b"
_KNOWN = {
    _FRESH,
    "1e00c031af908d7fa450dc47c548194df425b6d81923c6e8b477bebc77141ed7",
    "bef93122b49f00a2a931422a79ecf241722b7a8ac39cdf3d6fef1fd225c01047",
}


def normalize_seed_bodies(partition, history_key, labels):
    from .native_mirror_body_names import rename_partition

    standard = (FEATURES[44], FEATURES[34])
    try:
        return rename_partition(partition, expected=(labels[44], labels[34]), names=standard)
    except ValueError:
        if history_key != _FRESH:
            raise
        # Early standalone files retained the two template body names despite changing
        # the feature labels. The entire normalized before-image is checked at insertion.
        return rename_partition(partition, expected=("Cut-Extrude1", FEATURES[34]), names=standard)


def recognizes(history):
    try:
        return history_key(history)[0] in _KNOWN
    except (ValueError, KeyError, IndexError):
        return False


@lru_cache(maxsize=1)
def _records():
    packed = (TRIAL / "named-corner-mirror-2024.bin").read_bytes()
    require(sha256(packed).hexdigest() == "01f473b0f91326f5058b9b71e6ba008875ae7297bd2fa8216cb472a300db2654",
            "The named Pocket Mirror insertion records changed")
    records = json.loads(zlib.decompress(packed))
    require(records.keys() == _KNOWN, "Incorrect named Pocket Mirror insertion index")
    return records


def insert(streams, leaf):
    from .native_corner_pocket_append import record_changes

    key, source_rows = history_key(streams[HISTORY])
    require(key in _KNOWN, "The named Pocket has an unmeasured history layout")
    labels = {identifier: row.value for identifier,row in source_rows.items()}
    normalized = relabel(streams, source_rows, STANDARD, mirrored=False)
    normalized = model_leaf(normalized, SELF)
    normalized[PARTITION] = normalize_seed_bodies(streams[PARTITION], key, labels)
    normalized[MODEL_HEADER], original_authors = authors(normalized[MODEL_HEADER])
    normalized["ModelStamps"] = document_stamp(streams)
    changes = record_changes(normalized, _records()[key])
    changes[MODEL_HEADER], _ = authors(changes[MODEL_HEADER], original_authors)
    changes["Header2"] = changes[MODEL_HEADER]
    # Restore each label to the same object ID after the native class table grows.
    new_rows = name_records(changes[HISTORY])
    require({k:r.value for k,r in new_rows.items()} == STANDARD, "The inserted Mirror lost its original ancestry")
    restored = relabel(changes, new_rows, labels, mirrored=True)
    return model_leaf(restored, leaf)


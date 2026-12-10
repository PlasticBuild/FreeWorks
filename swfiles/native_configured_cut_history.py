"""Normalize only known CArchive save metadata of the measured part histories."""

from hashlib import sha256
from pathlib import PureWindowsPath
from struct import pack, unpack_from


SELF_LEAF = 'Config-Depth-Suppression.SLDPRT'
ORIGIN_PLANES = {2, 3, 4}
RECORD_OFFSETS = {
    8: ('Comments', 62), 23: ('Favorites', 64), 24: ('History', 60),
    25: ('Selection Sets', 74), 7: ('Design Binder', 72), 1: ('Annotations', 494),
    10: ('Surface Bodies', 74), 9: ('Solid Bodies', 70), 11: ('Material <not specified>', 94),
    2: ('Front Plane', 68), 3: ('Top Plane', 64), 4: ('Right Plane', 68),
    5: ('Origin', 58), 26: ('Sketch1', 60), 34: ('Boss-Extrude1', 74),
    35: ('Sketch2', 60), 42: ('Cut-Extrude1', 72),
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def wide(value):
    encoded = value.encode('utf-16-le')
    require(len(encoded) <= 508, 'Expected a compact Unicode CString')
    return b'\xff\xfe\xff' + bytes((len(encoded) // 2,)) + encoded


def class_tag(label):
    value = label.encode('ascii')
    return pack('<3H', 0xffff, 1, len(value)) + value


def record_spans(history, names):
    """Return the revision and FILETIME fields of the qualified named owners."""
    hits = {}
    for record in names:
        if record.object_id in RECORD_OFFSETS:
            require(record.object_id not in hits, 'Duplicated native feature owner')
            hits[record.object_id] = record
    require(hits.keys() == RECORD_OFFSETS.keys(), 'Incomplete native feature authority roster')
    spans = []
    for object_id, (label, displacement) in RECORD_OFFSETS.items():
        item = hits[object_id]
        require(item.value == label, f'Unexpected native name for feature ID {object_id}')
        start = item.offset + displacement
        require(start + 95 <= len(history) and history[start + 4:start + 9] == bytes(5)
                and history[start + 35:start + 39] == wide('')
                and history[start + 81:start + 85] == b'\xff' * 4
                and history[start + 93:start + 95] == b'\x02\x00',
                f'Unrecognized feature metadata for {label}')
        revision = unpack_from('<I', history, start)[0]
        high = unpack_from('<I', history, start + 85)[0]
        require(0 < revision < 1 << 24 and 0x01b00000 <= high <= 0x01ffffff,
                f'Unexpected revision or FILETIME for {label}')
        # The stable datum revision value is a part of the admitted identity.
        if object_id not in ORIGIN_PLANES:
            spans.append((start, start + 4, 'feature revision'))
        spans.append((start + 85, start + 93, 'feature FILETIME'))
    return spans


def self_path_span(history, names, self_path):
    """Identify only the terminal Cut's typed reference to the containing file."""
    path = PureWindowsPath(self_path)
    require(path.name == SELF_LEAF and path.is_absolute(), 'Expected measured native self filename')
    cut, = [item for item in names if item.object_id == 42 and item.value == 'Cut-Extrude1']
    start = history.find(class_tag('moCompSolidBody_c'), cut.offset)
    require(start > cut.offset and history.find(class_tag('moCompSolidBody_c'), start + 1) < 0,
            'Expected a single terminal Cut solid-body record')
    path_slot = start + 158
    token = wide(self_path)
    finish = path_slot + len(token)
    require(history.startswith(token, path_slot), 'Stored Cut reference does not bind to the active document path')
    alias = history[path_slot - 2:path_slot]
    require(alias in (b'\x03\x81', b'\x04\x81'), 'Unexpected Cut self-reference class alias')
    title_slot = alias + wide(path.stem)
    require(history.startswith(title_slot + b'\x02\x00\x00', finish),
            'Cut self path is not followed by its qualified title and native part type')
    return path_slot, finish


def normalized_history(history, self_path, read_names):
    """Keep every non-metadata feature byte in the fingerprint."""
    require(isinstance(history, bytes) and len(history) >= 17500, 'Expected measured native part history')
    names = read_names(history)
    edits = record_spans(history, names)
    first, last = self_path_span(history, names, self_path)
    updated = bytearray(history)
    for start, end, _ in edits:
        require(end < first, 'Named feature metadata overlaps the native self path')
        updated[start:end] = bytes(end - start)
    updated[first:last] = wide(SELF_LEAF)
    return bytes(updated)


def normalized_digest(history, self_path, read_names):
    return sha256(normalized_history(history, self_path, read_names)).hexdigest()

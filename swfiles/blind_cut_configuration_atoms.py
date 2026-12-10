"""Rewrite the observed config's terminal blind-cut active-body record."""

from struct import pack, pack_into, unpack_from

from swfiles.sldtree.archive import read_classes


_HEAD = pack("<II", 0x66, 0)
_STOCK_HEAD = pack("<I", 0x65)
_FIELDS = pack("<IIIII", 0, 0, 0, 1, 0xffffffff)
_CUT_BINDER = pack("<IIIII", 6, 0x8039, 1, 0x40000000, 0xffffffff) + bytes(4)
_CUT_BINDER += b"\xff\xfe\xff\0" + bytes(12)
_STOCK_BINDER = pack("<III", 6, 0x4268, 10000) + bytes.fromhex("00000010")
_RELATIONS = bytes.fromhex("ffff01000a00") + b"moRelMgr_c"
_ARCHIVE_REFERENCES = {
    "moDirectionLight_c": ((343, 0x804b), (664, 0x804b)),
    "moView_c": tuple((at, 0x8054) for at in (160, 300, 510, 720, 932, 1140, 1354, 1574, 1794)),
    "moSketchBlockMgr_c": ((189, 0x0062), (199, 0x8052)),
    "moAnnotationView_c": ((210, 0x8064),),
    "moPMarkRecord_c": ((69, 0x8052),),
}


def _record(object_id, sequence):
    return pack("<II", object_id, object_id) + _FIELDS + pack("<III", sequence, 1, sequence)


def _class_offset(classes, label):
    matched = [offset for offset, name in classes if name == label]
    if len(matched) != 1:
        raise ValueError(f"Expected a unique native {label} declaration")
    return matched[0]


def _terminal_cut_config(data, classes, pad_id, cut_id, before):
    cut_at = _class_offset(classes, "moAtom_c") + 48
    pad_at = cut_at + (0 if before else 88)
    if pad_at + 64 + len(_RELATIONS) > len(data):
        raise ValueError("Truncated native active-body records")
    sequence, = unpack_from("<I", data, pad_at + 36)
    pad = _STOCK_HEAD + pack("<I", int(not before)) + _record(pad_id, sequence)
    if (not 0 < pad_id < cut_id or not sequence or not data.startswith(pad + _STOCK_BINDER + _RELATIONS, pad_at)):
        raise ValueError("The native Pad active-body record disagrees with the timeline")
    terminal_cut = _HEAD + _record(cut_id, sequence) + _CUT_BINDER
    if len(terminal_cut) != 88 or not before and data[cut_at:pad_at] != terminal_cut:
        raise ValueError("Unmeasured terminal Cut active-body record")
    return cut_at, pad_at, sequence, terminal_cut


def change_cut_configuration(data, pad_id, cut_id, before, after):
    """Keep the source configuration around the measured terminal record transition."""
    classes = read_classes(data)
    cut_at, pad_at, sequence, terminal_cut = _terminal_cut_config(data, classes, pad_id, cut_id, before)
    if before == after:
        return data
    revised = bytearray(data)
    model_at = _class_offset(classes, "uoModelData_c")
    size_at, count_at = model_at + 53, model_at + 67
    measured_before = len(data) - (size_at + 4)
    state_before, state_after = int(not before), int(not after)
    record_delta = state_after - state_before
    if (unpack_from("<I", data, size_at)[0] != measured_before
            or unpack_from("<I", data, count_at)[0] != 1 + state_before):
        raise ValueError("The native model-data size or body count disagrees with the configuration")
    pack_into("<I", revised, size_at, measured_before + 88 * record_delta)
    pack_into("<I", revised, count_at, 1 + state_after)
    for label, references in _ARCHIVE_REFERENCES.items():
        class_at = _class_offset(classes, label)
        for offset, suppressed in references:
            at = class_at + offset
            if unpack_from("<H", data, at)[0] != suppressed + state_before:
                raise ValueError(f"The CArchive reference in {label} disagrees with the Cut state")
            pack_into("<H", revised, at, suppressed + state_after)
    prefix = b"" if after else terminal_cut
    index = 0 if after else 1
    body = _STOCK_HEAD + pack("<I", index) + _record(pad_id, sequence)
    staged = bytes(revised[:cut_at]) + prefix + body + bytes(revised[pad_at + len(body):])
    _terminal_cut_config(staged, read_classes(staged), pad_id, cut_id, after)
    return staged

# SPDX-License-Identifier: LGPL-2.1-or-later
"""Components of an assembly: swXmlContents/COMPINSTANCETREE plus Contents/Config-0.

The XML tree names every component, its file, configuration, suppressed /
hidden / flexible state and its transform (16 values, row-vector 4x4, metres).
Config-0 holds the same occurrences as binary records, which carry the
"fixed" flag the XML lacks:

    name CString ("RtPin-2"), flags byte, 00*6 40, u32 swID, ...
    05 00 01 00 00 00 01, flag (0: no rotation, 1: 9 f64 rotation follow),
    3 f64 translation, f64 scale,
    00 01, 10 f64 (bounds), u16 index, u16 state, u16 fixed, u32,
    config CString, 12 bytes, u32 transform stamp.

The fixed flag is read only from SOLIDWORKS 2017+ (swVersion >= 17000)
layouts, where it was checked against files with known grounding.
"""

import os
import re
import struct
import xml.etree.ElementTree as ET

from . import records as R

TREE = "swXmlContents/COMPINSTANCETREE"
CONFIG = "Contents/Config-0"
NS = "{http://www.solidworks.com/sw2003/schema}"
XF_MARK = b"\x05\x00\x01\x00\x00\x00\x01"   # 7 bytes before the rotation flag (the first two vary)
_XF_TAIL = b"\x01\x00\x00\x00\x01"


def _xf_at(c, start, stop):
    """Offset of the 7 bytes before the rotation flag: "02 00", u32 (9c570500 or 0), "01000000 01".

    It sits after ffffffff and an 8-byte stamp; returns -1 when not found.
    """
    i = c.find(b"\xff\xff\xff\xff", start, stop)
    while i >= 0:
        q = i + 12
        if c[q:q + 2] == b"\x02\x00" and c[q + 6:q + 11] == _XF_TAIL and c[q + 11] in (0, 1):
            return q + 4
        i = c.find(b"\xff\xff\xff\xff", i + 1, stop)
    return -1
_NAME_TAIL = bytes(7) + b"\x40"


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_transform(text):
    vals = [float(x) for x in (text or "").split()]
    if len(vals) != 16:
        return None
    return vals


def to_matrix_mm(vals):
    """FreeCAD 4x4 rows (column vectors, translation in mm) from a row-vector swTransform."""
    if vals is None:
        return [[1.0, 0, 0, 0], [0, 1.0, 0, 0], [0, 0, 1.0, 0], [0, 0, 0, 1.0]]
    rv = [vals[i * 4:(i + 1) * 4] for i in range(4)]
    m = [[rv[j][i] for j in range(4)] for i in range(4)]
    for i in range(3):
        m[i][3] *= 1000.0
    m[3] = [0.0, 0.0, 0.0, 1.0]
    return m


class Occurrence:
    """One Config-0 component record."""
    __slots__ = ("name", "obj_id", "name_offset", "xf_offset", "flag", "rotation", "translation",
                 "scale", "tail_offset", "fixed", "state", "config", "stamp_offset", "stamp")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))

    def transform16(self):
        r = self.rotation or (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
        t = self.translation
        return [r[0], r[1], r[2], 0.0, r[3], r[4], r[5], 0.0, r[6], r[7], r[8], 0.0,
                t[0], t[1], t[2], self.scale]


def as_zero(arch):
    """An assembly without a configuration number 0 keeps the same streams under another number. For reading only, give them
    their Config-0 names in this copy of the file: the only configuration that has a mate list, else the one the file was
    saved in (swMostRecentConfiguration). The number, or None when the file has a Config-0 or the choice is not clear."""
    if CONFIG in arch.streams:
        return None
    ids = [m.group(1) for m in (re.match(r"Contents/Config-(-?\d+)-MatesList$", n) for n in arch.streams) if m]
    if len(ids) > 1:
        last = re.search(rb'<[^<>]*swConfiguration\b[^<>]*swMostRecentConfiguration="YES"[^<>]*>', arch.get(TREE) or b"")
        got = last and re.search(rb'swID="(-?\d+)"', last.group(0))
        ids = [got.group(1).decode()] if got and got.group(1).decode() in ids else []
    if not ids or "Contents/Config-%s" % ids[0] not in arch.streams:
        return None
    old = "Contents/Config-%s" % ids[0]
    for name in list(arch.streams):
        if name == old or name.startswith(old + "-"):
            arch.streams[CONFIG + name[len(old):]] = arch.streams[name]
    return int(ids[0])


def occurrences(c):
    """Config-0 component records keyed by name ("RtPin-2")."""
    out = {}
    for o, text, end in R.strings(c):
        # 7 bytes then 0x40; the first byte holds state flags (04 when the component has rebuild errors)
        if c[end + 1:end + 8] != _NAME_TAIL[1:]:
            continue
        m = _xf_at(c, end, end + 600)
        if m < 0:
            continue
        p = m + len(XF_MARK)
        flag = c[p]
        p += 1
        rot = None
        if flag == 1:
            rot = struct.unpack_from("<9d", c, p)
            p += 72
        elif flag != 0:
            continue
        t = struct.unpack_from("<4d", c, p)
        p += 32
        occ = Occurrence(name=text, obj_id=R.u32(c, end + 8), name_offset=o, xf_offset=m, flag=flag,
                         rotation=rot, translation=t[:3], scale=t[3])
        if c[p:p + 2] == b"\x00\x01":
            q = p + 2 + 80
            occ.tail_offset = q
            occ.state = R.u16(c, q + 2)
            occ.fixed = R.u16(c, q + 4)
            got = R.string_at(c, q + 10)
            if got:
                occ.config, cend = got
                occ.stamp_offset = cend + 12
                occ.stamp = R.u32(c, cend + 12)
        if text not in out:
            out[text] = occ
    return out


class Component:
    __slots__ = ("name", "base", "instance", "file", "doc_type", "config", "transform", "suppressed",
                 "hidden", "flexible", "sw_id", "stamp", "children", "xml_ref", "config_id")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))


def tree(xml_bytes, own_name=None):
    """(version, top model attributes, [Component]) from COMPINSTANCETREE."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        root = ET.fromstring(xml_bytes.decode("utf-8", "replace").encode("utf-8"))
    version = int(root.get("swVersion") or 0)
    files, models = {}, {}
    for el in root.iter():
        tag = _local(el.tag)
        if tag == "swFile":
            files[el.get("id")] = (el.get("swDocType", ""), el.get("swPath", ""))
        elif tag == "swModel":
            models[el.get("id")] = el

    def build(model_el, depth=0):
        if depth > 50:
            raise ValueError("assembly nesting too deep")
        kids = []
        for ref in model_el:
            if _local(ref.tag) != "swReference":
                continue
            sub = models.get(ref.get("swModelRef"))
            if sub is None:
                continue
            doc_type, fpath = files.get(sub.get("swFileRef"), ("", ""))
            base = ref.get("swName") or sub.get("swName")
            inst = int(ref.get("swReferenceNumber") or 1)
            # a component renamed in SOLIDWORKS keeps its file's name in swName; its own is swComponentName
            # (sw-mates-20: MkPin-2 renamed PinRenamed-2 reads swName="MkPin" swComponentName="PinRenamed")
            shown = ref.get("swComponentName") or base
            kids.append(Component(
                name="%s-%d" % (shown, inst), base=base, instance=inst, file=fpath, doc_type=doc_type,
                config_id=ref.get("swConfigurationId") or sub.get("swConfigurationId"),
                config=ref.get("swConfigurationName") or sub.get("swConfigurationName"),
                transform=parse_transform(ref.get("swTransform")),
                suppressed=(ref.get("swSuppressed") or "NO").upper() == "YES",
                hidden=(ref.get("swHidden") or "NO").upper() == "YES",
                flexible=(ref.get("swFlexible") or "NO").upper() == "YES",
                sw_id=ref.get("swID"), stamp=ref.get("swTransformStamp"),
                children=build(sub, depth + 1) if doc_type == "ASSEMBLY" else [], xml_ref=ref))
        return kids

    top = None
    want = (own_name or "").lower()
    for el in models.values():
        doc_type, fpath = files.get(el.get("swFileRef"), ("", ""))
        if doc_type == "ASSEMBLY" and want and _basename(fpath).lower() == want:
            top = el
            break
    if top is None:
        # the top model is the one no reference points at
        used = {ref.get("swModelRef") for ref in root.iter() if _local(ref.tag) == "swReference"}
        cands = [el for mid, el in models.items() if mid not in used
                 and files.get(el.get("swFileRef"), ("",))[0] == "ASSEMBLY"]
        if not cands:
            raise ValueError("could not find the top-level assembly in the component tree")
        top = cands[0]
    return version, top, build(top)


def _basename(p):
    return p.replace("\\", "/").rsplit("/", 1)[-1]


def resolve_file(stored, asm_path):
    """The local file for a stored path: next to the assembly first (as SOLIDWORKS searches)."""
    folder = os.path.dirname(os.path.abspath(asm_path))
    name = _basename(stored)
    cand = os.path.join(folder, name)
    if os.path.isfile(cand):
        return cand
    try:
        low = name.lower()
        for entry in os.listdir(folder):
            if entry.lower() == low:
                return os.path.join(folder, entry)
    except OSError:
        pass
    native = stored.replace("\\", os.sep) if os.sep != "\\" else stored
    return native if os.path.isfile(native) else None


def reference_stamp(header, stored):
    """Measured short Unicode Header2 reference. A stamp match alone never proves identity."""
    if not header or not stored or not stored.lower().endswith(".sldasm"):
        return None
    encoded = stored.encode("utf-16le")
    if len(encoded) >= 510:
        return None
    prefix = b"\xff\xfe\xff"
    needle = prefix + bytes([len(encoded)//2]) + encoded
    start = header.find(needle)
    if start < 0 or header.find(needle, start + 1) >= 0:
        return None
    i = start + len(needle) + 2
    if header[i:i+3] != prefix or i + 4 > len(header) or header[i+3] == 255:
        return None
    j = i + 4 + 2 * header[i+3]
    if header[j:j+3] != b"\x03\x00\x00" or header[j+7:j+10] != prefix:
        return None
    return int.from_bytes(header[j+3:j+7], "little") or None


def model_stamp(data):
    if data and len(data) == 12:
        return int.from_bytes(data[:4], "little") or None
    return None

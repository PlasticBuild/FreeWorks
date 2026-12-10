# SPDX-License-Identifier: LGPL-2.1-or-later
"""Mate roster from SwDocContentMgr/SwDocContentMgrInfo.

Each mate is stored as a moBCMate_c record:
    config CString, mate name CString, u32 2, u32 swMateType,
    class CString (moMateCoincident, ...), label CString
    ("Name (CompA<1>,CompB<1>)", "(f) " prefix inside a folder), u32 0, u32 id.
Mates of the top assembly come before the first component node; mates of a
subassembly are listed again inside its node and are skipped here.
"""

import re

from . import records as R

STREAM = "SwDocContentMgr/SwDocContentMgrInfo"

# swMateType_e (Hinge = 22 and Path = 15 confirmed in SOLIDWORKS 2024 sample saves)
MATE_TYPES = {
    0: "COINCIDENT", 1: "CONCENTRIC", 2: "PERPENDICULAR", 3: "PARALLEL", 4: "TANGENT",
    5: "DISTANCE", 6: "ANGLE", 7: "UNKNOWN", 8: "SYMMETRIC", 9: "CAMFOLLOWER", 10: "GEAR",
    11: "WIDTH", 12: "LOCKTOTOP", 13: "RACKPINION", 14: "MAXMATES", 15: "PATH", 16: "LOCK",
    17: "SCREW", 18: "LINEARCOUPLER", 19: "UNIVERSALJOINT", 20: "COORDINATE", 21: "SLOT",
    22: "HINGE", 23: "SLIDER", 24: "PROFILECENTER", 25: "MAGNETIC",
}
NODE_CLASSES = ("moFutureVerAttachment_c", "moBCPartNode_c", "moBCAssemblyNode_c")
_LABEL = re.compile(r"^(?:\(f\) )?(?P<name>.+?) \((?P<a>[^,()]+)<(?P<ai>\d+)>(?:,(?P<b>[^,()]+)<(?P<bi>\d+)>)?(?P<more>.*)\)$")


class BCMate:
    __slots__ = ("name", "type_code", "type", "cls", "label", "native_id", "components",
                 "in_folder", "config", "offset")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))

    def as_dict(self):
        return {k: getattr(self, k) for k in self.__slots__}


def _first_node(b):
    for o, name in R.classes(b):
        if name in NODE_CLASSES:
            return o
    return len(b)


def mates(b):
    """Top-level mates in file order."""
    stop = _first_node(b)
    s = R.strings(b, 0, stop)
    out = []
    for i in range(1, len(s) - 2):
        name_o, name, name_end = s[i]
        cls_o, cls, cls_end = s[i + 1]
        if not cls.startswith("moMate") or cls_o != name_end + 8:
            continue
        if R.u32(b, name_end) != 2:
            continue
        code = R.u32(b, name_end + 4)
        lab_o, label, lab_end = s[i + 2]
        if lab_o != cls_end:
            continue
        m = _LABEL.match(label)
        comps = []
        if m:
            comps.append(f"{m.group('a')}-{m.group('ai')}")
            if m.group("b"):
                comps.append(f"{m.group('b')}-{m.group('bi')}")
            for extra in re.findall(r",([^,()<>]+)<(\d+)>", m.group("more") or ""):
                comps.append(f"{extra[0]}-{extra[1]}")
        cfg = s[i - 1][1] if s[i - 1][2] + 4 == name_o or s[i - 1][2] == name_o else None
        out.append(BCMate(
            name=name, type_code=code, type=MATE_TYPES.get(code, "UNKNOWN"), cls=cls,
            label=label, native_id=R.u32(b, lab_end + 4), components=comps,
            in_folder=label.startswith("(f) "), config=cfg, offset=name_o))
    return out

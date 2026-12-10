# SPDX-License-Identifier: LGPL-2.1-or-later
"""Check XML suppression claims against the measured native assembly records."""

from pathlib import PureWindowsPath
from struct import unpack_from


def _require(condition, detail):
    if not condition:
        raise ValueError(detail)


def _counted(label):
    text = label.encode("utf-16-le")
    units = len(text) // 2
    _require(0 < units < 255, "Unsupported native assembly alias length")
    return b"\xff\xfe\xff" + bytes((units,)) + text


def _at(payload, offset, label):
    return payload.startswith(_counted(label), offset)


def _u32(payload, offset):
    return unpack_from("<I", payload, offset)[0]


def _occurrence_state(manager, offset):
    _require(manager.startswith(b"\x0a\x80\x07\x80", offset),
             "Unexpected native assembly occurrence-state table")
    *framing, state = unpack_from("<5I", manager, offset + 4)
    _require(framing == [2, 1, 1, 0],
             "Unexpected native assembly occurrence-state framing")
    return state


def verify_suppression_claims(data, configs, active, models, files, namespace):
    """Require the native manager and component state for the measured suppression case."""
    refs = {slot: model.findall(namespace + "swReference") for slot, (_, model) in configs.items()}
    claims = [(slot, row.get("swID"), row.get("swConfigurationId"))
              for slot, rows in refs.items() for row in rows if row.get("swSuppressed") == "YES"]
    if not claims:
        return

    _require(active == 1 and tuple(configs[slot][0] for slot in sorted(configs)) == ("Default", "LongMover")
             and claims == [(1, "25", "1")], "Unsupported native assembly suppression claim")
    _require("_MO_VERSION_17000/History" in data, "Missing native format-17000 assembly history")
    aliases = {}
    for slot in (0, 1):
        rows = refs[slot]
        _require([row.get("swID") for row in rows] == ["24", "25"],
                 "Unexpected native assembly occurrence order for suppression")
        mover = ("1", "LongTravel") if slot == 1 else ("0", "Default")
        expected = (("0", "Default"), mover)
        for row, (part_slot, part_name) in zip(rows, expected):
            model = models.get(row.get("swModelRef"))
            file_id = None if model is None else model.get("swFileRef")
            file = files.get(file_id)
            _require(file is not None and file.get("swDocType") == "PART"
                     and row.get("swConfigurationId") == model.get("swConfigurationId") == part_slot
                     and row.get("swConfigurationName") == model.get("swConfigurationName") == part_name,
                     "Native assembly suppression changed a linked occurrence binding")
            alias = row.get("swComponentName", "")
            _require(bool(alias) and alias == PureWindowsPath(file.get("swPath", "")).stem
                     and aliases.setdefault(row.attrib["swID"], (file_id, alias)) == (file_id, alias),
                     "Native assembly suppression changed a logical component alias")
    _require(aliases["24"] != aliases["25"], "Native assembly suppression has duplicate component aliases")

    manager = data.get("Contents/CMgr", b"")
    header = data.get("Contents/CMgrHdr2", b"")
    component = data.get("Contents/Config-1", b"")
    owner = files[configs[active][1].attrib["swFileRef"]].get("swPath", "")
    owner_token = _counted(owner)
    # Measured offsets downstream of the length-prefixed, logical assembly owner path.
    shift = len(owner_token) - 288
    fixed, moving = refs[active]
    _require(len(manager) == 4647 + shift and len(header) == 227 and len(component) == 25231 + shift
             and manager.startswith(b"\xff\xff\x01\x00\x14\x00moConfigurationMgr_c")
             and manager.startswith(b"moConfiguration_c", 171)
             and manager.startswith(b"moConfigObject_c", 1043)
             and manager.startswith(b"moCStringHandle_c" + owner_token, 1441)
             and manager.startswith(b"\x17\x80", 1746 + shift)
             and _at(manager, 206, "LongMover") and _at(manager, 2827 + shift, "Default")
             and _at(manager, 1847 + shift, moving.get("swComponentName", "") + "-1")
             and _at(manager, 2331 + shift, "LongTravel")
             and _at(manager, 2591 + shift, fixed.get("swComponentName", "") + "-1")
             and _at(manager, 2736 + shift, "Default"),
             "Unsupported native assembly suppression record layout")

    # The manager is authoritative. The XML suppression flag alone cannot suppress an occurrence.
    _require(header.startswith(b"\xff\xff\x01\x00\x13\x00dmConfigMgrHeader_c\x02\x00")
             and _at(header, 53, "Default") and _at(header, 79, "Default")
             and _at(header, 135, "LongMover") and _at(header, 165, "LongMover")
             and _u32(header, 71) == 0 and _u32(header, 157) == 1
             and manager.startswith(b"\xff\xfe\xff\x00", 365)
             and manager.startswith(b"\x80\x00\x04\x80", 373)
             and _u32(manager, 385) == _u32(header, 161) > 0
             and _u32(manager, 369) == 1
             and _occurrence_state(manager, 1194) == 0
             and _occurrence_state(manager, 3777 + shift) == 2
             and (_u32(header, 121), _u32(header, 211)) in ((324, 218), (325, 219)),
             "LongMover suppression disagrees with the native assembly configuration manager")

    # The suppressed occurrence in Config-1 has no optional component box.
    _require(_u32(component, 18) + 22 == 3762 + shift
             and component.startswith(b"\xff\xff\x01\x00\x14\x00moVisualProperties_c", 1692 + shift)
             and _u32(component, 1186 + shift) == _u32(component, 1566 + shift) == 25
             and _u32(component, 1227 + shift) == _u32(component, 1235 + shift) == 17000
             and unpack_from("<d", component, 1239 + shift)[0] == 0.0
             and component.startswith(b"\x00\x05\x00\x03\x00\x00\x00", 1428 + shift)
             and _at(component, 1439 + shift, "LongTravel"),
             "LongMover suppression disagrees with the native component configuration")

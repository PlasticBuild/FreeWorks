# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retarget generated patterned-filleted document metadata to release 15000 or 16000."""

from functools import lru_cache
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack, pack_into, unpack_from
from . import native_patterned_cut_radius_author as author

CONFIG, MANAGER, HEADER, DEFINITION = (
    "Contents/Config-0", "Contents/CMgr", "Contents/Config-0-ModelHeader", "Contents/Definition")
BODIES = (101, 102, 103, 104)
BODY_ROLES = ((101, 1, 32, 32), (102, 1, 40, 40), (103, 1, 47, 47), (104, 0, 50, 48))
SHARED_CONFIG_SPANS = (("moVisualProperties_c", "moUnitsTable_c"),
                       ("moRelMgr_c", "moEnvFolder_c"),
                       ("moCThreadRefMgr_c", "moPrtExplViewManager_c"))


@lru_cache(maxsize=4)
def _codecs(build):
    root = build / "swfiles/native_trial/cylinder_core/history-structure-expansion"
    cut_meta = run_path(str(root / "cut-core/older-metadata.py"))
    _, codecs = cut_meta["_codecs"](build)
    return root, cut_meta["_one"], codecs


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _config(payload, title, build, root, release, expected, writer, one, codecs):
    require(payload == expected, "Unmeasured generated patterned Config-0")
    _cut, older, configuration, _, earlier_config, _ = codecs
    common_writer = root / "write-structured-cylinder.py"
    reference = older["encoders"](build)["generator"]["configuration"](title)
    compact = configuration["encode"](reference, title=title, writer=common_writer)
    if release == 15000:
        compact = earlier_config["contract_16000"](compact, title=title, writer=common_writer)
    tag = writer["STATES"]["DECL"]
    spans = []
    for left, right in SHARED_CONFIG_SPANS:
        intervals = [(one(data, tag(left), left), one(data, tag(right), right))
                     for data in (payload, reference, compact)]
        (a, b), (c, d), (e, f) = intervals
        require(payload[a:b] == reference[c:d], f"Generated pattern changes shared metadata {left}")
        spans.append((a, b, compact[e:f]))
    section = 18 + unpack_from("<I", payload, 14)[0]
    roles = writer["STATES"]["_atom_start"](payload)
    require(section + 250 + 2*88 == spans[1][0] and unpack_from("<I", payload, section)[0] == len(payload)-section-4
            and tuple(unpack_from("<4I", payload, roles+i*88+34) for i in range(4)) == BODY_ROLES,
            "Unexpected four-body generated configuration framing")
    updated = bytearray(payload)
    for start, stop, content in reversed(spans):
        updated[start:stop] = content
    new_section = section + len(spans[0][2]) - (spans[0][1]-spans[0][0])
    pack_into("<I", updated, 14, new_section-18)
    pack_into("<I", updated, new_section, len(updated)-new_section-4)
    new_roles = writer["STATES"]["_atom_start"](updated)
    require(updated[new_roles:new_roles+4*88] == payload[roles:roles+4*88],
            "Release contraction changed the original body chronology")
    return bytes(updated)


def _manager(payload, title, release, expected, writer, one):
    require(payload == expected, "Unmeasured generated patterned CMgr")
    state = writer["STATES"]
    api = state["MANAGER"]
    tag, wide = api["class_tag"], api["wide"]
    nested = api["manager_settings"](BODIES[0], nested=True)
    at = one(payload, nested, "nested manager settings")
    release_at = at + len(nested) + 298
    atom_at = one(payload, tag("moLinkedAtomIdNode_c"), "linked body class")
    owner = tag("moExtObject_c") + tag("moCStringHandle_c") + wide(title+".SLDPRT")
    owner_at = one(payload, owner+pack("<H",0x8010)+wide(title), "four-body self reference")
    require(payload[atom_at-8:atom_at] == pack("<2I",len(BODIES),BODIES[0]),
            "Unexpected manager body membership")
    body_links = state["BASE"]["BASE"]["body_links"](BODIES, newest_first=False)
    mode = bytes(8)+body_links+pack("<I",2)
    link_padding = atom_at + one(payload[atom_at:owner_at],mode,"rollback links followed by membership mode") + len(mode)
    default = wide("Default")
    external_state = default+bytes(20)+wide("")
    default_padding = owner_at + one(payload[owner_at:],external_state,"external Default state") + len(default)
    require(payload[-8:-4] == pack("<I",0xffffffff), "Unrecognized patterned manager tail")
    # The stocked file carries another external Default owner after its
    # expanded original-reference record. The compact generator has one.
    zero = bytes(4)
    edits = ((at+32,zero,b""), (release_at,pack("<I",17000),pack("<I",release)),
             (link_padding,zero,b""), (default_padding,zero,b""), (len(payload)-4,zero,b""))
    require(all(payload.startswith(old,position) for position,old,_ in edits),
            "Unrecognized generated patterned manager release operand")
    result = bytearray(payload)
    for position,old,new in reversed(edits):
        result[position:position+len(old)] = new
    return bytes(result)


def _header(payload, release, cut, expected, writer, one, earlier_header):
    require(payload == author.patch_allocator(expected), "Expected the generated seven-feature header and D1 allocator")
    default = writer["STATES"]["WIDE"]("Default")
    marker = writer["ROUND_STATE"].header_mark
    state = default+bytes(16)+pack("<I",marker)
    position = one(payload,state,"patterned header Default owner")+len(default)
    require(payload.endswith(pack("<I16xI",1,1)), "Unexpected generated patterned ModelHeader tail")
    shorter = payload[:position] + payload[position+4:-4]
    if release == 15000:
        fields = writer["STATES"]["HEADER"]["cylinder_cache"](cut.outer_radius,cut.depth)
        tail = earlier_header["HEADER_END_15000"] + earlier_header["HEADER_REMOVED_16000"]
        require(shorter.endswith(pack("<10d",0.,0.,*fields)+tail),
                "Unmeasured post-bounds patterned header fields")
        shorter = shorter[:-len(earlier_header["HEADER_REMOVED_16000"])]
    return shorter


def retarget(streams, build, leaf, measurements, writer, *, release):
    """Retarget only typed non-RF records from the generated seven-feature envelope."""
    title = PureWindowsPath(leaf).stem
    require(release in (15000,16000) and title and leaf == title+".SLDPRT" and PureWindowsPath(leaf).name == leaf,
            "Expected an earlier release and a relative generated part leaf")
    require(len(measurements) == 7, "Expected all seven generated part dimensions")
    allowed = author.COMPACT_MEMBERS
    require(streams.keys() in (allowed, allowed|{author.PMI}), "Unrecognized generated patterned envelope")
    build = Path(build).resolve()
    root, one, codecs = _codecs(build)
    cut_source, older, _, earlier, _, earlier_header = codecs
    cut = cut_source["Cut"](*measurements[:5])
    # Pattern count belongs to the driving history. All verified counts use
    # the same four rollback owners in Config-0 and CMgr.
    series = writer["SERIES"]["Series"](True, measurements[5], 2)
    expected = writer["STATES"]["compose"](title,cut,series,writer["ROUND_STATE"])
    encoders = older["encoders"](build)
    serial, history = encoders["serialization"], encoders["history"]
    core = encoders["trial"] / "source-less-native-structure"
    result = dict(streams)
    result[CONFIG] = _config(streams[CONFIG],title,build,root,release,expected[CONFIG],writer,one,codecs)
    result[MANAGER] = _manager(streams[MANAGER],title,release,expected[MANAGER],writer,one)
    result[HEADER] = result["Header2"] = _header(streams[HEADER],release,cut,expected[HEADER],writer,one,earlier_header)
    require(result[DEFINITION] == serial["encode"](minimal_styles=True), "Unmeasured generated patterned Definition")
    if release == 15000:
        result[DEFINITION] = earlier_header["definition"](streams[DEFINITION],core=core)
    require(result.pop("_MO_VERSION_17000/History") == history["encode"](), "Unmeasured generated original version history")
    ledger = older["version_history"](serial,history,encoders["header"]["SNAPSHOT_TIME"])
    xml = older["target_manifest"](result[older["MANIFEST"]],leaf)
    if release == 15000:
        ledger = earlier["_version_history"](ledger,serial)
        xml = earlier["_manifest"](xml,leaf)
    result[older["MANIFEST"]] = xml
    result[f"_MO_VERSION_{release}/History"] = ledger
    result[f"_MO_VERSION_{release}/Biography"] = result.pop("_MO_VERSION_17000/Biography")
    return dict(sorted(result.items()))

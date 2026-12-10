# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retarget the generated through-cut metadata while retaining geometry and history."""

from functools import lru_cache
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack, pack_into, unpack_from


CONFIG = "Contents/Config-0"
MANAGER = "Contents/CMgr"
HEADER = "Contents/Config-0-ModelHeader"
DEFINITION = "Contents/Definition"


@lru_cache(maxsize=4)
def _codecs(build):
    root = build / "swfiles/native_trial/cylinder_core/history-structure-expansion"
    paths = (
        "cut-core/assemble-cut.py", "version-16000/write-cylinder.py", "version-16000/configuration.py",
        "version-15000/write-cylinder.py", "version-15000/configuration.py", "version-15000/model-metadata.py",
    )
    return root, tuple(run_path(str(root / path)) for path in paths)


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _one(payload, marker, role):
    _require(payload.count(marker) == 1, f"Expected one {role} in the generated through cut")
    return payload.index(marker)


def _config(payload, title, cut, build, release, root, codecs):
    source, older, older_config, _, earlier_config, _ = codecs
    _require(payload == source["configuration"](title, cut), "Unmeasured generated through-cut Config-0")
    writer = root / "write-structured-cylinder.py"
    cylinder = older["encoders"](build)["generator"]["configuration"](title)
    contracted = older_config["encode"](cylinder, title=title, writer=writer)
    if release == 15000:
        contracted = earlier_config["contract_16000"](contracted, title=title, writer=writer)
    tag = source["MANAGER"]["class_tag"]
    bounds = (
        ("moVisualProperties_c", "moUnitsTable_c"),
        ("moRelMgr_c", "moEnvFolder_c"),
        ("moCThreadRefMgr_c", "moPrtExplViewManager_c"),
    )
    cuts = []
    for first, last in bounds:
        intervals = [(_one(buf, tag(first), first), _one(buf, tag(last), last))
                     for buf in (payload, cylinder, contracted)]
        (start, stop), (old_at, old_end), (new_at, new_end) = intervals
        _require(payload[start:stop] == cylinder[old_at:old_end], f"Through cut changes the shared {first} schema")
        cuts.append((start, stop, contracted[new_at:new_end]))
    section = 18 + unpack_from("<I", payload, 14)[0]
    _require(section + 250 == cuts[1][0] and unpack_from("<I", payload, section)[0] == len(payload) - section - 4,
             "Unexpected second through-cut configuration section framing")
    updated = bytearray(payload)
    for low, high, replacement in reversed(cuts):
        updated[low:high] = replacement
    new_section = section + len(cuts[0][2]) - (cuts[0][1] - cuts[0][0])
    pack_into("<I", updated, 14, new_section - 18)
    pack_into("<I", updated, new_section, len(updated) - new_section - 4)
    return bytes(updated)


def _manager(payload, title, cut, release, source):
    _require(payload == source["manager_with_rollback"](title, cut), "Unmeasured generated through-cut CMgr")
    api = source["MANAGER"]
    tag, wide = api["class_tag"], api["wide"]
    nested = api["manager_settings"](cut.base_body, nested=True)
    nested_at = _one(payload, nested, "nested manager settings")
    release_at = nested_at + len(nested) + 298
    atom_at = _one(payload, tag("moLinkedAtomIdNode_c"), "linked body class")
    owner = tag("moExtObject_c") + tag("moCStringHandle_c") + wide(title + ".SLDPRT")
    owner_at = _one(payload, owner + pack("<H", 0x800E) + wide(title), "two-body self reference")
    _require(payload[atom_at-8:atom_at] == pack("<2I", 2, cut.base_body), "Expected two chronological body atoms")
    mode = pack("<I", 2)
    links = bytes(8) + source["body_links"]((cut.base_body, cut.result_body), newest_first=False) + mode
    padding_at = atom_at + _one(payload[atom_at:owner_at], links, "rollback edges followed by membership mode") + len(links)
    state = wide("Default") + bytes(20) + wide("")
    default_at = owner_at + _one(payload[owner_at:], state, "external Default state") + len(wide("Default"))
    _require(payload[-8:-4] == pack("<I", 0xFFFFFFFF), "Unexpected compact CMgr tail")
    zero = bytes(4)
    edits = ((nested_at + 32, zero, b""), (release_at, pack("<I", 17000), pack("<I", release)),
             (padding_at, zero, b""), (default_at, zero, b""), (len(payload) - 4, zero, b""))
    _require(all(payload.startswith(old, at) for at, old, _ in edits), "A qualified CMgr operand is unmeasured")
    result = bytearray(payload)
    for at, old, new in reversed(edits):
        result[at:at + len(old)] = new
    return bytes(result)


def _header(payload, title, cut, build, release, codecs):
    source, older, _, _, _, earlier_header = codecs
    _require(payload == source["model_header"](title, cut), "Unmeasured generated through-cut ModelHeader")
    wide = source["MANAGER"]["wide"]
    owner = wide("Default") + bytes(16) + pack("<I", 107)
    padding_at = _one(payload, owner, "header Default state") + len(wide("Default"))
    _require(payload.endswith(pack("<I16xI", 1, 1)), "Unexpected 17000 through-cut header tail")
    short = payload[:padding_at] + payload[padding_at + 4:-4]
    if release == 15000:
        core = older["encoders"](build)["trial"] / "source-less-native-structure"
        short = earlier_header["model_header"](short, leaf=title + ".SLDPRT", radius_mm=cut.outer_radius,
                                               depth_mm=cut.depth, core=core)
    return short


def retarget(streams, build, leaf, measurements, *, release):
    """Retarget the non-RF members of an exact generated 17000 through-cut part."""
    title = PureWindowsPath(leaf).stem
    _require(leaf == title + ".SLDPRT" and PureWindowsPath(leaf).name == leaf and title
             and release in (15000, 16000), "Expected an older target and plain generated cut title")
    build = Path(build).resolve()
    root, codecs = _codecs(build)
    source, older, _, earlier, _, earlier_header = codecs
    cut = source["Cut"](*measurements)
    result = dict(streams)
    _require("Header2" not in result, "The source must be a generated compact 17000 through cut")
    result[CONFIG] = _config(streams[CONFIG], title, cut, build, release, root, codecs)
    result[MANAGER] = _manager(streams[MANAGER], title, cut, release, source)
    result[HEADER] = result["Header2"] = _header(streams[HEADER], title, cut, build, release, codecs)

    encoders = older["encoders"](build)
    serial, history = encoders["serialization"], encoders["history"]
    core = encoders["trial"] / "source-less-native-structure"
    _require(streams[DEFINITION] == serial["encode"](minimal_styles=True), "Unmeasured ordinary-part Definition")
    if release == 15000:
        result[DEFINITION] = earlier_header["definition"](streams[DEFINITION], core=core)
    _require(result.pop("_MO_VERSION_17000/History") == history["encode"](), "Unmeasured generated version history")
    target_history = older["version_history"](serial, history, encoders["header"]["SNAPSHOT_TIME"])
    target_manifest = older["target_manifest"](streams[older["MANIFEST"]], leaf)
    if release == 15000:
        target_history = earlier["_version_history"](target_history, serial)
        target_manifest = earlier["_manifest"](target_manifest, leaf)
    result[older["MANIFEST"]] = target_manifest
    result[f"_MO_VERSION_{release}/History"] = target_history
    result[f"_MO_VERSION_{release}/Biography"] = result.pop("_MO_VERSION_17000/Biography")
    return dict(sorted(result.items()))

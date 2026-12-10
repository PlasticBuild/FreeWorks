# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate a SOLIDWORKS 2022-format Sketch and Pad without reading a native part."""

from functools import lru_cache
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring


HERE = Path(__file__).resolve().parent
BUILD = HERE.parents[4]
VERSION = 15000
PREVIOUS = 16000
ORIGIN = 17000
CONFIGURATION = "Contents/Config-0"
RESOLVED = CONFIGURATION + "-ResolvedFeatures"
MODEL_HEADER = CONFIGURATION + "-ModelHeader"
MANIFEST = "swXmlContents/Features"
NS = "{http://www.solidworks.com/sw2003/schema}"


def require(valid, detail):
    if not valid:
        raise ValueError(detail)


@lru_cache(maxsize=2)
def encoders(build):
    root = build / "swfiles/native_trial/cylinder_core/history-structure-expansion"
    previous = run_path(str(root / "version-16000/write-cylinder.py"))
    header = run_path(str(HERE / "model-metadata.py"))
    config = run_path(str(HERE / "configuration.py"))
    features = run_path(str(HERE / "resolved.py"))
    return previous, header, config, features


def _manager(payload, serialize):
    linked_atom = serialize["class_tag"]("moLinkedAtomIdNode_c")
    require(payload.count(linked_atom) == 1, "Expected one native model body membership record")
    at = payload.index(linked_atom) - 166
    require(at == 1178 and unpack_from("<I", payload, at)[0] == PREVIOUS,
            "Expected the 2023 manager release field before its body membership")
    updated = bytearray(payload)
    pack_into("<I", updated, at, VERSION)
    return bytes(updated)


def _manifest(payload, leaf):
    document = fromstring(payload)
    owner, = document.findall(f"{NS}swHeader/{NS}swFile")
    source = f'swVersion="{PREVIOUS}"'.encode("ascii")
    target = f'swVersion="{VERSION}"'.encode("ascii")
    require(document.tag == NS + "swSolidWorks" and document.get("swVersion") == str(PREVIOUS)
            and owner.get("swPath") == leaf and payload.count(source) == 1,
            "Expected the previous-format part XML and its generated owner")
    return payload.replace(source, target, 1)


def _version_history(payload, serialize):
    start = serialize["class_tag"]("moVersionHistory_c") + pack("<I", 2)
    require(len(payload) == 129 and payload.startswith(start)
            and payload[38:42] == payload[89:93] == serialize["wide"]("")
            and (unpack_from("<I", payload, 42)[0], unpack_from("<I", payload, 93)[0]) == (ORIGIN, PREVIOUS),
            "Expected the measured earlier-format version history")
    return payload[:93] + pack("<I", VERSION) + payload[97:]


def payloads(build, leaf, radius, depth):
    older, metadata, config, features = encoders(build)
    streams = older["payloads"](build, leaf, radius, depth)
    support = older["encoders"](build)
    trial = support["trial"]
    legacy_root = trial / "source-less-native-structure"
    writer = trial / "history-structure-expansion/write-structured-cylinder.py"
    owner = PureWindowsPath(leaf).stem
    streams[CONFIGURATION] = config["contract_16000"](streams[CONFIGURATION], title=owner, writer=writer)
    streams[RESOLVED] = features["retarget_resolved_features"](streams[RESOLVED], leaf)
    streams["Contents/CMgr"] = _manager(streams["Contents/CMgr"], support["serialization"])
    streams[MODEL_HEADER] = metadata["model_header"](streams[MODEL_HEADER], leaf=leaf, radius_mm=radius,
                                                     depth_mm=depth, core=legacy_root)
    streams["Header2"] = streams[MODEL_HEADER]
    streams["Contents/Definition"] = metadata["definition"](streams["Contents/Definition"], core=legacy_root)
    streams[MANIFEST] = _manifest(streams[MANIFEST], leaf)
    streams[f"_MO_VERSION_{VERSION}/History"] = _version_history(
        streams.pop(f"_MO_VERSION_{PREVIOUS}/History"), support["serialization"])
    streams[f"_MO_VERSION_{VERSION}/Biography"] = streams.pop(f"_MO_VERSION_{PREVIOUS}/Biography")
    return dict(sorted(streams.items()))


def build_part(leaf, radius, depth):
    streams = payloads(BUILD, leaf, radius, depth)
    older = encoders(BUILD)[0]["encoders"](BUILD)
    raw = older["archive"]["build"](streams)
    parsed = older["reader"]["parse_archive"](raw)
    require({key: entry.expanded for key, entry in parsed.streams.items()} == streams,
            "The generated 2022-format streams did not survive the archive readback")
    return raw


# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author an experimental 2023-format cylinder from typed records and dimensions."""

from functools import lru_cache
from math import isfinite
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack, unpack_from
from xml.etree.ElementTree import fromstring


HERE = Path(__file__).resolve().parent
BUILD = HERE.parents[4]
TARGET = 16000
SOURCE = 17000
DATE_CODE = 2024282
HEADER = "Contents/Config-0-ModelHeader"
MANIFEST = "swXmlContents/Features"
NS = "{http://www.solidworks.com/sw2003/schema}"


@lru_cache(maxsize=1)
def encoders(build):
    trial = build / "swfiles/native_trial/cylinder_core"
    generator = run_path(str(trial / "history-structure-expansion/write-structured-cylinder.py"))
    core = trial / "source-less-native-structure"
    return {
        "trial": trial, "generator": generator,
        "header": run_path(str(core / "model-header-branch/model-header.py")),
        "serialization": run_path(str(core / "definition.py")),
        "history": run_path(str(core / "version-history.py")),
        "archive": run_path(str(core / "native-container.py")),
        "reader": run_path(str(trial / "standalone-feature-writer.py")),
    }


def require(valid, message):
    if not valid:
        raise ValueError(message)


def model_header(serial, archive, leaf, radius, depth):
    model = archive["cylinder_header"](leaf, "FreeWorks", radius, depth)
    data = archive["encode"](model)
    default_owner = serial["wide"]("Default")
    path_owner = serial["wide"](leaf)
    require(data.count(path_owner) == 1 and data.count(default_owner) == 1,
            "Expected one external model path and active configuration in ModelHeader")
    end = data.index(default_owner) + len(default_owner)
    require(data.index(path_owner) < end and data[end:end + 20] == bytes(16) + pack("<I", 107)
            and data[-24:] == pack("<I16xI", 1, 1), "Unknown generated ModelHeader owner or tail")
    return data[:end] + data[end + 4:-4]


def version_history(serial, native_history, snapshot):
    """Encode the measured earlier-format save after the generator's origin row."""
    wide = serial["wide"]
    header = serial["class_tag"]("moVersionHistory_c")
    origin = native_history["encode"](stream_version=SOURCE, date_code=DATE_CODE)
    trailer = pack("<III10x", 0, 0xffffffff, 20)
    require(origin.startswith(header + pack("<I", 1)) and origin.endswith(trailer) and len(origin) == 101,
            "Unknown generated version-history framing")
    target_row = (pack("<H4xI", 3, snapshot) + wide("") + pack("<IHI", TARGET, 0x8003, 1)
                  + pack("<I", DATE_CODE))
    return header + pack("<I", 2) + origin[len(header) + 4:-len(trailer)] + target_row + trailer


def target_manifest(payload, leaf):
    root = fromstring(payload)
    file, = root.findall(f"./{NS}swHeader/{NS}swFile")
    source = f'swVersion="{SOURCE}"'.encode("ascii")
    target = f'swVersion="{TARGET}"'.encode("ascii")
    require(root.tag == NS + "swSolidWorks" and root.get("swVersion") == str(SOURCE)
            and file.get("swPath") == leaf and payload.count(source) == 1,
            "Unknown generated Features manifest")
    return payload.replace(source, target, 1)


def payloads(build, leaf, radius, depth):
    """Build native streams solely from the supplied leaf and live cylinder dimensions."""
    name = PureWindowsPath(leaf)
    require(leaf == name.name and name.suffix == ".SLDPRT" and 0 < len(name.stem) <= 90
            and name.stem.isascii() and name.stem.isprintable()
            and all(isfinite(value) and value > 0 for value in (radius, depth)),
            "Expected a relative part leaf and positive finite cylinder dimensions")
    enc = encoders(build)
    writer = enc["generator"]
    config = run_path(str(HERE / "configuration.py"))["encode"]
    meta = run_path(str(HERE / "manager.py"))
    rf = run_path(str(HERE / "resolved.py"))["encode_history"]
    source_config = writer["configuration"](name.stem)
    target_history = rf(enc["trial"] / "history-structure-expansion/resolved-displays/encode-displays.py",
                        leaf, radius, depth, target_release=TARGET)
    schema = build / "swfiles/sw2fc/xt.py"
    settings_writer = enc["trial"] / "history-structure-expansion/write-structured-cylinder.py"
    core = enc["trial"] / "source-less-native-structure"
    streams = writer["CORE"]["assemble_payloads"](name.stem, radius, depth, schema,
                                                 config(source_config, title=name.stem, writer=settings_writer), target_history)
    streams["Contents/CMgr"] = meta["manager"](streams["Contents/CMgr"], core=core)
    streams["Contents/Definition"] = meta["definition"](streams["Contents/Definition"], core=core)
    streams[HEADER] = model_header(enc["serialization"], enc["header"], leaf, radius, depth)
    streams["Header2"] = streams[HEADER]
    streams[MANIFEST] = target_manifest(streams[MANIFEST], leaf)
    streams.pop(f"_MO_VERSION_{SOURCE}/History")
    streams[f"_MO_VERSION_{TARGET}/Biography"] = streams.pop(f"_MO_VERSION_{SOURCE}/Biography")
    streams[f"_MO_VERSION_{TARGET}/History"] = version_history(
        enc["serialization"], enc["history"], enc["header"]["SNAPSHOT_TIME"])
    return dict(sorted(streams.items()))


def build_part(leaf, radius, depth):
    members = payloads(BUILD, leaf, radius, depth)
    enc = encoders(BUILD)
    raw = enc["archive"]["build"](members)
    readback = enc["reader"]["parse_archive"](raw)
    require({name: item.expanded for name, item in readback.streams.items()} == members,
            "The 2023-format archive failed exact stream readback")
    history = members[f"_MO_VERSION_{TARGET}/History"]
    require(len(history) == 129 and unpack_from("<I", history, 24)[0] == 2
            and (unpack_from("<I", history, 42)[0], unpack_from("<I", history, 93)[0]) == (SOURCE, TARGET)
            and fromstring(members[MANIFEST]).get("swVersion") == str(TARGET),
            "The version history and Features XML do not identify the intended target")
    return raw


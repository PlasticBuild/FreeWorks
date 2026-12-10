# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build a captured mirror recipe and apply it without an after-save at runtime."""
import base64
from hashlib import sha256
import json
from pathlib import Path
import runpy
import struct
import sys

ROOT = Path(__file__).resolve().parent
CONFIG = "Contents/Config-0"
FEATURES = CONFIG + "-ResolvedFeatures"
PARTITION = CONFIG + "-Partition"
KEYWORDS = "swXmlContents/KeyWords"
MIRROR_RECORD_OFFSET = 24555


def bytes_from(archive, name):
    return archive.streams[name].expanded


def make_history(base, tail):
    history = bytearray(base)
    assert struct.unpack_from("<IH", history) == (112, 22)
    assert history[604] == 5 and history[-4:] == b"\0" * 4
    struct.pack_into("<IH", history, 0, 113, 23)
    history[604] = 6
    for position in (771, 890, 1009, 1128):
        for offset, old in ((position, 0x8079), (position + 24, 0x807b)):
            assert struct.unpack_from("<H", history, offset)[0] == old
            struct.pack_into("<H", history, offset, old + 1)
    row = bytearray(history[1128:1247])
    assert struct.unpack_from("<I", row, 111)[0] == 47
    struct.pack_into("<I", row, 111, 48)
    history[1247:1247] = row
    history[-4:] = tail
    return history


def make_config(base):
    config = bytearray(base)
    row = bytearray(config[2922:3010])
    assert struct.unpack_from("<4I", row) == (103, 0, 47, 47)
    struct.pack_into("<4I", row, 0, 104, 0, 48, 48)
    struct.pack_into("<I", config, 2926, 1)
    config[2922:2922] = row
    for position, old, increment in ((2856, 22316, 88), (2866, 103, 1), (2870, 3, 1)):
        assert struct.unpack_from("<I", config, position)[0] == old
        struct.pack_into("<I", config, position, old + increment)
    for position in (21331, 21652, 22274, 22414, 22624, 22834, 23046,
                     23254, 23468, 23688, 23908, 24364, 24374, 24656, 24959):
        config[position] += 1
    return config


def capture(api, stages, path):
    first, previous, after, resave = map(api["read_archive"], stages)
    native = bytes_from(after, FEATURES)
    control = bytes_from(resave, FEATURES)
    tail = native[MIRROR_RECORD_OFFSET:]
    expected_prefixes = [make_history(bytes_from(a, FEATURES), tail)
                         for a in (first, previous)]
    assert len(native) == len(control) == len(expected_prefixes[0]) == len(expected_prefixes[1])
    assert tail.startswith(b"\xff\xff\x01\x00\x11\x00moMirrorPattern_c")
    before = expected_prefixes[1]
    # Only persist bytes that differ from the preceding verifiable history and
    # survive the unchanged resave. This is a witness recipe for this topology.
    mask = [(i, after_value) for i, (old, after_value, repeated) in
            enumerate(zip(before[:MIRROR_RECORD_OFFSET], native[:MIRROR_RECORD_OFFSET], control[:MIRROR_RECORD_OFFSET]))
            if old != after_value and after_value == repeated]
    recipe = {
        "source_hashes": [sha256(a.data).hexdigest() for a in (first, previous)],
        "captured_mirror_record": base64.b64encode(tail).decode("ascii"),
        "captured_solid_partition": base64.b64encode(bytes_from(after, PARTITION)).decode("ascii"),
        "reference_edits": mask,
    }
    with path.open("x", encoding="utf-8") as file:
        json.dump(recipe, file, indent=2)
    print("Captured", len(mask), "stable existing-history byte edits; mirror record", len(tail), "bytes.")


def apply(api, source, recipe, destination):
    archive = api["read_archive"](source)
    p = json.loads(recipe.read_text(encoding="utf-8"))
    if sha256(archive.data).hexdigest() not in p["source_hashes"]:
        raise ValueError("Unverified source for this captured mirror topology")
    decode = lambda key: base64.b64decode(p[key], validate=True)
    history = make_history(bytes_from(archive, FEATURES), decode("captured_mirror_record"))
    for position, value in p["reference_edits"]:
        if not 0 <= position < MIRROR_RECORD_OFFSET:
            raise ValueError("Reference edit outside existing history")
        history[position] = value
    keywords = bytes_from(archive, KEYWORDS)
    pattern = b'<Feature id="47" Name="LPattern1" Type="LPattern">'
    assert keywords.count(pattern) == 1 and b'Name="Mirror1"' not in keywords
    end = keywords.index(b"</Feature>", keywords.index(pattern)) + len(b"</Feature>")
    changes = {
        CONFIG: bytes(make_config(bytes_from(archive, CONFIG))),
        FEATURES: bytes(history),
        PARTITION: decode("captured_solid_partition"),
        KEYWORDS: keywords[:end] + b'<Feature id="48" Name="Mirror1" Type="Mirror"/>' + keywords[end:],
    }
    result = api["rewrite_archive"](archive, changes, relocate=True)
    with destination.open("xb") as file:
        file.write(result)
    print(f"{destination.name}: standalone fixture synthesis {len(result)} bytes")


def guard(event, _args):
    if event.startswith(("subprocess.", "socket.", "ctypes.", "winreg.", "os.exec", "os.spawn")):
        raise RuntimeError(f"Vendor/external operation denied: {event}")


if __name__ == "__main__":
    sys.addaudithook(guard)
    api = runpy.run_path(str(ROOT / "standalone-feature-writer.py"))
    mode, *args = sys.argv[1:]
    if mode == "capture":
        capture(api, [Path(s) for s in args[:4]], Path(args[4]))
    elif mode == "apply":
        apply(api, *map(Path, args))
    else:
        raise ValueError(mode)


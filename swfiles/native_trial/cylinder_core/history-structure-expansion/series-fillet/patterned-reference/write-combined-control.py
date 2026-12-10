"""Generate an experimental seven-feature part for structural and offline checks."""

from argparse import ArgumentParser
from dataclasses import replace
from pathlib import Path
from runpy import run_path
from struct import pack_into
import sys


HERE = Path(__file__).resolve().parent
STRUCTURE = HERE.parents[1]
ENVELOPE = run_path(str(HERE / "compose-series-fillet-envelope.py"))
RELOCATE = run_path(str(HERE / "relocate-cylinder-fillet.py"))
MIRROR = run_path(str(STRUCTURE / "mirror/encode-mirror-prefix.py"))
BINDINGS, SERIES, CORE = (ENVELOPE[name] for name in ("BINDINGS", "SERIES", "CORE"))


def trial_identity():
    boss = BINDINGS["Producer"](32, ENVELOPE["EPOCH_BOSS"])
    rounded = BINDINGS["Producer"](50, ENVELOPE["EPOCH_ROUND"])
    # These namespace IDs are the qualified simple fillet's displacement from
    # the body match, projected onto the mirror body. They need native replay.
    mark = ENVELOPE["MIRROR_BODY_MATCH"]
    return BINDINGS["Binding"](active_body=104, previous_feature=48, fillet=rounded, cap=boss, wall=boss,
                               radius_parameter=49, body_match=mark, input_edge=mark + 6, result_face=mark + 321)


def history(filename, title, cut, series, radius, binding):
    measured = (cut.outer_radius, cut.depth, cut.hole_x, cut.hole_y, cut.hole_radius, series.pitch)
    mirror = bytearray(MIRROR["feature_history"](filename, title, *(value / 1000 for value in measured)))
    pack_into("<H", mirror, 4, 24)
    windows_time = (binding.fillet.epoch + 11644473600) * 10_000_000
    high, low = windows_time >> 32, windows_time & 0xffffffff
    stamp = replace(BINDINGS["BASE"]["STAMP"], revision=ENVELOPE["MIRROR_REVISION"],
                    filetime_high=high, filetime_low=low)
    old = BINDINGS["encode_fragment"](cut.outer_radius / 1000, cut.depth / 1000, radius / 1000, binding, stamp=stamp)
    suffix, references, _classes, end = RELOCATE["relocate"](old)
    if len(suffix) != len(old) or references[231] != 237 or end != 472:
        raise ValueError("Unexpected relocation of the fillet after the measured mirror")
    return bytes(mirror) + suffix, (high, low)


def write(output, schema, outer, depth, hole_x, hole_y, hole_radius, pitch, radius):
    title = output.stem
    cut = SERIES["BASE"]["Cut"](outer, depth, hole_x, hole_y, hole_radius)
    series = SERIES["Series"](True, pitch)
    binding = trial_identity()
    resolved, stamp = history(output.name, title, cut, series, radius, binding)
    config = ENVELOPE["configuration"](title, cut, series, binding)
    streams = CORE["assemble_payloads"](title, outer, depth, schema, config, resolved)
    streams.update({
        "Contents/CMgr": ENVELOPE["manager"](title, cut, series, binding, stamp),
        "Contents/Config-0-ModelHeader": ENVELOPE["header"](cut, output.name, "FreeWorks", binding.fillet),
        "Contents/Config-0-Partition": ENVELOPE["geometry"](cut, series, radius, schema),
        SERIES["CARRIER"]["KEYWORDS_STREAM"]: ENVELOPE["keywords"](title, cut, series, binding, radius),
    })
    CORE["write_part"](output, outer, depth, streams)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("schema", type=Path)
    for name, value in (("outer", 24.0), ("depth", 16.0), ("hole_x", 5.0), ("hole_y", 0.0),
                        ("hole_radius", 4.0), ("pitch", 10.0), ("radius", 2.35)):
        parser.add_argument(f"--{name.replace('_', '-')}", type=float, default=value)
    sys.addaudithook(ENVELOPE["NATIVE_ROUND"]["CYLINDER"]["block_cad_sources"])
    write(**vars(parser.parse_args()))

"""Generate the measured cylindrical cut, pattern, mirror and top fillet."""

from argparse import ArgumentParser
from dataclasses import replace
import json
from math import inf, nextafter
from pathlib import Path
from runpy import run_path
from struct import pack_into
import sys


HERE = Path(__file__).resolve().parent
PRINT = run_path(str(HERE / "write-combined-control.py"))
ENVELOPE = PRINT["ENVELOPE"]
STATES = run_path(str(HERE.parent / "envelope-reconciliation/encode-witnessed-envelope.py"))
SERIES, CORE, BINDINGS = (PRINT[name] for name in ("SERIES", "CORE", "BINDINGS"))
MIRROR, RELOCATE = PRINT["MIRROR"], PRINT["RELOCATE"]
FIELDS = json.loads((HERE / "combined-prefix-fields.json").read_text(encoding="utf-8"))
WITNESS = "04-top-fillet-radius-edit-resave"
ROUND_STATE = STATES["SaveState"](
    body_match=4681, next_marker=133, env_revision=344, env_filetime=(31293242, 2984550139),
    producer=50, revision=354,
    stamps=((40, 31293242, 2984610152), (47, 31293242, 2984610152), (48, 31293242, 2984635293),
            (32, 31293242, 2984580155), (50, 31293242, 2984645306)),
    header_mark=216, owner_snapshot=1795871796, tail_snapshot=1795871796,
    created=1795871794, modified=1795871795,
)


def prefix(owner_path, owner_title, measures, *, instances=2):
    previous = bytearray(MIRROR["feature_history"](owner_path, owner_title, *measures, instances=instances))
    owner_units = [len(item.encode("utf-16-le")) // 2 for item in (owner_path, owner_title)]
    deltas = [2 * (value - reference) for value, reference in zip(owner_units, FIELDS["owner_widths"], strict=True)]
    if len(previous) != FIELDS["length"] + sum(deltas) or previous[-4:] != bytes(4):
        raise ValueError("The typed mirror prefix has a different shape or final record")
    pivots = FIELDS["owner_ends"]
    for offset, wanted, replacement in FIELDS["fields"]:
        local = offset + sum(delta for pivot, delta in zip(pivots, deltas, strict=True) if offset >= pivot)
        if previous[local] != wanted:
            raise ValueError(f"The typed ancestor field no longer matches at {offset}")
        previous[local] = replacement
    item = bytearray(MIRROR["CUT"]["DEFAULTS"]["history_item"](50, False))
    MIRROR["shift"](item, 0, (0, 24), 3)
    pack_into("<I", item, len(item) - 4, ROUND_STATE.created)
    insert = FIELDS["insert_at"]
    return bytes(previous[:insert] + item + previous[insert:-4])


def history(owner_path, owner_title, cut, series, radius):
    measures = tuple(item / 1000 for item in (cut.outer_radius, cut.depth, cut.hole_x, cut.hole_y,
                                               cut.hole_radius, series.pitch))
    stock = prefix(owner_path, owner_title, measures, instances=series.count)
    boss = BINDINGS["Producer"](32, ENVELOPE["EPOCH_BOSS"])
    fillet = BINDINGS["Producer"](50, ROUND_STATE.created)
    match = ROUND_STATE.body_match
    binding = BINDINGS["Binding"](
        active_body=104, previous_feature=48, fillet=fillet, cap=boss, wall=boss, radius_parameter=49,
        body_match=match, input_edge=match+6, result_face=match+612, mark_revision=123,
        operation_header=61, favorite_token=0x72634163, parameter_reference_kind=5, radial_selection_kind=0,
    )
    _, high, low = ROUND_STATE.stamps[-1]
    stamp = replace(BINDINGS["BASE"]["STAMP"], revision=353, filetime_high=high, filetime_low=low)
    outer, depth = measures[:2]
    rounded = radius / 1000
    raw = BINDINGS["encode_fragment"](outer, depth, rounded, binding, stamp=stamp,
                                       major=nextafter(outer, inf)-rounded)
    suffix, pointers, _classes, end = RELOCATE["relocate"](raw, target_prefix=WITNESS)
    if end != 475 or (pointers[315], pointers[325], pointers[231]) != (403, 413, 240):
        raise ValueError("The witnessed body and edge identities did not bind")
    return stock + suffix, binding


def payloads(output, schema, outer, depth, hole_x, hole_y, hole_radius, pitch, radius, *, instances=2):
    title = output.stem
    cut = SERIES["BASE"]["Cut"](outer, depth, hole_x, hole_y, hole_radius)
    series = SERIES["Series"](True, pitch, instances)
    resolved, binding = history(output.name, title, cut, series, radius)
    streams = STATES["compose"](title, cut, series, ROUND_STATE)
    result = CORE["assemble_payloads"](title, outer, depth, schema, streams["Contents/Config-0"], resolved)
    result.update(streams)
    result.update({
        "Contents/Config-0-Partition": ENVELOPE["geometry"](cut, series, radius, schema),
        SERIES["CARRIER"]["KEYWORDS_STREAM"]: ENVELOPE["keywords"](title, cut, series, binding, radius),
    })
    return result


def write(output, schema, outer, depth, hole_x, hole_y, hole_radius, pitch, radius, *, instances=2):
    result = payloads(output, schema, outer, depth, hole_x, hole_y, hole_radius, pitch, radius, instances=instances)
    CORE["write_part"](output, outer, depth, result)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("schema", type=Path)
    for name, value in (("outer", 24.0), ("depth", 16.0), ("hole_x", 5.0), ("hole_y", 0.0),
                        ("hole_radius", 4.0), ("pitch", 10.0), ("radius", 2.35)):
        parser.add_argument(f"--{name.replace('_', '-')}", type=float, default=value)
    sys.addaudithook(ENVELOPE["NATIVE_ROUND"]["CYLINDER"]["block_cad_sources"])
    write(**vars(parser.parse_args()))

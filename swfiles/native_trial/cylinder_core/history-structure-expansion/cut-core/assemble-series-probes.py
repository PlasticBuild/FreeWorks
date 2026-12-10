"""Qualify generated configuration, geometry, and headers for the pattern and mirror."""

from argparse import ArgumentParser
from dataclasses import dataclass, replace
from pathlib import Path
from runpy import run_path
from struct import pack, unpack_from
from xml.etree import ElementTree as XML
from zlib import compress


HERE = Path(__file__).resolve().parent
BASE = run_path(str(HERE / "assemble-cut.py"))
API = BASE["API"]
CARRIER, HEADER = BASE["CARRIER"], BASE["HEADER"]
BODY, DETAIL, VIEWS = BASE["BODY"], BASE["DETAIL"], BASE["VIEWS"]
SOLID, CORE = BASE["SOLID"], BASE["CORE"]
RECIPE = HERE.parent / "config/default-drafting-records.json"


@dataclass(frozen=True)
class Series:
    mirror: bool
    pitch: float = 10.0
    count: int = 2


def configured_atoms(series, cut):
    chronology = [(cut.base_body, cut.boss_id), (cut.result_body, cut.cut_id), (103, 47)]
    if series.mirror:
        chronology.append((104, 48))
    return tuple(reversed(chronology))


def configuration(series, cut, title):
    (body_id, operation_id), *previous = configured_atoms(series, cut)
    style_flag = VIEWS["Settings"](prior_atom_count=len(previous), next_body_id=cut.base_body)
    styling = DETAIL["encode_defaults"](RECIPE) + VIEWS["encode"](style_flag)
    match, next_marker = (3948, 113) if series.mirror else (2628, 110)
    identity = BODY["PartIdentity"](title, body_id, operation_id, match, next_marker,
                                    tuple(BODY["RolledBackBody"](*item) for item in previous))
    return BODY["prefix"](identity, len(styling)) + styling


def geometry(series, cut, schema):
    holes = [SOLID["Hole"](cut.hole_x + index * series.pitch, cut.hole_y, cut.hole_radius)
             for index in range(series.count)]
    if series.mirror:
        holes.append(SOLID["Hole"](-cut.hole_x, cut.hole_y, cut.hole_radius))
    xt = SOLID["GRAPH"]["load_xt"](schema)
    _, body = SOLID["generate_partition"](xt, cut.outer_radius, cut.depth, holes)
    payload = compress(body, 9)
    return (pack("<I", len(payload) + 32) + CORE["PARTITION_MARKER"] +
            pack("<II", len(body), len(payload)) + payload + bytes(8))


def keywords(series, cut, title):
    root = XML.fromstring(BASE["keywords"](title, cut)[1:])
    pattern = XML.SubElement(root, "Feature", id="47", Name="LPattern1", Type="LPattern")
    XML.SubElement(pattern, "Dimension", Name="D3").text = f"{series.pitch / 25.4:.2f}"
    XML.SubElement(pattern, "Dimension", Name="D1").text = str(series.count)
    if series.mirror:
        XML.SubElement(root, "Feature", id="48", Name="Mirror1", Type="Mirror")
    return CARRIER["xml_stream"](root, b"\x86")


def header(series, cut, title):
    source = HEADER["cylinder_header"](f"{title}.SLDPRT", "FreeWorks", cut.outer_radius, cut.depth)
    created = (HEADER["Stamp"](HEADER["Event"].CREATED, HEADER["FEATURE_TIME"]),)
    log = (
        *source.log[:-2], replace(source.log[-2], object_id=cut.first_sketch_id),
        replace(source.log[-1], object_id=cut.boss_id),
        HEADER["ObjectLog"](cut.cut_sketch_id, "Sketch2", created),
        HEADER["ObjectLog"](cut.cut_id, "Cut-Extrude1", created), HEADER["ObjectLog"](47, "LPattern1", created),
    )
    if series.mirror:
        log += (HEADER["ObjectLog"](48, "Mirror1", created),)
    return HEADER["encode"](replace(source, log=log, next_object_id=log[-1].object_id + 1))


def atom_entries(configuration_bytes):
    marker = configuration_bytes.index(b"moAtom_c") + len(b"moAtom_c")
    count, = unpack_from("<I", configuration_bytes, marker - len(b"moAtom_c") - 10)
    return tuple(configuration_bytes[marker + 88 * i:marker + 88 * i + 86] for i in range(count))


def generate_streams(series, cut, title, schema, history, manager=None):
    expected_map = (113, 23) if series.mirror else (112, 22)
    if not isinstance(history, bytes) or not history.startswith(pack("<IH", *expected_map)):
        raise ValueError("Feature history does not use the selected body's object map")
    config = configuration(series, cut, title)
    entries = CORE["assemble_payloads"](title, cut.outer_radius, cut.depth, schema, config, history)
    if manager is None:
        manager = BASE["model_manager"](title, tuple(reversed(configured_atoms(series, cut))))
    entries.update({
        "Contents/CMgr": manager, "Contents/Config-0-Partition": geometry(series, cut, schema),
        "Contents/Config-0-ModelHeader": header(series, cut, title),
        CARRIER["KEYWORDS_STREAM"]: keywords(series, cut, title),
    })
    return entries


def write_controls(series, cut, source, schema, destination, *, generated_manager):
    part = API["read_archive"](source)
    streams = {name: stream.expanded for name, stream in part.streams.items()}
    label = "Mirror" if series.mirror else "Linear-Pattern"
    candidates = []
    for suffix in ("Only-History-Retained",) if generated_manager else ("Config", "Reduced"):
        path = destination / f"FreeWorks-{label}-{suffix}.SLDPRT"
        config = configuration(series, cut, path.stem)
        if atom_entries(config) != atom_entries(streams["Contents/Config-0"]):
            raise ValueError("Generated rollback map does not match the native atom list")
        if suffix == "Config":
            entries = streams | {"Contents/Config-0": config, "Contents/Config-0-Partition": geometry(series, cut, schema)}
        else:
            history = streams["Contents/Config-0-ResolvedFeatures"]
            manager = None if generated_manager else streams["Contents/CMgr"]
            entries = generate_streams(series, cut, path.stem, schema, history, manager)
        candidates.append((path, entries))
    for path, entries in candidates:
        CORE["write_part"](path, cut.outer_radius, cut.depth, entries)


if __name__ == "__main__":
    options = ArgumentParser(description=__doc__)
    for field in ("pattern", "mirror", "schema", "output"):
        options.add_argument(field, type=Path)
    options.add_argument("--generated-manager", action="store_true")
    options.add_argument("--pattern-pitch", type=float, default=10.0)
    args = options.parse_args()
    args.output.mkdir()
    for fixture, mirror in ((args.pattern, False), (args.mirror, True)):
        pitch = 10.0 if mirror else args.pattern_pitch
        write_controls(Series(mirror, pitch), BASE["Cut"](), fixture, args.schema, args.output,
                       generated_manager=args.generated_manager)

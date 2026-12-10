"""Author the measured cylinder with a generated archive, metadata, and solid."""

from argparse import ArgumentParser
from hashlib import sha256
from math import isfinite
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from zlib import compress


HERE = Path(__file__).resolve().parent
WORK = HERE.parent
CONFIG_STREAM = "Contents/Config-0"
FEATURES_STREAM = CONFIG_STREAM + "-ResolvedFeatures"
PARTITION_MARKER = bytes.fromhex("231dd571da8148a2a85898b21b89ef99")


def retune_config_arena(payload, title, wide):
    """Replace the retained configuration arena's authoring name field."""
    old = wide("FreeWorksCylinder")
    if len(payload) != 24463 or payload[44:44 + len(old)] != old:
        raise ValueError("Expected the verified reduced configuration arena")
    secondary = unpack_from("<I", payload, 14)[0] + 18
    if unpack_from("<I", payload, secondary)[0] != len(payload) - secondary - 4:
        raise ValueError("Inconsistent cylinder configuration block length")
    new = wide(title)
    updated = bytearray(payload[:44] + new + payload[44 + len(old):])
    pack_into("<I", updated, 14, secondary + len(new) - len(old) - 18)
    return updated


def retune_feature_owner(payload, title, wide, *, path=None):
    """Write a relative self-reference inside the boss's face chooser."""
    def read_wide(at):
        if payload[at:at + 3] != b"\xff\xfe\xff":
            raise ValueError("Expected a Unicode CString in the boss self-reference")
        end = at + 4 + 2 * payload[at + 3]
        return payload[at + 4:end].decode("utf-16-le"), end

    path_at = 9832
    earlier_path, class_at = read_wide(path_at)
    if payload[class_at:class_at + 2] != pack("<H", 0x80ed):
        raise ValueError("Unexpected boss self-reference class slot")
    earlier_title, tail_at = read_wide(class_at + 2)
    if not earlier_path.casefold().endswith(f"\\{earlier_title}.sldprt".casefold()):
        raise ValueError("Boss's owner pathname and title disagree")
    path = f"{title}.SLDPRT" if path is None else path
    return payload[:path_at] + wide(path) + pack("<H", 0x80ed) + wide(title) + payload[tail_at:]


def geometry_frame(radius, depth, schema):
    generator = run_path(str(WORK / "generate-parasolid-13006-cylinder.py"))
    xt = generator["GRAPH"]["load_xt"](schema)
    generated = generator["generate"](xt, radius, depth)
    compressed = compress(generated, 9)
    return (pack("<I", len(compressed) + 32) + PARTITION_MARKER
            + pack("<II", len(generated), len(compressed)) + compressed + bytes(8))


def assemble_payloads(title, radius, depth, schema, config, history, *, template=False):
    if not title or not all(isfinite(n) and n > 0 for n in (radius, depth)):
        raise ValueError("Expected a named cylinder with positive finite dimensions")
    part_name = f"{title}.SLDPRT"
    definition = run_path(str(HERE / "definition.py"))
    manager = run_path(str(HERE / "config-manager.py"))
    version_history = run_path(str(HERE / "version-history.py"))
    biography = run_path(str(HERE / "biography.py"))
    header = run_path(str(HERE / "model-header-branch/model-header.py"))
    xml = run_path(str(HERE / "carrier-branch/carrier-controls.py"))
    options = manager["Configuration"](title)
    model = header["cylinder_header"](part_name, "FreeWorks", radius, depth)
    return {
        "Contents/CMgr": manager["encode"](options),
        "Contents/CnfgObjs": pack("<I", 0) + definition["wide"]("") * 2,
        CONFIG_STREAM: config,
        CONFIG_STREAM + "-ModelHeader": header["encode"](model),
        CONFIG_STREAM + "-Partition": geometry_frame(radius, depth, schema),
        FEATURES_STREAM: history,
        "Contents/Definition": definition["encode"](template=template, minimal_styles=True),
        "Contents/eModelLic": pack("<I", 4),
        "_MO_VERSION_17000/Biography": biography["encode"](record=False),
        "_MO_VERSION_17000/History": version_history["encode"](),
        xml["MODEL_STREAM"]: xml["generate_index"](part_name),
        xml["KEYWORDS_STREAM"]: xml["generate_keywords"](part_name, radius, depth),
    }


def build_payloads(title, radius, depth, schema, config, history):
    definition = run_path(str(HERE / "definition.py"))
    feature = run_path(str(HERE / "resolved-branch/resolved-records.py"))
    configuration = retune_config_arena(config, title, definition["wide"])
    generated_features = feature["write_history"](history, radius, depth)
    generated_features = retune_feature_owner(generated_features, title, definition["wide"])
    return assemble_payloads(title, radius, depth, schema, configuration, generated_features)


def write_part(design_path, radius, depth, streams, *, template=False):
    extension = ".prtdot" if template else ".sldprt"
    if design_path.suffix.casefold() != extension:
        raise ValueError(f"The output path must name a new {extension.upper()} file")
    archive = run_path(str(HERE / "native-container.py"))["build"](streams)
    parse = run_path(str(WORK / "standalone-feature-writer.py"))["parse_archive"]
    parsed = parse(archive)
    if tuple(parsed.streams) != tuple(streams) or any(
        parsed.streams[key].expanded != value for key, value in streams.items()
    ):
        raise ValueError("Generated archive failed exact decoder readback")
    with design_path.open("xb") as handle:
        handle.write(archive)
    print(f"{design_path.name}: {len(streams)} streams, R{radius:g} × {depth:g} mm, SHA-256 {sha256(archive).hexdigest()}")


def write(design_path, radius, depth, schema, config, history):
    streams = build_payloads(design_path.stem, radius, depth, schema, config, history)
    write_part(design_path, radius, depth, streams)


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("design_path", "schema", "config_arena", "feature_arena"):
        parser.add_argument(name, type=Path)
    parser.add_argument("radius", type=float)
    parser.add_argument("depth", type=float)
    args = parser.parse_args()
    write(args.design_path, args.radius, args.depth, args.schema,
          args.config_arena.read_bytes(), args.feature_arena.read_bytes())


if __name__ == "__main__":
    main()

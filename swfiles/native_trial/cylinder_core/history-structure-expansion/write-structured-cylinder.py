"""Author the measured version-17000 cylinder with a generated Config-0."""

from argparse import ArgumentParser
from pathlib import Path
from runpy import run_path


HERE = Path(__file__).resolve().parent
WORK = HERE.parent
CORE = run_path(str(WORK / "source-less-native-structure/write-cylinder-core.py"))
CONFIG = HERE / "config"
RECIPE = CONFIG / "default-drafting-records.json"


def configuration(title, *, font=None):
    part = run_path(str(CONFIG / "part-records.py"))
    detail = run_path(str(CONFIG / "detailing-records.py"))
    defaults = run_path(str(HERE / "config-tail/encode-tail.py"))
    ending = detail["encode_defaults"](RECIPE, font=font) + defaults["encode"]()
    return part["prefix"](part["PartIdentity"](title), len(ending)) + ending


def feature_history(output, radius, depth, *, match_display_depth=False):
    history = run_path(str(HERE / "resolved-displays/encode-displays.py"))
    binding = history["RF"]["Binding"](output.with_suffix(".SLDPRT").name, output.stem)
    return history["encode_history"](binding, history["Display"](radius, depth), chooser_matches_geometry=True,
                                     match_display_depth=match_display_depth)


def write(output, radius, depth, schema, *, font=None, partition=None):
    template = output.suffix.casefold() == ".prtdot"
    config = configuration(output.stem, font=font)
    upgraded = feature_history(output, radius, depth)
    streams = CORE["assemble_payloads"](output.stem, radius, depth, schema, config, upgraded, template=template)
    if partition is not None:
        streams["Contents/Config-0-Partition"] = partition
    CORE["write_part"](output, radius, depth, streams, template=template)


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("output", "schema"):
        parser.add_argument(name, type=Path)
    parser.add_argument("radius", type=float)
    parser.add_argument("depth", type=float)
    parser.add_argument("--font", default=None)
    args = parser.parse_args()
    write(args.output, args.radius, args.depth, args.schema, font=args.font)


if __name__ == "__main__":
    main()

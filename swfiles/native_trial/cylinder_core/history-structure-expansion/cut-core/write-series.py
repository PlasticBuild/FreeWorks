"""Write the measured linear pattern and optional Right Plane mirror of a through cut."""

from argparse import ArgumentParser
from pathlib import Path
from runpy import run_path
import sys


HERE = Path(__file__).resolve().parent
ARCHIVE = run_path(str(HERE / "assemble-series-probes.py"))
PATTERN = run_path(str(HERE.parent / "linear-pattern/encode-pattern-prefix.py"))["feature_history"]


def write(output, schema, outer_radius, depth, hole_x, hole_y, hole_radius, pitch, *, mirror=False):
    cut = ARCHIVE["BASE"]["Cut"](outer_radius, depth, hole_x, hole_y, hole_radius)
    series = ARCHIVE["Series"](mirror, pitch)
    measurements = (outer_radius, depth, hole_x, hole_y, hole_radius, pitch)
    writer = PATTERN
    if mirror:
        writer = run_path(str(HERE.parent / "mirror/encode-mirror-prefix.py"))["feature_history"]
    history = writer(output.name, output.stem, *(value / 1000 for value in measurements))
    entries = ARCHIVE["generate_streams"](series, cut, output.stem, schema, history)
    ARCHIVE["CORE"]["write_part"](output, outer_radius, depth, entries)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("output", "schema"):
        parser.add_argument(name, type=Path)
    for name in ("outer_radius", "depth", "hole_x", "hole_y", "hole_radius", "pitch"):
        parser.add_argument(name, type=float)
    parser.add_argument("--mirror", action="store_true")
    args = parser.parse_args()
    sys.addaudithook(ARCHIVE["SOLID"]["CYLINDER"]["block_cad_sources"])
    write(**vars(args))

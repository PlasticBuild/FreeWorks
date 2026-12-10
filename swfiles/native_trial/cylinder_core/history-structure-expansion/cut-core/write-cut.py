"""Write an editable native part with a circular boss and a circular through-all cut."""

from argparse import ArgumentParser
from functools import lru_cache
from math import isfinite
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import unpack_from
import sys
from xml.etree.ElementTree import fromstring


HERE = Path(__file__).resolve().parent
ARCHIVE = run_path(str(HERE / "assemble-cut.py"))
HISTORY = run_path(str(HERE.parent / "through-cut/encode-cut-base.py"))["feature_history"]
RESOLVED = "Contents/Config-0-ResolvedFeatures"
PARTITION = "Contents/Config-0-Partition"


def write(output, outer_radius, depth, hole_x, hole_y, hole_radius, schema):
    cut = ARCHIVE["Cut"](outer_radius, depth, hole_x, hole_y, hole_radius)
    measurements = (outer_radius, depth, hole_x, hole_y, hole_radius)
    history = HISTORY(output.name, output.stem, *(value / 1000 for value in measurements))
    ARCHIVE["write"](output, cut, schema, history)


@lru_cache(maxsize=1)
def _earlier_codecs():
    trial = HERE.parents[1]
    container = run_path(str(trial / "source-less-native-structure/native-container.py"))
    reader = run_path(str(trial / "standalone-feature-writer.py"))
    metadata = run_path(str(HERE / "older-metadata.py"))
    resolved = run_path(str(HERE / "older-resolved.py"))
    return container["build"], reader["parse_archive"], metadata["retarget"], resolved["retarget"]


def build_earlier_part(leaf, outer, depth, hole_x, hole_y, hole_radius, *, release):
    """Generate the earlier-format archive from the measured cut family and live dimensions."""
    name = PureWindowsPath(leaf)
    params = (outer, depth, hole_x, hole_y, hole_radius)
    if (release not in (15000, 16000) or name.name != leaf or name.suffix != ".SLDPRT"
            or not name.stem or not all(isfinite(value) for value in params)):
        raise ValueError("Expected a relative native part name, an earlier-format target and finite dimensions")
    build = HERE.parents[4]
    make_archive, parse_archive, retarget_metadata, retarget_resolved = _earlier_codecs()
    resolved = HISTORY(leaf, name.stem, *(value / 1000 for value in params))
    source = ARCHIVE["generate_metadata"](name.stem, ARCHIVE["Cut"](*params), build / "swfiles/sw2fc/xt.py", resolved)
    earlier = retarget_metadata(source, build, leaf, params, release=release)
    earlier[RESOLVED] = retarget_resolved(resolved, leaf, release=release)

    version = f"_MO_VERSION_{release}"
    history = earlier[f"{version}/History"]
    if (len(earlier) != 13 or fromstring(earlier["swXmlContents/Features"]).get("swVersion") != str(release)
            or {key for key in earlier if key.startswith("_MO_VERSION_")} != {f"{version}/History", f"{version}/Biography"}
            or len(history) != 129 or unpack_from("<I", history, 24)[0] != 2
            or (unpack_from("<I", history, 42)[0], unpack_from("<I", history, 93)[0]) != (17000, release)
            or earlier["Header2"] != earlier["Contents/Config-0-ModelHeader"] or earlier[PARTITION] != source[PARTITION]):
        raise ValueError("The earlier-format through-cut streams disagree about their release or model")
    data = make_archive(earlier)
    parsed = parse_archive(data)
    if {key: entry.expanded for key, entry in parsed.streams.items()} != earlier:
        raise ValueError("The earlier-format through cut failed native container readback")
    return data


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("schema", type=Path)
    for name in ("outer_radius", "depth", "hole_x", "hole_y", "hole_radius"):
        parser.add_argument(name, type=float)
    args = parser.parse_args()
    sys.addaudithook(ARCHIVE["SOLID"]["CYLINDER"]["block_cad_sources"])
    write(args.output, args.outer_radius, args.depth, args.hole_x, args.hole_y, args.hole_radius, args.schema)


if __name__ == "__main__":
    main()

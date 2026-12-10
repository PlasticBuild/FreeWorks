"""Write a native linked two-cylinder SOLIDWORKS assembly from generated records."""

from argparse import ArgumentParser
from dataclasses import replace
from math import isfinite, radians
from os import replace as publish
from pathlib import Path, PureWindowsPath
from runpy import run_path
from tempfile import NamedTemporaryFile


HERE = Path(__file__).resolve().parent
CORE = HERE.parent
WORK = CORE.parent
CONFIG = run_path(str(CORE / "linked-config/encode-linked-config.py"))
MATES = run_path(str(CORE / "linked-mates/encode-linked-mates.py"))
FEATURES = run_path(str(CORE / "linked-history/encode-linked-history.py"))
HEADER = run_path(str(CORE / "linked-header/encode-linked-header.py"))
MANAGER = run_path(str(CORE / "linked-config-manager/encode-linked-config-manager.py"))
INDEX = run_path(str(CORE / "linked-xml/encode-linked-xml.py"))
DOCUMENT = run_path(str(CORE / "construction/assembly-records.py"))
CONTAINER = run_path(str(WORK / "source-less-native-structure/native-container.py"))["build"]
PARSE = run_path(str(WORK / "standalone-feature-writer.py"))["parse_archive"]


def saved_metadata(angle, moving_depth=.015):
    if angle == 30 and moving_depth == .015:
        return (CONFIG["RESAVE_30"], CONFIG["CAMERA_30"], HEADER["RESAVE_30"],
                INDEX["RESAVE_30"], 107)
    if angle == 45 and moving_depth == .015:
        return (CONFIG["RESAVE_45"], CONFIG["CAMERA_45"], HEADER["RESAVE_45"],
                INDEX["RESAVE_45"], 109)
    display = CONFIG["displayed_bounds"](radians(angle), diameter_moving=.024000000000000004,
                                         moving_depth=moving_depth)
    camera = (display[0], display[1], display[-1])
    header = replace(HEADER["RESAVE_30"], fit=HEADER["ViewFit"](*camera))
    return CONFIG["RESAVE_30"], camera, header, INDEX["RESAVE_30"], 107


def make_streams(assembly_path, fixed_path, moving_path, angle_degrees, *, author="FWAuth", mate_labels=None,
                 moving_depth_mm=15):
    """Compose the nine linked streams. Path arguments are native identity strings."""
    assembly, fixed, moving = map(PureWindowsPath, (assembly_path, fixed_path, moving_path))
    if assembly.suffix.casefold() != ".sldasm" or any(
            item.suffix.casefold() != ".sldprt" for item in (fixed, moving)):
        raise ValueError("Expected one .SLDASM and two .SLDPRT identities")
    if fixed.stem.casefold() == moving.stem.casefold():
        raise ValueError("The two component aliases must be distinct")
    if not isfinite(angle_degrees) or not 30 <= angle_degrees <= 45:
        raise ValueError("The measured linked angle is between 30 and 45 degrees")
    if not 15 <= moving_depth_mm <= 20:
        raise ValueError("The linked moving Pad depth must be between 15 and 20 mm")
    moving_depth = moving_depth_mm / 1000
    config_revision, camera, header_revision, index_stamps, manager_revision = saved_metadata(angle_degrees, moving_depth)
    if mate_labels is None:
        mate_labels = MATES["DEFAULT_MATE_LABELS"]
    return {
        "Contents/CMgr": MANAGER["encode_config_manager"](
            assembly, fixed, moving, angle_degrees, revision=manager_revision),
        "Contents/Config-0": CONFIG["make"](
            assembly.stem, str(assembly), fixed.stem, moving.stem, angle_degrees,
            revision=config_revision, exact_camera=camera, moving_depth=moving_depth),
        "Contents/Config-0-MatesList": MATES["encode_mates"](
            assembly.stem, fixed.stem, moving.stem, angle_degrees, mate_labels=mate_labels),
        "Contents/Config-0-ModelHeader": HEADER["encode_model_header"](
            assembly, fixed, moving, angle_degrees, author=author, revision=header_revision, mover_depth=moving_depth),
        "Contents/Config-0-ResolvedFeatures": FEATURES["encode_linked"](angle_degrees),
        "Contents/Definition": DOCUMENT["complete_definition"](minimal_styles=True),
        "_MO_VERSION_17000/History": DOCUMENT["history"](),
        "_MO_VERSION_17000/Biography": DOCUMENT["empty_biography"](),
        "swXmlContents/COMPINSTANCETREE": INDEX["encode_component_tree"](
            assembly, fixed, moving, angle_degrees, stamps=index_stamps, moving_depth=moving_depth),
    }


def build(assembly_path, fixed_path, moving_path, angle_degrees, *, author="FWAuth", mate_labels=None,
          moving_depth_mm=15):
    streams = make_streams(assembly_path, fixed_path, moving_path, angle_degrees,
                           author=author, mate_labels=mate_labels, moving_depth_mm=moving_depth_mm)
    result = CONTAINER(streams)
    read_back = {name: entry.expanded for name, entry in PARSE(result).streams.items()}
    if read_back != streams:
        raise ValueError("The native assembly archive failed stream verification")
    return result


def write_linked_assembly(output, fixed_path, moving_path, angle_degrees, *,
                          assembly_path=None, author="FWAuth", mate_labels=None, moving_depth_mm=15):
    target = Path(output)
    if target.suffix.casefold() != ".sldasm":
        raise ValueError("Expected an .SLDASM destination")
    payload = build(assembly_path or target.name, fixed_path, moving_path, angle_degrees,
                    author=author, mate_labels=mate_labels, moving_depth_mm=moving_depth_mm)
    with NamedTemporaryFile(dir=target.parent, prefix=".freeworks-", suffix=".tmp", delete=False) as pending:
        draft = Path(pending.name)
        try:
            pending.write(payload)
            pending.close()
            publish(draft, target)
        finally:
            draft.unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("fixed_path")
    parser.add_argument("moving_path")
    parser.add_argument("--angle", dest="angle_degrees", type=float, default=30)
    parser.add_argument("--assembly-path")
    parser.add_argument("--author", default="FWAuth")
    path = write_linked_assembly(**vars(parser.parse_args()))
    print(f"{path.name}: {path.stat().st_size} generated bytes")

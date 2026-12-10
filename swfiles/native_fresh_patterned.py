# SPDX-License-Identifier: LGPL-2.1-or-later
"""Compose an earlier-format patterned part using only typed generators and live dimensions."""

from functools import lru_cache
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import error as StructError
from struct import unpack_from
from xml.etree.ElementTree import ParseError
from xml.etree.ElementTree import fromstring
from zlib import error as ZlibError

from . import native_patterned_cut_radius_author as author
from .native_fresh_patterned_metadata import retarget as retarget_metadata
from .native_fresh_patterned_resolved import retarget as retarget_history
from .native_patterned_cut_layout import Layout
from .sldtree.archive import read_names, read_scalars


BUILD = Path(__file__).resolve().parents[1]
MARKER = "FreeWorksNativeCompactPatternedPart"
RELEASES = (15000, 16000)
COUNTS = (2, 3, 4)
UNSUPPORTED = "Expected an editable circular cut, linear pattern, mirror and top outer fillet at the origin."
TIMELINE = {"Sketch1": 26, "Boss-Extrude1": 32, "Sketch2": 33, "Cut-Extrude1": 40,
            "LPattern1": 47, "Mirror1": 48, "Fillet1": 50}


def _model(doc):
    from .native_export import _combined_fillet_dimensions, _model_operations, _one_body, _require
    from .native_fresh_cut import validate_profile_chain

    body = _one_body(doc)
    features = _model_operations(body)
    _require(len(features) == 7 and features[-1].TypeId == "PartDesign::Fillet", UNSUPPORTED)
    count = int(features[4].Occurrences)
    _require(count in COUNTS, "Earlier-format authoring supports two, three or four linear pattern instances.")
    measurements = _combined_fillet_dimensions(body, driving_cut=True, instances=count)
    validate_profile_chain(doc, body, features, UNSUPPORTED)
    outer, depth, x, y, radius, pitch, fillet = (value / 1000 for value in measurements)
    Layout(outer, depth, x, y, pitch, fillet).check_radius(radius, instances=count)
    return body, measurements, count


def can_author(doc, release):
    from .native_export import COMBINED_FILLET_WRITER, PROTOTYPE
    from .native_fresh_cylinder import available

    if (doc.Meta.get("FreeWorksSourceKind") or not available(release)
            or not (PROTOTYPE / COMBINED_FILLET_WRITER).is_file()):
        return False
    try:
        _model(doc)
    except (AttributeError, TypeError, ValueError):
        return False
    return True


def qualifies(doc, release):
    return release in RELEASES and (bool(doc.Meta.get(MARKER)) or can_author(doc, release))


@lru_cache(maxsize=1)
def _codecs():
    from .native_export import COMBINED_FILLET_WRITER, PROTOTYPE

    writer = run_path(str(PROTOTYPE / COMBINED_FILLET_WRITER))
    archive = run_path(str(PROTOTYPE / "cylinder_core/source-less-native-structure/native-container.py"))
    return writer, archive["build"]


def build_part(leaf, measurements, *, release, count):
    name = PureWindowsPath(leaf)
    author.require(leaf == name.name and name.stem and name.suffix == ".SLDPRT" and release in RELEASES
                   and count in COUNTS, "Expected an earlier release, qualified count, and relative native leaf")
    writer, build_archive = _codecs()
    source = author.build_streams(writer, Path(leaf), BUILD / "swfiles/sw2fc/xt.py", measurements,
                                  instances=count, reference_ready=True)
    target = retarget_metadata(source, BUILD, leaf, measurements, writer, release=release)
    target[author.RF] = retarget_history(source[author.RF], leaf, release=release)

    ledger = target[f"_MO_VERSION_{release}/History"]
    manifest = fromstring(target["swXmlContents/Features"])
    rows = read_names(target[author.RF])
    features = {row.value: row.object_id for row in rows if row.value in TIMELINE}
    driver, = [row for row in read_scalars(target[author.RF], rows, sw_version=release) if row.object_id == 51]
    author.require(features == TIMELINE and driver.radial_driving is True
                   and author.near(driver.value, measurements[4]/1000)
                   and target[author.PARTITION] == source[author.PARTITION]
                   and target[author.HEADER] == target["Header2"]
                   and manifest.get("swVersion") == str(release) and len(ledger) == 129
                   and tuple(unpack_from("<I", ledger, at)[0] for at in (42, 93)) == (17000, release),
                   "The earlier-format patterned archive did not retain its model and driving radius")
    raw = build_archive(target)
    archive = author.archive_codec()["parse_archive"](raw)
    author.require({key: row.expanded for key, row in archive.streams.items()} == target,
                   "The earlier-format generated archive failed exact member readback")
    return raw


def remember(doc, path):
    """Bind a reopened compact part only when the live model reproduces its archive."""
    from .native_fresh_cylinder import _read
    from .sldtree.container import read_streams

    try:
        raw = _read(path)
        _, streams = read_streams(raw)
        if len(streams) != len(author.COMPACT_MEMBERS) + 2 or streams.get("Header2") != streams.get(author.HEADER):
            return
        features = streams["swXmlContents/Features"]
        if b"<!" in features:
            return
        manifest = fromstring(features)
        version = manifest.get("swVersion")
        if version not in ("15000", "16000"):
            return
        file, = manifest.findall("{*}swHeader/{*}swFile")
        leaf = file.attrib["swPath"]
        _, dimensions, count = _model(doc)
        rounded = tuple(round(value, 12) for value in dimensions)
        if all(build_part(leaf, values, release=int(version), count=count) != raw
               for values in dict.fromkeys((rounded, dimensions))):
            return
    except (AttributeError, KeyError, OSError, ParseError, StructError, TypeError, ValueError, ZlibError):
        return
    doc.Meta = {**doc.Meta, MARKER: sha256(raw).hexdigest()}


def write(doc, staged, target, *, release):
    from .native_export import _require, _same_solid, _source
    from .native_fresh_cylinder import _read

    source = None
    if saved_pin := doc.Meta.get(MARKER):
        source = _source(doc, "sldprt")
        _require(target.resolve() != source.resolve() and (not target.exists() or not target.samefile(source)),
                 "Use a new file for the earlier-format patterned edit to preserve the original source.")
        _require(sha256(_read(source)).hexdigest() == saved_pin, "The original patterned part changed after Open.")
    body, measurements, count = _model(doc)
    values = tuple(round(value, 12) for value in measurements)
    data = build_part(staged.stem + ".SLDPRT", values, release=release, count=count)
    with staged.open("xb") as output:
        output.write(data)
    _require(_same_solid(body, staged), "The generated earlier-format patterned solid differs from the editable model.")
    if source is not None:
        _require(sha256(_read(source)).hexdigest() == saved_pin, "The original patterned part changed during Save As.")

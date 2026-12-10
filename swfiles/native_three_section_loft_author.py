# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author the verified three-profile Loft from a new FreeCAD document."""

from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from struct import unpack_from
from xml.etree.ElementTree import Element, SubElement, fromstring
from zipfile import ZipFile

from . import native_loft_author as envelope, native_loft_bounds as bounds
from . import native_loft_save as common, native_three_section_loft as loft
from . import native_three_section_loft_records as records
from .native_loft_records import PARTITION, require
from .native_off_axis_loft import _live_profile
from .sldtree import read_tree


ASSET = envelope.TRIAL / "three-section-loft-default-records.zip"
ASSET_HASH = "c68470ec352a53985dd8c23fe8a9c6a2b9b58c7cf41da420d5fd3d1b01f2d729"
EARLIER_ASSET = envelope.TRIAL / "three-section-loft-earlier-records.zip"
EARLIER_HASH = "823d80c19dd46b808a6008fa275d82f3910577865f4aa04abe0dc5553d6d0fc8"
EARLIER_RELEASES = (15000, 16000)
REFERENCE = ((0., 0., 0., .022), (0., 0., .023, .014), (0., 0., .058, .011))
EARLIER_REFERENCE = ((0., 0., 0., .0235), (0., 0., .024, .01525), (0., 0., .0605, .00875))
REVISION = 132
SECTION_STACK = ("Sketcher::SketchObject", "PartDesign::Plane", "Sketcher::SketchObject",
                 "PartDesign::Plane", "Sketcher::SketchObject")
DEFAULT_LABELS = ({"Sketch", "Sketch1"}, {"DatumPlane", "Plane", "Plane1"},
                  {"Sketch001", "Sketch2"}, {"DatumPlane001", "Plane001", "Plane2"}, {"Sketch002", "Sketch3"})
SETUP = ("Use a new Body with three centered circles in order and two XY offset datums. "
         "Keep the default sketch and datum names and leave the radii free.")


@lru_cache(maxsize=1)
def _defaults():
    data = ASSET.read_bytes()
    require(sha256(data).hexdigest() == ASSET_HASH, "The bundled three-profile Loft records changed")
    with ZipFile(BytesIO(data)) as archive:
        require(set(archive.namelist()) == envelope.RECORD_NAMES
                and len(archive.infolist()) == len(envelope.RECORD_NAMES), "Unexpected bundled three-profile Loft records")
        streams = {name: archive.read(name) for name in sorted(envelope.RECORD_NAMES)}
    streams["Header2"] = streams[bounds.HEADER]
    return streams, loft._recipe(streams[PARTITION], REFERENCE)


@lru_cache(maxsize=2)
def _earlier_defaults(release):
    require(release in EARLIER_RELEASES, "The selected three-profile Loft release is unavailable")
    data = EARLIER_ASSET.read_bytes()
    require(sha256(data).hexdigest() == EARLIER_HASH, "The bundled earlier three-profile Loft records changed")
    with ZipFile(BytesIO(data)) as archive:
        names = {f"{version}/{name}" for version in EARLIER_RELEASES for name in envelope.RECORD_NAMES}
        require(set(archive.namelist()) == names and len(archive.infolist()) == len(names),
                "Unexpected bundled earlier three-profile Loft records")
        streams = {name: archive.read(f"{release}/{name}") for name in sorted(envelope.RECORD_NAMES)}
    header = streams["Header2"] = streams[bounds.HEADER]
    revision = unpack_from("<I", header, header.index(b"moExtObject_c") - 10)[0]
    return streams, revision


def _model(doc, body, members):
    require(not doc.Meta.get("FreeWorksSourceKind") and body.Placement.isIdentity() and not body.BaseFeature, SETUP)
    common.check_document(doc, body)
    require(tuple(obj.TypeId for obj in members) == SECTION_STACK and all(
        obj.Label in labels for obj, labels in zip(members, DEFAULT_LABELS, strict=True)), SETUP)
    lower, datum, middle, upper_datum, upper = members
    sketches = (lower, middle, upper)
    xy, = (obj for obj in body.Origin.OriginFeatures if obj.Role == "XY_Plane")
    for feature, parent in ((lower, xy), (datum, xy), (middle, datum), (upper_datum, xy), (upper, upper_datum)):
        support = feature.AttachmentSupport
        if feature != lower or support or feature.MapMode != "Deactivated":
            require(feature.MapMode in ("ObjectXY", "FlatFace") and len(support) == 1
                    and support[0][0] == parent and not any(support[0][1])
                    and not feature.MapReversed and feature.MapPathParameter == 0, SETUP)
        require(not feature.ExpressionEngine, "Use direct sketch values and datum offsets for this native Loft")
    for sketch in sketches:
        require(not sketch.ExternalGeometry and sketch.AttachmentOffset.isIdentity()
                and common.profile_constraints(sketch) == (True, False),
                "Constrain each circle center to its sketch origin and leave the radius free")
    profiles = tuple(tuple(v/1000. for v in _live_profile(sketch)) for sketch in sketches)
    require(all(loft._close(a, 0.) for profile in profiles for a in profile[:2])
            and loft._close(profiles[0][2], 0.), SETUP)
    clean = ((0., 0., 0., profiles[0][3]), *((0., 0., p[2], p[3]) for p in profiles[1:]))
    require(min(loft._radial_poles(clean)) > 0., "The Loft radial interpolation must stay clear of the axis")
    return sketches, clean


def create(doc, body, selected):
    """Make a parametric Loft using the selected, ordered sketch circles."""
    sketches, profiles = _model(doc, body, tuple(body.Group))
    require(len(selected) == 3 and set(selected) == set(sketches), "Select the three circle sketches in the same Body")
    _, recipe = _defaults()
    # Qualify the new solid before changing the document.
    loft._solid([tuple(value*1000 for value in p) for p in profiles], *recipe)
    doc.openTransaction("Compatible Loft")
    try:
        feature = body.newObject("PartDesign::FeaturePython", "Loft")
        loft.ThreeSectionLoft(feature, sketches, recipe)
        feature.Label = "Loft1"
        body.Tip = feature
        doc.recompute()
        require(not feature.Shape.isNull() and feature.Shape.isValid(), "The three-profile Loft failed to recompute")
        for sketch in sketches:
            sketch.Visibility = False
        doc.commitTransaction()
    except Exception:
        doc.abortTransaction()
        raise
    return feature


def candidate(doc, body):
    if doc.Meta.get("FreeWorksSourceKind") or not body.Tip:
        return False
    if isinstance(getattr(body.Tip, "Proxy", None), loft.ThreeSectionLoft):
        return True
    return body.Tip.TypeId == "PartDesign::AdditiveLoft" and len(body.Tip.Sections) == 2


def can_author(doc, release):
    """Offer earlier formats only for the measured new three-profile feature."""
    if release not in EARLIER_RELEASES or not EARLIER_ASSET.is_file() or doc.Meta.get("FreeWorksSourceKind"):
        return False
    import Part

    try:
        body, = [obj for obj in doc.RootObjects if obj.TypeId == "PartDesign::Body"]
        feature = body.Tip
        if not isinstance(getattr(feature, "Proxy", None), loft.ThreeSectionLoft):
            return False
        return loft._largest_at_base(_measure(doc, body, feature))
    except (ValueError, OSError, AttributeError, TypeError, Part.OCCError):
        return False


def _keywords(codec, old, revision):
    size = envelope.records.LoftSize(old[0][3], old[1][3], old[1][2])
    base = envelope._index_streams("Part1.SLDPRT", size, codec, (False, False), revision)
    keywords = fromstring(base[bounds.KEYWORDS][1:])
    first = keywords.find("Feature[@Name='Loft1']")
    first.set("id", "33")
    plane = Element("Feature", id="31", Name="Plane2", Type="Plane")
    SubElement(plane, "Dimension", Name="D1").text = f"{old[2][2]/.0254:.4f}"
    keywords.insert(list(keywords).index(first), plane)
    sketch = Element("Sketch", id="32", Name="Sketch3", Dissectable="true")
    keywords.insert(list(keywords).index(keywords.find("Sketch[@Name='Sketch2']"))+1, sketch)
    return codec["index"]["xml_stream"](keywords, b"\x86")


def members(leaf, profiles, *, release=17000):
    envelope._check_leaf(leaf)
    wall_bounds = not loft._largest_at_base(profiles)
    require(release == 17000 or not wall_bounds,
            "Lofts that need wall-based bounds currently require the 2024 file format")
    codec = envelope._encoders()
    defaults, recipe = _defaults()
    if release == 17000:
        old, revision = REFERENCE, REVISION
        header = envelope._envelope(codec)
    else:
        from .native_loft_year_author import _envelope

        defaults, revision = _earlier_defaults(release)
        old = EARLIER_REFERENCE
        header = _envelope(release)
    streams = {**defaults, bounds.KEYWORDS: _keywords(codec, old, revision)}
    streams.update(records.replacements(streams, old, profiles, loft._surface_poles(profiles, recipe[0]),
                                        release=release, wall_bounds=wall_bounds))
    streams.update(header)
    index = codec["index"]["generate_index"](leaf, revision=revision, configuration_reference="Part1")
    declaration = b'swVersion="17000"'
    require(index.count(declaration) == 1, "Missing generated three-profile Loft release declaration")
    streams["swXmlContents/Features"] = index.replace(declaration, f'swVersion="{release}"'.encode("ascii"), 1)
    return streams


def build(leaf, profiles, *, release=17000):
    streams = members(leaf, profiles, release=release)
    return envelope._encoders()["build"](dict(sorted(streams.items())))


def _measure(doc, body, feature):
    require(isinstance(getattr(feature, "Proxy", None), loft.ThreeSectionLoft),
            "FreeCAD’s standard Loft uses different interpolation. Build this feature with Compatible Loft.")
    members = tuple(body.Group)
    require(members and members[-1] == feature and feature.Label == "Loft1"
            and feature.Placement.isIdentity(), SETUP)
    sketches, profiles = _model(doc, body, members[:-1])
    require(feature.Profile == sketches[0] and list(feature.Sections) == list(sketches[1:]), SETUP)
    loft._check_recipe(feature, _defaults()[1])
    return profiles


def write(doc, body, staged, *, release=17000):
    profiles = _measure(doc, body, body.Tip)
    with staged.open("xb") as output:
        output.write(build(staged.name, profiles, release=release))
    verified = read_tree(str(staged))
    shape = verified and loft.reference(staged, verified)
    require(shape is not None and common._match(body.Shape, shape),
            "The authored SOLIDWORKS Loft differs from the live solid")
    features = verified["features"][-6:]
    sketch_names = ("Sketch1", "Sketch2", "Sketch3")
    require(tuple(f["name"] for f in features) == loft.NAME_ORDER and
            all(loft._close(a, b) for actual, planned in zip(loft._profiles(features), profiles, strict=True)
                for a, b in zip(actual, planned, strict=True))
            and common._tree_constraints(verified, names=sketch_names) == dict.fromkeys(sketch_names, (True, False)),
            "The authored three-profile Loft did not preserve its editable feature tree")

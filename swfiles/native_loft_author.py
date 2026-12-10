# SPDX-License-Identifier: LGPL-2.1-or-later
"""Create a SOLIDWORKS 2024 two-circle Loft from a native FreeCAD model."""

from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from math import isfinite
from pathlib import Path, PureWindowsPath
from runpy import run_path
from xml.etree.ElementTree import Element, SubElement, fromstring
from zipfile import ZipFile

from . import native_loft_bounds as bounds, native_loft_records as records


TRIAL = Path(__file__).with_name("native_trial")
CORE = TRIAL / "cylinder_core/source-less-native-structure"
DEFAULTS = {
    # Lower and upper bits of the center-origin mask, then the driving-radius mask.
    (3, 0): ("loft-default-records.zip", "246c16e0947bafcc9852567478f6fc4f7ce7a1afadfafe2cce3d47bfed3ed69c", 126),
    (3, 1): ("loft-lower-radius-default-records.zip", "83f3c3413136177d1aaf061afa05c133ac629a41cdee36657f21a5f5d1fc08a0", 126),
    (3, 2): ("loft-upper-radius-default-records.zip", "84ed286cf069bcc011cd38b2c8d550c9e3120b83af4dd5ea2d17c34cb1da378f", 126),
    (3, 3): ("loft-radial-default-records.zip", "d455ff83bf786265f9c19358bf85414b3bd7eb878a695a38a8b3a0121e3a27c7", 130),
    (0, 0): ("loft-free-centers-default-records.zip", "2500bf2d8c97e79d3cbab1c98b1ef84899272e369d198d7cb08f9efe466adea9", 122),
    (0, 1): ("loft-free-centers-lower-radius-default-records.zip", "539d8d5af47a947e839e7ba59ef04cf2c912a36fa18e6afbbd7573ac85803b61", 122),
    (0, 2): ("loft-free-centers-upper-radius-default-records.zip", "642b0bd1d27b8c508696bed68ca2939dd98ea6aeaad3c222b1443bfa08606739", 122),
    (0, 3): ("loft-free-centers-radial-default-records.zip", "0cd68d4690bf9e3dd3641ef32a5dddaf31afb81bdba3032cbbab7b0c86a789be", 122),
    (1, 0): ("loft-lower-center-r0-default-records.zip", "81da4ceaa277e706996daece2418a60b2ad650e25749bcdeb97f5bebbcbe40a7", 124),
    (1, 1): ("loft-lower-center-r1-default-records.zip", "58da8bc936a1c24c65da6d4b502410fb5353f7dc588cfc657669d802f992e9a2", 124),
    (1, 2): ("loft-lower-center-r2-default-records.zip", "2fd7fd0b79430e9923815c039dd70c79e2035fe014cdea51f5efab36b4c09a2f", 124),
    (1, 3): ("loft-lower-center-r3-default-records.zip", "2ad55ee83b1e4992b7f5a7bcb22bf0e1d3bdd28f13c618ea430d48a87c8d7e41", 124),
    (2, 0): ("loft-upper-center-r0-default-records.zip", "7ce93ab1772c4087cddcdd0b2c6f456cb2f21bf95225780da78556d4d857b9fd", 124),
    (2, 1): ("loft-upper-center-r1-default-records.zip", "d7a90ac1721030f76b9406e87ab7e5b1b3e840df59014f03ce1b1896348657e7", 124),
    (2, 2): ("loft-upper-center-r2-default-records.zip", "5d7cbb43599e25af0cac1b48086397ca3840a7a8bd22453a67c82572e061dbf0", 124),
    (2, 3): ("loft-upper-center-r3-default-records.zip", "15ea4cdf4c659b2cc3f03365ed763e98bfd411237a1bc19b97cd74ae6775b01f", 124),
}
REFERENCE_SIZE = records.LoftSize(.022, .011, .045)
OFF_AXIS_RECORD_HASH = "1f49db6bb6e82fb18675a1da15d0519c266249239d006307b99e5eaffa506bc3"
RECORD_NAMES = {bounds.CONFIG, bounds.HEADER, bounds.LIGHT, records.HISTORY, records.PARTITION, records.GHOST}
TYPES = ("Sketcher::SketchObject", "PartDesign::Plane", "Sketcher::SketchObject", "PartDesign::AdditiveLoft")
UNSUPPORTED = ("Native Loft Save As requires one Body with two circles, "
               "a parallel XY offset datum and an additive Loft with the default feature names.")


def candidate(doc):
    """Select fresh Loft documents without qualifying them or recomputing them."""
    if doc.Meta.get("FreeWorksSourceKind"):
        return False
    return any(obj.TypeId == "PartDesign::Body" and obj.Tip and obj.Tip.TypeId == TYPES[-1]
               for obj in doc.RootObjects)


def _measure(doc, body):
    from . import native_loft_save

    records.require(not body.BaseFeature, UNSUPPORTED)
    native_loft_save.check_document(doc, body)
    operations = tuple(body.Group)
    records.require(tuple(obj.TypeId for obj in operations) == TYPES, UNSUPPORTED)
    lower, datum, upper, loft = operations
    default_labels = ({"Sketch", "Sketch1"}, {"DatumPlane", "Plane", "Plane1"},
                      {"Sketch001", "Sketch2"}, {"AdditiveLoft", "Loft", "Loft1"})
    records.require(all(obj.Label in allowed for obj, allowed in zip(operations, default_labels, strict=True)),
                    UNSUPPORTED)

    xy, = (obj for obj in body.Origin.OriginFeatures if obj.Role == "XY_Plane")
    for sketch in (lower, upper):
        records.require(not sketch.ExternalGeometry and sketch.AttachmentOffset.isIdentity(), UNSUPPORTED)
    lower_center, lower_radius = native_loft_save.profile_constraints(lower)
    upper_center, upper_radius = native_loft_save.profile_constraints(upper)
    for feature, plane in ((lower, xy), (datum, xy), (upper, datum)):
        support = feature.AttachmentSupport
        if feature == lower and not support and feature.MapMode == "Deactivated":
            continue
        records.require(feature.MapMode in ("ObjectXY", "FlatFace") and len(support) == 1
                        and support[0][0] == plane and not any(support[0][1])
                        and not feature.MapReversed and feature.MapPathParameter == 0, UNSUPPORTED)
    records.require(not datum.ExpressionEngine and not loft.BaseFeature
                    and not (loft.Ruled or loft.Reversed or loft.Midplane
                             or loft.UpToFace or loft.UpToFace2 or loft.UpToShape or loft.UpToShape2), UNSUPPORTED)
    profiles = native_loft_save.measure_profiles(body, lower, datum, upper, loft, datum.AttachmentOffset.Base.z)
    return profiles, (lower_center, upper_center), (lower_radius, upper_radius)


@lru_cache(maxsize=1)
def _encoders():
    return {
        "build": run_path(str(CORE / "native-container.py"))["build"],
        "definition": run_path(str(CORE / "definition.py")),
        "manager": run_path(str(CORE / "config-manager.py")),
        "biography": run_path(str(CORE / "biography.py"))["encode"],
        "version": run_path(str(CORE / "version-history.py"))["encode"],
        "index": run_path(str(CORE / "carrier-branch/carrier-controls.py")),
    }


@lru_cache(maxsize=16)
def _defaults(centers, radii):
    center_mask = int(centers[0]) + 2 * int(centers[1])
    radius_mask = int(radii[0]) + 2 * int(radii[1])
    name, expected_hash, revision = DEFAULTS[center_mask, radius_mask]
    try:
        payload = (TRIAL / name).read_bytes()
    except OSError as exc:
        raise ValueError("The bundled Loft records are unavailable") from exc
    records.require(sha256(payload).hexdigest() == expected_hash, "The bundled Loft records have changed")
    with ZipFile(BytesIO(payload)) as archive:
        records.require(set(archive.namelist()) == RECORD_NAMES and len(archive.infolist()) == len(RECORD_NAMES),
                        "Unexpected bundled Loft records")
        return {name: archive.read(name) for name in sorted(RECORD_NAMES)}, revision


@lru_cache(maxsize=12)
def _off_axis_defaults(centers, radii):
    lower_fixed, upper_fixed = centers
    center_mask = int(lower_fixed) + 2 * int(upper_fixed)
    radius_mask = int(radii[0]) + 2 * int(radii[1])
    records.require(center_mask < 3, "An off-axis Loft cannot have both centers at the origin")
    path = TRIAL / "off-axis-loft-records.zip"
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise ValueError("The bundled off-axis Loft records are unavailable") from exc
    records.require(sha256(payload).hexdigest() == OFF_AXIS_RECORD_HASH, "The bundled off-axis Loft records changed")
    old = ((0. if lower_fixed else -.002, 0. if lower_fixed else .004, 0., .022),
           (0. if upper_fixed else .006, 0. if upper_fixed else -.003, .045, .011))
    with ZipFile(BytesIO(payload)) as archive:
        prefix = f"A{center_mask}R{radius_mask}/"
        defaults = {name: archive.read(prefix + name) for name in RECORD_NAMES}
    return defaults, 122 if center_mask == 0 else 124, old


def _index_streams(leaf, size, codec, radii, revision):
    # Keep the internal configuration's model name in sync with the stored
    # default owners. The manifest points to the new relative document leaf.
    index = codec["index"]
    keywords = fromstring(index["generate_keywords"]("Part1.SLDPRT", 1., 1.)[1:])
    extrusion = keywords.find("Extrusion")
    first = keywords.find("Sketch[@id='26']")
    first.remove(first.find("Dimension"))
    keywords.remove(extrusion)
    plane_id = 28 + int(radii[0])
    loft_id = 30 + sum(radii)
    plane = Element("Feature", id=str(plane_id), Name="Plane1", Type="Plane")
    SubElement(plane, "Dimension", Name="D1").text = f"{size.height / .0254:.4f}"
    keywords.insert(list(keywords).index(keywords.find("Feature[@id='3']")), plane)
    loft = Element("Feature", id=str(loft_id), Name="Loft1", Type="Loft")
    keywords.insert(list(keywords).index(keywords.find("Feature[@id='4']")), loft)
    second = Element("Sketch", id=str(plane_id + 1), Name="Sketch2", Dissectable="true")
    keywords.insert(list(keywords).index(first) + 1, second)
    for sketch, radius, driving in zip((first, second), (size.lower, size.upper), radii, strict=True):
        if driving:
            SubElement(sketch, "Dimension", Name="D1").text = f"R{radius / .0254:.4f}"
    return {
        "swXmlContents/Features": index["generate_index"](leaf, revision=revision,
                                                          configuration_reference="Part1"),
        bounds.KEYWORDS: index["xml_stream"](keywords, b"\x86"),
    }


def _check_leaf(leaf):
    name = PureWindowsPath(leaf)
    records.require(name.name == leaf and name.suffix.casefold() == ".sldprt" and 0 < len(name.stem) <= 90,
                    "Choose a SOLIDWORKS part filename with a stem of at most 90 characters")


def _envelope(codec):
    wide = codec["definition"]["wide"]
    manager = codec["manager"]
    return {
        "Contents/CMgr": manager["encode"](manager["Configuration"]("Part1")),
        "Contents/CnfgObjs": bytes(4) + wide("") * 2,
        "Contents/Definition": codec["definition"]["encode"](minimal_styles=True),
        "Contents/eModelLic": bytes((4, 0, 0, 0)),
        "_MO_VERSION_17000/Biography": codec["biography"](record=False),
        "_MO_VERSION_17000/History": codec["version"](),
    }


def build(leaf, size, *, centers, radii=(False, False), profiles=None):
    _check_leaf(leaf)
    codec = _encoders()
    if profiles is None:
        records.check_size(size)
        defaults, revision = _defaults(centers, radii)
        streams = {**defaults, "Header2": defaults[bounds.HEADER]}
        streams.update(records._replacements(streams, REFERENCE_SIZE, size, update_label=False))
    else:
        from . import native_off_axis_loft_author_records, native_off_axis_loft_height

        defaults, revision, old = _off_axis_defaults(centers, radii)
        streams = {**defaults, "Header2": defaults[bounds.HEADER]}
        streams.update(native_off_axis_loft_height.replacements(streams, old, profiles))
        streams.update(native_off_axis_loft_author_records.aligned_wall(streams, profiles))
    streams.update(_index_streams(leaf, size, codec, radii, revision))
    streams.update(_envelope(codec))
    return codec["build"](dict(sorted(streams.items())))


def write(doc, body, staged):
    from . import native_loft_save, native_off_axis_loft
    from .sldtree import read_tree

    profiles, centers, radii = _measure(doc, body)
    expected = dict(zip(("Sketch1", "Sketch2"), zip(centers, radii, strict=True), strict=True))
    if all(records.near(value, 0.) for profile in profiles for value in profile[:2]):
        size = native_loft_save.measure_centered(body.Shape, profiles)
        data = build(staged.name, size, centers=centers, radii=radii)
        records.qualify(data, size)
        with staged.open("xb") as output:
            output.write(data)
        native_loft_save.verify_staged(body, staged, size, expected)
        return

    lower, upper = profiles
    records.require(all(isfinite(value) for profile in profiles for value in profile)
                    and min(lower[3], upper[3], upper[2]) > 1e-12
                    and not native_off_axis_loft._matches(lower[:2], upper[:2]),
                    "Use positive radii and height with distinct Loft profile centers")
    size = records.LoftSize(lower[3], upper[3], upper[2])
    data = build(staged.name, size, centers=centers, radii=radii, profiles=profiles)
    with staged.open("xb") as output:
        output.write(data)
    tree = read_tree(str(staged))
    solid = tree and native_off_axis_loft.reference(staged, tree)
    records.require(solid is not None and native_loft_save._match(body.Shape, solid),
                    "The staged native Loft differs from the live solid")
    records.require(all(native_off_axis_loft._matches(a, b) for a, b in zip(
                    profiles, native_off_axis_loft._profiles_from_tree(tree), strict=True))
                    and native_loft_save._tree_constraints(tree) == expected,
                    "The staged Loft did not preserve the original sketch values and constraints")


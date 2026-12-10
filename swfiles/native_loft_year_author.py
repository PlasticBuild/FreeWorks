# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author the measured centered Loft families in SOLIDWORKS 2022 and 2023."""

from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from runpy import run_path
from struct import unpack_from
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

from . import native_loft_author as author, native_loft_bounds as bounds, native_loft_records as loft
from .native_named_configuration_records import XML_PART


RELEASES = (15000, 16000)
ASSET = author.TRIAL / "earlier-loft-model-records.zip"
ASSET_HASH = "0449bd57493eea2d920eccb6009002c76e59ccf7d0f2fb674bda945f804a096d"
FREE_BORE = (0., 0., .004)
DRIVEN_LOFT = loft.LoftSize(.024, .012, .0475)
DRIVEN_BORE = (-.002, .0015, .00375)
REFERENCES = {
    "loft-0": (author.REFERENCE_SIZE, (), 0.),
    "loft-3": (author.REFERENCE_SIZE, (), 0.),
    "cut-0": (author.REFERENCE_SIZE, FREE_BORE, 0.),
    "cut-1": (DRIVEN_LOFT, DRIVEN_BORE, 0.),
    "fillet-upper-0": (author.REFERENCE_SIZE, FREE_BORE, .00075),
    "fillet-upper-1": (DRIVEN_LOFT, DRIVEN_BORE, .000875),
    "fillet-lower-0": (loft.LoftSize(.0235, .014, .05), (.002, -.001, .0045), .001125),
    "fillet-lower-1": (DRIVEN_LOFT, DRIVEN_BORE, .000875),
}


def _measure(doc, body):
    from . import native_bore_fillet as fillet, native_bored_loft as bored
    from . import native_bored_loft_author as bore_author, native_loft_save as common

    features = bored.operations(body)
    types = tuple(obj.TypeId for obj in features)
    if types == author.TYPES:
        profiles, centers, radii = author._measure(doc, body)
        loft.require(centers[0] == centers[1] and not any(radii),
                     "Earlier Loft files require matching profile center constraints and freely sized circles")
        size = common.measure_centered(body.Shape, profiles)
        expected = {label: (fixed, False) for label, fixed in zip(("Sketch1", "Sketch2"), centers, strict=True)}
        return f"loft-{3 if centers[0] else 0}", size, (), 0., expected
    loft.require(types in (bored.TYPES, fillet.TYPES),
                 "Expected a centered Loft with an optional circular Pocket and rim Fillet")
    end = features[-1] if types == fillet.TYPES else None
    size, opening, driven = bore_author._measure(doc, body, tip=end)
    expected = {**bore_author.UPSTREAM_CONSTRAINTS, "Sketch3": (False, driven)}
    if end is None:
        return f"cut-{int(driven)}", size, opening, 0., expected
    loft.require(end.Label in fillet.FILLET_LABELS, "Use the default Fillet label")
    radius, upper = fillet.measure_radius(body, features[-3], features[-2], end, size, opening)
    side = "upper" if upper else "lower"
    return f"fillet-{side}-{int(driven)}", size, opening, radius, expected


def candidate(doc, release):
    if release not in RELEASES or doc.Meta.get("FreeWorksSourceKind") or not ASSET.is_file():
        return False
    from . import native_bore_fillet_author, native_bored_loft_author

    return any(check(doc) for check in (author.candidate, native_bored_loft_author.candidate,
                                        native_bore_fillet_author.fresh_candidate))


def can_author(doc, release):
    if not candidate(doc, release):
        return False
    import Part
    from .native_export import _one_body

    try:
        return _measure(doc, _one_body(doc))[0] in REFERENCES
    except (ValueError, AttributeError, TypeError, Part.OCCError):
        return False


@lru_cache(maxsize=16)
def _records(release, recipe):
    payload = ASSET.read_bytes()
    loft.require(sha256(payload).hexdigest() == ASSET_HASH, "The bundled earlier Loft records changed")
    with ZipFile(BytesIO(payload)) as archive:
        return {name: archive.read(f"{release}/{recipe}/{name}") for name in author.RECORD_NAMES}


@lru_cache(maxsize=2)
def _envelope(release):
    codec = author._encoders()
    root = author.CORE.parent / "history-structure-expansion"
    backsave = run_path(str(root / "version-16000/write-cylinder.py"))
    convert_manager = run_path(str(root / "version-16000/manager.py"))["manager"]
    serial = codec["definition"]
    snapshot = run_path(str(author.CORE / "model-header-branch/model-header.py"))["SNAPSHOT_TIME"]
    envelope = author._envelope(codec)
    manager = convert_manager(envelope["Contents/CMgr"], core=author.CORE)
    history = backsave["version_history"](serial, {"encode": codec["version"]}, snapshot)
    envelope.pop("_MO_VERSION_17000/History")
    if release == 15000:
        earlier = run_path(str(root / "version-15000/write-cylinder.py"))
        definition = run_path(str(root / "version-15000/model-metadata.py"))["definition"]
        manager = earlier["_manager"](manager, serial)
        history = earlier["_version_history"](history, serial)
        envelope["Contents/Definition"] = definition(envelope["Contents/Definition"], core=author.CORE)
    envelope["Contents/CMgr"] = manager
    envelope[f"_MO_VERSION_{release}/History"] = history
    envelope[f"_MO_VERSION_{release}/Biography"] = envelope.pop("_MO_VERSION_17000/Biography")
    return envelope


def members(leaf, release, recipe, size, opening, radius):
    from . import native_bore_fillet_author as fillet_author, native_bore_fillet_records as fillet_records
    from . import native_bored_loft_author as bore_author, native_bored_loft_records as bore_records

    author._check_leaf(leaf)
    codec = author._encoders()
    old, old_bore, old_radius = REFERENCES[recipe]
    streams = dict(_records(release, recipe))
    header = streams[bounds.HEADER]
    streams["Header2"] = header
    revision = unpack_from("<I", header, header.index(b"moExtObject_c") - 10)[0]
    if not opening:
        streams.update(loft._replacements(streams, old, size, update_label=False, release=release))
        index = author._index_streams(leaf, size, codec, (False, False), revision)
    else:
        driven = recipe.endswith("-1")
        cut_id = bore_author.DEFAULTS[driven][2]
        index = bore_author._indices(leaf, size, opening, driven, cut_id, codec, revision=revision)
        if radius:
            streams.update(fillet_records.replacements(streams, old, size, old_bore, opening, old_radius, radius,
                           upper="-upper-" in recipe, update_labels=False, release=release))
            keywords = fromstring(index[bounds.KEYWORDS][1:])
            fillet_author._entry(keywords, driven, radius)
            index[bounds.KEYWORDS] = codec["index"]["xml_stream"](keywords, b"\x86")
        else:
            streams.update(bore_records.replacements(streams, old, size, old_bore, opening,
                                                     update_labels=False, release=release))
    # Only the current release declaration changes. The version history retains the origin.
    manifest = index[XML_PART]
    current = b'swVersion="17000"'
    loft.require(manifest.count(current) == 1, "Missing generated Loft release declaration")
    index[XML_PART] = manifest.replace(current, f'swVersion="{release}"'.encode("ascii"), 1)
    streams.update(index)
    streams.update(_envelope(release))
    return streams


def _build(leaf, release, recipe, size, opening, radius):
    streams = members(leaf, release, recipe, size, opening, radius)
    return author._encoders()["build"](dict(sorted(streams.items())))


def write(doc, body, staged, release):
    loft.require(release in RELEASES and not doc.Meta.get("FreeWorksSourceKind"),
                 "Use a new document to select an earlier Loft format")
    recipe, size, opening, radius, expected = _measure(doc, body)
    data = _build(staged.name, release, recipe, size, opening, radius)
    with staged.open("xb") as output:
        output.write(data)
    verify(body, staged, (size, opening, radius), expected)


def verify(body, staged, dimensions, expected):
    from . import native_bore_fillet as fillet, native_bored_loft as bored, native_loft_save as plain

    size, opening, radius = dimensions
    if radius:
        fillet.verify_staged(body, staged, (size, opening, radius), expected)
    elif opening:
        bored.verify_staged(body, staged, (size, opening), expected)
    else:
        plain.verify_staged(body, staged, size, expected)

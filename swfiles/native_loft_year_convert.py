# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save a qualified 2024 Loft part in an earlier native file format."""

from hashlib import sha256
from pathlib import Path
from struct import error as StructError, pack, unpack_from
from xml.etree.ElementTree import ParseError, fromstring
from zlib import error as CompressionError

from . import native_bore_fillet as fillet, native_bored_loft as bored, native_loft_save as plain
from . import native_bore_fillet_records as fillet_records
from . import native_loft_author as author, native_loft_records as loft, native_loft_year_author as earlier
from . import native_three_section_loft as three, native_three_section_loft_author as three_author
from . import native_three_section_loft_records as three_records
from .native_named_configuration_records import XML_PART, config_records
from .sldtree import read_tree
from .sldtree.archive import read_names
from .sldtree.container import read_streams


SOURCE_RELEASE = 17000
SOURCE_HISTORY = "_MO_VERSION_17000/History"
PORTABLE_PROPERTIES = ("Contents/CusProps", "docProps/app.xml", "docProps/core.xml",
                       "docProps/custom.xml", "docProps/Config-0-Properties.xml")
FEATURE_IDS = {"Sketch1": 26, "Plane1": 28, "Sketch2": 29, "Loft1": 30}
THREE_FEATURE_IDS = {**FEATURE_IDS, "Plane2": 31, "Sketch3": 32, "Loft1": 33}
FEATURE_NAMES = {*THREE_FEATURE_IDS, "Cut-Extrude1", "Fillet1"}
THREE_SKETCHES = ("Sketch1", "Sketch2", "Sketch3")


def _pinned_writer(doc):
    return next((writer for writer in (plain, bored, fillet, three) if doc.Meta.get(writer.MARKER)), None)


def candidate(doc, release):
    if release not in earlier.RELEASES or doc.Meta.get("FreeWorksSourceKind") != "sldprt":
        return False
    writer = _pinned_writer(doc)
    asset = three_author.EARLIER_ASSET if writer is three else earlier.ASSET
    return writer is not None and asset.is_file()


def _feature_ids(history):
    return {row.value: row.object_id for row in read_names(history)
            if row.value in FEATURE_NAMES and row.object_id is not None}


def _qualified_history(history):
    serial = author._encoders()["definition"]
    tag = serial["class_tag"]("moVersionHistory_c")
    count, = unpack_from("<I", history, len(tag))
    loft.require(history.startswith(tag) and 1 <= count < 32 and len(history) == 101 + 28 * (count - 1),
                 "The Loft source release history has an unsupported layout")
    places = (42, *(93 + 28 * index for index in range(count - 1)))
    loft.require(all(history[at - 4:at] == serial["wide"]("") for at in places)
                 and unpack_from("<I", history, places[-1])[0] == SOURCE_RELEASE
                 and history.endswith(pack("<III10x", 0, 0xffffffff, 20)),
                 "The Loft source release history could not be bound")
    return count


def _append_history(source, target):
    count = _qualified_history(source)
    loft.require(len(target) == 129 and target[89:93] == b"\xff\xfe\xff\x00"
                 and target[-22:] == source[-22:], "The earlier Loft release history could not be bound")
    return source[:24] + pack("<I", count + 1) + source[28:-22] + target[79:-22] + source[-22:]


def _checked_tree(doc, source, payload, writer):
    loft.require(writer is not None and sha256(payload).hexdigest() == doc.Meta.get(writer.MARKER),
                 "The native Loft source changed after Open")
    tree = read_tree(str(source))
    loft.require(tree is not None, "The source Loft history is unavailable")
    return tree


def _check_configuration(streams, feature_ids):
    configs, active, _, files = config_records(streams, XML_PART, "PART", expected_slots=(0,))
    external, = fromstring(streams[XML_PART]).findall(".//{*}swExtFeatureList")
    loft.require(configs[active][0] == "Default" and len(files) == 1
                 and external.get("swObjCount") == "0" and not len(external)
                 and _feature_ids(streams[loft.HISTORY]) == feature_ids,
                 "Earlier Loft conversion requires the measured feature IDs and a single local Default configuration")
    loft.require([name for name in streams if name.startswith("_MO_VERSION_") and name.endswith("/History")]
                 == [SOURCE_HISTORY], "Expected the 2024 Loft release history")
    _qualified_history(streams[SOURCE_HISTORY])


def _qualify_three(doc, body, source, payload):
    tree = _checked_tree(doc, source, payload, three)
    _, streams = read_streams(payload)
    _check_configuration(streams, THREE_FEATURE_IDS)
    expected = plain._tree_constraints(tree, names=THREE_SKETCHES)
    loft.require(expected == dict.fromkeys(THREE_SKETCHES, (True, False)),
                 "Earlier three-profile formats require origin constraints and free circle radii")
    old, new, recipe = three._measure_imported(doc, body, source, tree)
    loft.require(three._largest_at_base(old) and three._largest_at_base(new),
                 "Earlier three-profile conversion requires the largest section at the base")
    return old, new, recipe, expected, streams


def _qualify(doc, body, source, payload):
    writer = _pinned_writer(doc)
    tree = _checked_tree(doc, source, payload, writer)
    if writer is plain:
        plain.check_document(doc, body)
        old, expected = plain._values(tree), plain._tree_constraints(tree)
        live = plain._measure(body)
        plain._check_restored_constraints(body, expected)
        lower, upper = (expected[name] for name in ("Sketch1", "Sketch2"))
        loft.require(lower == upper and not lower[1],
                     "Earlier Loft formats support two free circles or two circles centered by their origins")
        recipe = "loft-3" if lower[0] else "loft-0"
        dimensions, former_radius = (live, (), 0.), 0.
        feature_ids = FEATURE_IDS
    else:
        if writer is bored:
            old, _ = bored._values(tree)
            expected = bored._signatures(tree)
            live, opening = bored._measure(doc, body, expected)
            dimensions, former_radius = (live, opening, 0.), 0.
            recipe = "cut"
        else:
            (old, _, former_radius), expected = fillet._values(tree)
            live, opening, radius, upper = fillet.measure(doc, body, expected)
            dimensions = (live, opening, radius)
            recipe = "fillet-upper" if upper else "fillet-lower"
        loft.require(all(expected[name] == (False, False) for name in ("Sketch1", "Sketch2")),
                     "Earlier Loft, Cut and Fillet layouts use freely sized Loft circles")
        driven = expected["Sketch3"][1]
        recipe = f"{recipe}-{int(driven)}"
        feature_ids = {**FEATURE_IDS, "Sketch3": 31, "Cut-Extrude1": 39 if driven else 37}
        if writer is fillet:
            feature_ids["Fillet1"] = 41 if driven else 40
    _, _, streams = loft._inputs(payload, old, dimensions[0])
    _check_configuration(streams, feature_ids)
    return recipe, dimensions, expected, feature_ids, former_radius, streams


def can_convert(doc, release):
    if not candidate(doc, release):
        return False
    import Part
    from .native_export import _one_body

    try:
        source = Path(doc.Meta["FreeWorksSource"])
        qualify = _qualify_three if _pinned_writer(doc) is three else _qualify
        qualify(doc, _one_body(doc), source, plain._source(source))
        return True
    except (ValueError, OSError, AttributeError, TypeError, KeyError, StructError, CompressionError, ParseError,
            Part.OCCError):
        return False


def _publish(staged, release, streams, original, identities):
    loft.require(_feature_ids(streams[loft.HISTORY]) == identities, "Conversion changed the native Loft feature IDs")
    for name in PORTABLE_PROPERTIES:
        if name in original:
            streams[name] = original[name]
    history = f"_MO_VERSION_{release}/History"
    streams[history] = _append_history(original[SOURCE_HISTORY], streams[history])
    data = author._encoders()["build"](dict(sorted(streams.items())))
    with staged.open("xb") as output:
        output.write(data)


def write(doc, body, source, staged, release):
    payload = plain._source(source)
    if _pinned_writer(doc) is three:
        old, new, recipe, expected, original = _qualify_three(doc, body, source, payload)
        streams = three_author.members(staged.name, new, release=release)
        streams.update(three_records.geometry_replacements(original, old, new, three._surface_poles(new, recipe[0])))
        streams.update(three_records.pmi_replacement(original, old, new))
        _publish(staged, release, streams, original, THREE_FEATURE_IDS)
        result = three.verify_staged(body, staged, new)
        loft.require(plain._tree_constraints(result, names=THREE_SKETCHES) == expected,
                     "Earlier three-profile conversion changed a sketch relation")
    else:
        recipe, dimensions, expected, identities, prior_radius, original = _qualify(doc, body, source, payload)
        size, opening, radius = dimensions
        streams = earlier.members(staged.name, release, recipe, size, opening, radius)
        streams.update(fillet_records.retarget_pmi(original, prior_radius, radius, size.height,
                                                  opening[-1] if opening else 0., expected.get("Sketch3", (False, False))[1]))
        _publish(staged, release, streams, original, identities)
        earlier.verify(body, staged, dimensions, expected)
    loft.require(plain._source(source) == payload, "The native Loft source changed during Save As")

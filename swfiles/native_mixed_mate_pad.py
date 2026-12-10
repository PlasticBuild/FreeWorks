# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the linked cylindrical pad without changing its native mate identity."""

from dataclasses import replace
from math import hypot, isfinite
from pathlib import PureWindowsPath
from struct import pack, unpack_from
from zlib import compress, decompressobj

from . import native_nested_copy_pad as pad
from .native_drawing_sheet_model_edit import _omit_previews
from .native_named_configuration_records import config_records, cylinder_parameters


_CONFIG_PLANE = b"\xff\xff\x01\x00\x15\x00moTransRefPlaneData_c"
_GRAPHICS = frozenset({pad.DISPLAY, "Preview", "PreviewPNG"})
_GHOST = pad.CONFIG + "-GhostPartition"
_STOCK_MEMBERS = frozenset({"Header2", "ModelStamps", pad.PMI, pad.LIGHTWEIGHT, _GHOST})


def _qualify(streams, depth):
    configs, active, models, files = config_records(streams, pad.XML_PART, "PART", expected_slots=(0,))
    pad.require(active == 0 and configs[0][0] == "Default" and len(models) == len(files) == 1,
                "Expected the moving part's single Default configuration")
    file, = files.values()
    model, = models.values()
    path = PureWindowsPath(file.attrib["swPath"])
    pad.require(path.suffix.casefold() == ".sldprt" and model.get("swName") == str(path)
                and pad.KEYWORD_OWNER.findall(streams[pad.KEYWORDS]) == [
                    (file.attrib["swCreationTime"].encode("ascii"), path.stem.encode("utf-8"))],
                "The moving part's document, keyword and creation owners disagree")

    measured = cylinder_parameters(streams[pad.HISTORY])
    radius = measured["radius_mm"] / 1000
    pad.require(pad.near(measured["pad_mm"] / 1000, depth)
                and streams["Contents/CnfgObjs"] == b"\x00\x00\x00\x00\xff\xfe\xff\x00\xff\xfe\xff\x00",
                "Expected an editable centered cylinder and its original driving Pad depth")

    config = streams[pad.CONFIG]
    lw = streams[pad.LIGHTWEIGHT]
    pad.require(config.count(_CONFIG_PLANE) == 1, "Expected one part datum-plane bounds owner")
    config_bounds = config.index(_CONFIG_PLANE) + len(_CONFIG_PLANE) + 25
    bounds = config[config_bounds:config_bounds + 80]
    pad.require(len(config) - config_bounds == 22608 and len(lw) == 1437
                and bounds == streams[pad.HEADER][-160:-80] == lw[4:84]
                and lw[:4] == streams["ModelStamps"][4:8],
                "The source Pad bounds or lightweight revision disagree with its modeled geometry")
    expected = (0., 0., depth / 2, radius, radius, depth, -radius, -radius, 0.,
                hypot(radius, radius, depth / 2))
    pad.require(all(pad.near(actual, wanted) for actual, wanted in zip(unpack_from("<10d", bounds), expected, strict=True)),
                "The native Pad bounds disagree with its editable radius or depth")
    if pad.DISPLAY in streams:
        pad.require(lw[:4] == streams["_DL_VERSION_17000/DLUpdateStamp"][:4],
                    "The source Pad display cache has an unexpected revision")
    return radius, measured["pad_history_offset"], config_bounds


def _check_journal(journal, graph_codec, source_depth):
    length, compressed_length = unpack_from("<II", journal, 20)
    pad.require(journal[4:20] == graph_codec["ZLB_GUID"]
                and length in (776, 784, 808)
                and unpack_from("<I", journal)[0] == len(journal) - 4 == compressed_length + 32
                and journal[28 + compressed_length:] == bytes(8),
                "The original moving Pad journal has an unmeasured frame")
    decoder = decompressobj()
    data = decoder.decompress(journal[28:28 + compressed_length], length + 1)
    variants = (source_depth, source_depth / 2, -.05 * source_depth, .55 * source_depth, 1.05 * source_depth)
    pad.require(decoder.eof and not decoder.unused_data and len(data) == length
                and data.startswith(b"PS\0\0\0\x3c: TRANSMIT FILE (deltas)")
                and all(pack(fmt, value) not in data for fmt in ("<d", ">d", "<f", ">f")
                        for size in variants for value in (size, -size)),
                "The Pad journal is malformed or carries the active depth")


def _geometry(payload, ghost, xt, radius, before, after, graph_codec, frame):
    native, _, journal_size = frame(xt, payload)
    roles = graph_codec["cylinder_roles"](native)
    pad.require(pad.near(roles.radius, radius) and pad.near(roles.depth, before) and journal_size > 0,
                "The source Parasolid does not match the original moving Pad")
    # A 12-node construction partition has no Cylinder/Plane/Circle or face records.
    construction, _, ghost_tail = frame(xt, ghost)
    pad.require(not ghost_tail and sorted(node.kind for node in construction.nodes.values()) == [
                    12, 13, 18, 19, 29, 70, 74, 79, 80, 81, 82, 101],
                "The moving part contains unmeasured construction geometry")
    journal = payload[-journal_size:]
    _check_journal(journal, graph_codec, roles.depth)

    before_geometry = native.encode(xt)
    # Three analytically bound radii can share the same numeric value as the depth.
    shared_radii = 3 if roles.depth == roles.radius else 0
    pad.require(before_geometry.count(pack(">d", roles.depth)) == len(roles.upper_anchors()) + shared_radii,
                "The Parasolid has another active Pad depth carrier")
    for node, field in roles.upper_anchors():
        native.set_value(node, field, [0., 0., after])
    geometry = native.encode(xt)
    packed = compress(geometry, 9)
    updated = (pack("<I", len(packed) + 32) + graph_codec["ZLB_GUID"]
               + pack("<II", len(geometry), len(packed)) + packed + bytes(8) + journal)
    resolved, _, retained_journal = frame(xt, updated)
    edited = graph_codec["cylinder_roles"](resolved)
    independent = xt.parse(geometry, binary=True)
    pad.require(edited.radius == roles.radius and edited.depth == after and retained_journal == journal_size
                and resolved.nodes == native.nodes and all(
                    independent.nodes[node.identity.target].f[field] == [0., 0., after]
                    for node, field in roles.upper_anchors()),
                "The updated Pad lost a Parasolid owner or did not retain its exact depth")
    return updated


def _rewrite_authored(source_bytes, before_mm, next_mm):
    from . import native_mixed_mate_part_authoring as author

    original = author.inspect(source_bytes)
    pad.require(pad.near(original.depth_mm / 1000, before_mm / 1000)
                and author.build(original.leaf, original.radius_mm, original.depth_mm) == source_bytes,
                "Expected the original, unmodified freshly authored linked Pad")
    if before_mm == next_mm:
        return source_bytes
    updated = author.build(original.leaf, original.radius_mm, next_mm)
    revised = author.inspect(updated)
    pad.require(replace(revised, depth_mm=original.depth_mm) == original,
                "The edited fresh Pad changed its producer or persistent face identity")
    return updated


def rewrite(source_bytes, before_mm, next_mm):
    """Return an independently readable .SLDPRT with its original mate owners."""
    from .sw2fc import xt

    pad.require(all(isfinite(value) and 10 <= value <= 35 for value in (before_mm, next_mm)),
                "The linked cylinder's Pad depths must be between 10 and 35 mm")
    before, after = before_mm / 1000, next_mm / 1000
    codec, graph_codec, frame, _ = pad.codecs()
    parse = codec["parse_archive"]
    archive = parse(source_bytes)
    data = pad.expanded(archive)
    if _STOCK_MEMBERS.isdisjoint(data):
        return _rewrite_authored(source_bytes, before_mm, next_mm)
    radius, drive, config_bounds = _qualify(data, before)
    if before == after:
        return source_bytes

    def fit(member, start):
        return pad.edit_words(data[member], (
            ((start + 16,), before / 2, after / 2),
            ((start + 40,), before, after),
            ((start + 72,), hypot(radius, radius, before / 2), hypot(radius, radius, after / 2)),
        ))

    history = tuple(((drive + relative,), before * sign, after * sign) for relative, sign in pad.HISTORY_DEPTH)
    carried_radius = (hypot(1.1 * radius, .55 * before), hypot(1.1 * radius, .55 * after))
    replacements = {
        pad.CONFIG: fit(pad.CONFIG, config_bounds),
        pad.HEADER: fit(pad.HEADER, len(data[pad.HEADER]) - 160),
        "Header2": fit("Header2", len(data["Header2"]) - 160),
        pad.HISTORY: pad.edit_words(data[pad.HISTORY], history + pad.view_words(
            before, after, (4309, 4879), (4068,), (4638,), (4262, 4816), (4270, 4824))),
        pad.LIGHTWEIGHT: pad.edit_words(fit(pad.LIGHTWEIGHT, 4), pad.view_words(
            before, after, (751, 1149), (799, 1197), (775, 1173), (955, 1337), (963, 1345))
            + (((807, 1205), *carried_radius),)),
        pad.PARTITION: _geometry(data[pad.PARTITION], data[_GHOST], xt, radius, before, after, graph_codec, frame),
        pad.PMI: pad.retarget_pmi(data[pad.PMI], before, after),
        pad.KEYWORDS: pad.retarget_keywords(data[pad.KEYWORDS], before, after),
    }
    result = codec["rewrite_archive"](archive, replacements, relocate=True)
    expected = {name: value for name, value in (data | replacements).items() if name not in _GRAPHICS}
    result = _omit_previews(parse(result), parse, names=_GRAPHICS)
    verified = pad.expanded(parse(result))
    pad.require(verified == expected, "Rewriting the moving Pad changed an unqualified native stream")
    _qualify(verified, after)
    return result

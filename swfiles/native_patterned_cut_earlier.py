# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve the source release while editing the qualified patterned through-cut."""

from dataclasses import replace
from pathlib import PureWindowsPath
from struct import pack, unpack_from

from . import native_patterned_cut_earlier_geometry as geometry
from . import native_patterned_cut_earlier_records as records
from .native_archive_cache import DISPLAY, omit_display
from .native_patterned_cut_count_records import replace_count_slots
from .native_patterned_cut_radius_records import (
    CFG, CNFG, HEADER, NS, OVERRIDES_EMPTY, PARTITION, PMI, RF, TIMELINE, archive_codec, near, need,
)
from .sldtree.keywords import _parse_xml, read_history


RELEASES = (15000, 16000)
FEATURES = "swXmlContents/Features"
HISTORY_HEAD = b"\xff\xff\x01\0\x12\0moVersionHistory_c"
HISTORY_TAIL = pack("<3I10x", 0, 0xffffffff, 20)


def inspect_envelope(streams, release):
    """Validate the retained format, configuration and native feature owners."""
    ledger = f"_MO_VERSION_{release}/History"
    need(release in RELEASES and CFG in streams and streams.get(CNFG) == OVERRIDES_EMPTY
         and HEADER in streams and streams[HEADER] == streams.get("Header2")
         and {name for name in streams if name.endswith("-ResolvedFeatures")} == {RF}
         and {name for name in streams if name.startswith("_MO_VERSION_") and name.endswith("/History")} == {ledger},
         "Expected one qualified earlier-format patterned part configuration")
    version_history = streams[ledger]
    need(len(version_history) in (129, 185, 241, 297), "Unmeasured native patterned part history")
    count = 2 + (len(version_history) - 129) // 28
    positions = (42, *range(93, 93 + 28 * (count - 1), 28))
    need(version_history.startswith(HISTORY_HEAD + pack("<I", count)) and version_history.endswith(HISTORY_TAIL)
         and all(version_history[at-4:at+4] == b"\xff\xfe\xff\0" + pack("<I", target)
                 for at, target in zip(positions, (17000, release) * (count // 2), strict=True)),
         "The native version history does not identify the requested earlier-format part")

    manifest = _parse_xml(streams[FEATURES])
    need(manifest.tag == NS + "swSolidWorks" and manifest.get("swVersion") == str(release),
         "The patterned part manifest identifies a different release")
    file, = manifest.findall(f"{NS}swHeader/{NS}swFile")
    model, = manifest.findall(f"{NS}swModelList/{NS}swModel")
    config, = manifest.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    source = PureWindowsPath(file.attrib["swPath"])
    need(source.suffix.casefold() == ".sldprt" and model.get("swName") == source.stem
         and model.get("swFileRef") == file.get("id") and config.get("swModelRef") == model.get("id")
         and file.get("swDocType") == "PART" and model.get("swConfigurationName") == "Default"
         and model.get("swConfigurationId") == "0" and config.get("swReference")
         and tuple(config.get(field) for field in ("swName", "swID", "swMostRecentConfiguration",
                                                    "swConfigurationNeedsUpdate", "swDefeatureConfiguration"))
         == ("Default", "0", "YES", "NO", "NO"), "Unmeasured patterned part model or configuration owner")
    errors = []
    history = read_history(streams, errors)
    features = {item[0]: item[1] for item in TIMELINE}
    rows = [row for row in history if row["source_id"] in features or row["name"] in features.values()]
    need(not errors and len(rows) == len(features) and all(not row.get("suppressed") for row in rows)
         and {row["source_id"]: row["name"] for row in rows} == features,
         "The seven original feature owners have changed")
    by_id = {row["source_id"]: row for row in rows}
    need(by_id[40]["properties"].get("DissectableChildren") == "33"
         and by_id[47]["parameters"].get("D1") in ("2", "3", "4"),
         "The original cut sketch or linear pattern changed ownership")
    return count


def expanded(archive):
    return {name: value.expanded for name, value in archive.streams.items()}


def rewrite(payload, radius_mm, layout, *, release, count=2):
    """Change the supported radius, spacing or count while retaining the source archive."""
    codec = archive_codec()
    parse = codec["parse_archive"]
    archive = parse(payload)
    need(unpack_from(">I", payload, 4)[0] == 4, "Unmeasured native patterned part container")
    streams = expanded(archive)
    rows = inspect_envelope(streams, release)
    source = records.inspect(streams, release)
    need(all(near(getattr(source.layout, field), getattr(layout, field)) for field in ("outer", "depth", "x", "y", "fillet")),
         "Keep source version supports editing the patterned hole radius, spacing and count on this part. Save other edits as FCStd.")
    requested = radius_mm / 1000
    new_radius = source.value if near(requested, source.value) else requested
    new_pitch = source.layout.pitch if near(layout.pitch, source.layout.pitch) else layout.pitch
    target = replace(source.layout, pitch=new_pitch)
    target.check_radius(new_radius, instances=count)
    if new_radius == source.value and target == source.layout and count == source.count:
        geometry.verify_partition(streams[PARTITION], source.value, source.layout, count=count)
        return payload
    changes = {}
    if new_radius != source.value:
        changes.update(records.radius_replacements(streams, source, new_radius))
    if target != source.layout:
        changes.update(records.pitch_replacements(streams | changes, source, target))
    if count != source.count:
        changes.update(replace_count_slots(streams | changes, source.pattern, count))
    changes[PARTITION] = geometry.replace_bores(streams[PARTITION], source.value, new_radius, source.layout, target,
                                                source_count=source.count, count=count)
    need({RF, PMI, PARTITION} <= changes.keys(), "The pattern records and native body changes are incomplete")
    written = parse(codec["rewrite_archive"](archive, changes, relocate=True))
    result = omit_display(codec, written)
    reopened = expanded(parse(result))
    expected = {key: value for key, value in (streams | changes).items() if key != DISPLAY}
    reopened_radius = records.inspect(reopened, release)
    need(reopened == expected and inspect_envelope(reopened, release) == rows
         and reopened_radius.value == new_radius and reopened_radius.layout == target
         and reopened_radius.pattern == replace(source.pattern, count=count),
         "The edited native radius, release, or unrelated source data did not survive readback")
    return result

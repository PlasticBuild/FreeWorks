# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read a named part's saved configuration roster and its independently stored solids."""

from struct import pack, unpack_from
from xml.etree import ElementTree as ET

from .sldtree.configuration_objects import _Archive
from .native_corner_mirror_labels import _declaration, _string

NS = "{http://www.solidworks.com/sw2003/schema}"
MANAGER = "Contents/CMgrHdr2"
INDEX = "swXmlContents/Features"
PREFIX = b"\xff\xff\x01\x00\x13\x00dmConfigMgrHeader_c"


def configuration_count(streams):
    data = streams.get(MANAGER, b"")
    if data.startswith(PREFIX) and len(data) >= len(PREFIX) + 2:
        return unpack_from("<H", data, len(PREFIX))[0]
    return 0


def _binary_rows(streams, legacy):
    archive = _Archive(streams[MANAGER])
    archive.object(b"dmConfigMgrHeader_c")
    count, = archive.fields("<H")
    archive.check(1 < count <= 256, "Unsupported part configuration count")
    rows = {}
    for slot in range(count):
        archive.object(b"dmConfigHeader_c")
        recent, = archive.fields("<I")
        name = archive.wide()
        stored, stamp = archive.fields("<II")
        archive.wide()  # Display description can differ from the actual name.
        # A 2016 (9000) part keeps the configuration ids it was given when configurations were
        # added and removed (here 11..19), not 0..count-1. Later versions number the slots in order.
        archive.check(name and (stored == slot or legacy and stored not in rows and (not rows or stored > max(rows)))
                      and recent in (0, 1), "Invalid named configuration header")
        # -1, or the slot a derived configuration belongs to (a weldment's "As welded" under "As machined")
        parent, stale = archive.fields("<iI")
        archive.check(parent == -1 or parent in rows, "Unknown parent configuration")
        archive.check(stale in (0, 1), "Unknown native rebuild flag")
        archive.check(archive.wide() == "" and archive.wide() == "", "Unknown extended configuration header")
        flags, = archive.fields("<i")
        if not legacy:
            archive.take(12)  # Reserved storage and two view counters.
        rows[stored] = (name, bool(recent), stamp, flags, bool(stale))
    stamp, = archive.fields("<I")
    archive.check(stamp > 0, "Missing configuration manager timestamp")
    if not legacy:
        archive.check(archive.fields("<I") == (2,), "Unexpected configuration manager footer")
    archive.end()
    return rows


def stored_header(data, created):
    """(configuration name, slot) in a stored configuration's model header, or None. ("", -1) is the primary model's."""
    pos = _declaration(data, b"moCStringHandle_c")
    _, middle = _string(data, pos)
    _, pos = _string(data, middle + 2)
    if data[pos:pos + 7] != b"\x02\x00\x00" + pack("<I", created):
        return None
    pos += 7
    for _ in range(3):
        empty, pos = _string(data, pos)
        if empty:
            return None
    # 00 08 on the files this was measured on; 00 00 on the SOLIDWORKS 2024 U-Joint pin (LONG/SHORT)
    if data[pos:pos + 2] not in (b"\x00\x08", b"\x00\x00") or data[pos + 6:pos + 18] != pack("<IIi", 1, 0, -1):
        return None
    stored_name, pos = _string(data, pos + 18)
    return stored_name, unpack_from("<i", data, pos)[0]


def _stored_header_matches(data, name, slot, created):
    """Slot zero can retain an unnamed primary-model handle after its configuration is renamed."""
    found = stored_header(data, created)
    if found is None:
        return False
    stored_name, stored_slot = found
    if stored_slot == slot and stored_name and name.startswith(stored_name + "<") and name.endswith(">"):
        return True         # a weldment renames "Default" to "Default<As Machined>"; the header keeps the old name
    return (stored_name, stored_slot) == (name, slot) or (slot == 0 and (stored_name, stored_slot) == ("", -1))


def saved_part_index(streams, slots):
    """Return only independently matched XML/binary identities and their active slot."""
    root = ET.fromstring(streams[INDEX])
    version = root.get("swVersion")
    def require(condition, message):
        if not condition:
            raise ValueError(message)
    require(root.tag == NS + "swSolidWorks" and version in ("9000", "16000", "17000"),
            "Unsupported named part configuration index")
    legacy = version == "9000"
    rows = _binary_rows(streams, legacy)
    models = root.findall(f"{NS}swModelList/{NS}swModel")
    by_id = {item.attrib["id"]: item for item in models}
    files = root.findall(f"{NS}swHeader/{NS}swFile")
    require(len(files) == 1 and files[0].get("swDocType") == "PART" and len(models) == len(by_id) == len(rows),
            "Ambiguous file or model in named part index")
    if legacy:
        # A 2016 file can still carry the streams of configuration ids it no longer has (neither
        # the binary manager nor the XML roster names them). They are left-overs, not configurations.
        slots = {slot for slot in slots if slot in rows}
    created, saved = unpack_from("<II", streams["ModelStamps"])
    require(files[0].get("swCreationTime") == str(created), "Native and XML creation stamps disagree")
    configs, active, used_models = {}, [], set()
    withheld = set()
    for config in root.findall(f"{NS}swConfigurationList/{NS}swConfiguration"):
        slot = int(config.attrib["swID"])
        model_id = config.attrib["swModelRef"]
        model = by_id[model_id]
        name, recent, stamp, flags, stale = rows[slot]
        stored = f"Contents/Config-{slot}-Partition" in streams
        obsolete_member = (not legacy and stored and not recent and not stale
                           and config.get("swConfigurationNeedsUpdate") == "YES"
                           and model.get("swLastModifiedStamp") is None)
        # 2016: a sibling whose solid is still stored but whose XML says it needs a rebuild. The
        # stored solid is out of date, so it is not offered; only the saved active one opens.
        legacy_obsolete = (legacy and stored and not recent and not stale
                           and config.get("swConfigurationNeedsUpdate") == "YES"
                           and model.get("swLastModifiedStamp") == str(stamp))
        if obsolete_member or legacy_obsolete:
            withheld.add(slot)
        reported_stale = stale or obsolete_member
        require(slot not in configs and model_id not in used_models and name == config.get("swName")
                and model.get("swFileRef") == files[0].get("id")
                and model.get("swConfigurationId") == str(slot) and model.get("swConfigurationName") == name
                and model.get("swLastModifiedStamp") == (None if reported_stale else str(stamp))
                and model.get("swConfigurationFlags") == str(flags)
                and config.get("swMostRecentConfiguration") == ("YES" if recent else "NO")
                and config.get("swConfigurationNeedsUpdate") == ("YES" if reported_stale or legacy_obsolete else "NO"),
                "The configuration index disagrees with the binary manager")
        used_models.add(model_id)
        configs[slot] = (name, model)
        if stored:
            require((obsolete_member or legacy_obsolete or config.get("swConfigurationNeedsUpdate") == "NO")
                    and config.get("swDefeatureConfiguration", "NO" if legacy else "") == "NO",
                    "Stored configuration geometry is stale or simplified")
            if not legacy:
                require(_stored_header_matches(streams[f"Contents/Config-{slot}-ModelHeader"], name, slot, created),
                        "Stored configuration identity and model header disagree")
        if recent:
            require(stamp == saved and stored, "The saved active configuration has no current stored solid")
            active.append(slot)
    require(configs.keys() == rows.keys() and slots <= rows.keys() and len(active) == 1
            and len(set(item[0] for item in configs.values())) == len(rows),
            "The named configuration roster is incomplete or ambiguous")
    if not legacy:
        require(streams["Header2"] == streams[f"Contents/Config-{active[0]}-ModelHeader"],
                "Saved active selection and current native model header disagree")
    if withheld and legacy:
        configs = {slot: value for slot, value in configs.items() if slot not in withheld}
    elif withheld:
        from .native_tube_stale_slot import qualified_active
        qualified_active(streams, rows, active[0], withheld)
        # The old slot still has physical members. Its native XML explicitly
        # withholds the revision needed to consider them current.
        configs = {active[0]: configs[active[0]]}
    return configs, active[0], streams


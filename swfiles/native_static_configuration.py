# SPDX-License-Identifier: LGPL-2.1-or-later
"""Identify the configuration a part was saved in, or one an assembly asks for by name, for static import."""
from struct import error as StructError, unpack_from
from xml.etree import ElementTree as ET
import re

from .native_configured_part_index import INDEX, NS, configuration_count, stored_header


def sole_saved_view(data):
    """Return the slot and name of the one configuration the part was saved in. Never authorize a writer.

    Four records name it: the XML index marks it as the most recent one and as up to date, its model carries the
    file's own save stamp, and the current model header is its header and no other configuration's. They agree in
    every 2018 to 2026 part measured. The other configurations are not judged: a part whose full list cannot be
    read still opens as SOLIDWORKS last showed it."""
    try:
        xml = ET.fromstring(data[INDEX])
        if xml.tag != NS+"swSolidWorks":
            return None
        files = {f.attrib["id"]:f for f in xml.findall(f"{NS}swHeader/{NS}swFile")}
        models = xml.findall(f"{NS}swModelList/{NS}swModel")
        configs = xml.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
        by_id = {m.attrib["id"]:m for m in models}
        names = {c.attrib["swName"] for c in configs}
        ids = {int(c.attrib["swID"]) for c in configs}
        if (not 1 < len(configs) == configuration_count(data) == len(names) == len(ids)
                or len(by_id) != len(models) or not all(names) or any(i < 0 for i in ids)):
            return None
        active, = [c for c in configs if c.get("swMostRecentConfiguration") == "YES"]
        slot = int(active.attrib["swID"])
        name = active.attrib["swName"]
        model = by_id[active.attrib["swModelRef"]]
        file = files[model.attrib["swFileRef"]]
        created, saved = unpack_from("<II", data["ModelStamps"])
        if (file.get("swDocType") != "PART" or file.get("swCreationTime") != str(created)
                or model.get("swConfigurationName") != name or model.get("swConfigurationId") != str(slot)
                or model.get("swLastModifiedStamp") != str(saved)
                or active.get("swConfigurationNeedsUpdate") != "NO"
                or active.get("swDefeatureConfiguration", "NO") != "NO"):
            return None
        current = [int(m[1]) for key in data if (m := re.fullmatch(r"Contents/Config-(\d+)-ModelHeader", key))
                   and data[key] == data["Header2"]]
        if current != [slot] or f"Contents/Config-{slot}-Partition" not in data:
            return None
        return slot, name, data
    except (KeyError, ValueError, IndexError, ET.ParseError, StructError):
        return None


def stored_view(data, name):
    """The slot and name of the configuration called name, when its own solid is stored and up to date. Never authorize
    a writer.

    For a part whose full list saved_part_index does not accept (a comment on a configuration, numbers left out where one
    was deleted, one renamed after its solid was saved): the XML index gives the name one slot and calls it up to date, and
    the model header stored in that slot is this file's and names the slot, or is the primary model's own."""
    try:
        xml = ET.fromstring(data[INDEX])
        if xml.tag != NS + "swSolidWorks":
            return None
        file, = xml.findall(f"{NS}swHeader/{NS}swFile")
        models = {m.attrib["id"]: m for m in xml.findall(f"{NS}swModelList/{NS}swModel")}
        configs = xml.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
        if len({c.attrib["swID"] for c in configs}) != len(configs) or configuration_count(data) != len(configs):
            return None
        config, = [c for c in configs if c.attrib["swName"] == name]
        slot, model = int(config.attrib["swID"]), models[config.attrib["swModelRef"]]
        created = unpack_from("<I", data["ModelStamps"])[0]
        if (file.get("swDocType") != "PART" or file.get("swCreationTime") != str(created)
                or model.get("swFileRef") != file.get("id") or model.get("swConfigurationName") != name
                or model.get("swConfigurationId") != str(slot) or not model.get("swLastModifiedStamp")
                or config.get("swConfigurationNeedsUpdate") != "NO"
                or config.get("swDefeatureConfiguration", "NO") != "NO"
                or f"Contents/Config-{slot}-Partition" not in data):
            return None
        header = stored_header(data[f"Contents/Config-{slot}-ModelHeader"], created)
        if header is None or header[1] != slot and header != ("", -1):
            return None
        return slot, name, data
    except (KeyError, ValueError, IndexError, ET.ParseError, StructError):
        return None

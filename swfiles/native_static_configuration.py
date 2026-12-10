# SPDX-License-Identifier: LGPL-2.1-or-later
"""Identify a single materialized 2025 default view for static import."""
from struct import error as StructError, unpack_from
from xml.etree import ElementTree as ET
import re

from .native_configured_part_index import INDEX, NS, _stored_header_matches, configuration_count


def sole_saved_view(data):
    """Return the independently identified slot and name. Never authorize a writer."""
    try:
        xml = ET.fromstring(data[INDEX])
        if xml.tag != NS+"swSolidWorks" or xml.get("swVersion") != "18000":
            return None
        file, = xml.findall(f"{NS}swHeader/{NS}swFile")
        models = xml.findall(f"{NS}swModelList/{NS}swModel")
        configs = xml.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
        by_id = {m.attrib["id"]:m for m in models}
        names = {c.attrib["swName"] for c in configs}
        ids = {int(c.attrib["swID"]) for c in configs}
        if (not 1 < len(configs) == configuration_count(data) == len(by_id) == len(models) == len(names) == len(ids)
                or not all(names) or any(i < 0 for i in ids)):
            return None
        created, saved = unpack_from("<II", data["ModelStamps"])
        if file.get("swDocType") != "PART" or file.get("swCreationTime") != str(created):
            return None
        active, = [c for c in configs if c.get("swMostRecentConfiguration") == "YES"]
        slot = int(active.attrib["swID"])
        name = active.attrib["swName"]
        if {c.attrib["swModelRef"] for c in configs} != by_id.keys():
            return None
        for c in configs:
            model = by_id[c.attrib["swModelRef"]]
            current = c is active
            if (model.get("swFileRef") != file.attrib["id"] or model.get("swConfigurationName") != c.attrib["swName"]
                    or model.get("swConfigurationId") != c.attrib["swID"] or model.get("swName") != file.attrib["swPath"]
                    or c.get("swMostRecentConfiguration") != ("YES" if current else "NO")
                    or c.get("swConfigurationNeedsUpdate") != ("NO" if current else "YES")
                    or c.get("swDefeatureConfiguration") != "NO"
                    or model.get("swLastModifiedStamp") != (str(saved) if current else None)):
                return None
        # Check actual binary membership independently for each class. A missing
        # header or a second cached configuration prevents this read-only route.
        for member in ("Partition", "ModelHeader", "ResolvedFeatures"):
            keys = {int(m[1]) for key in data if (m := re.fullmatch(rf"Contents/Config-(\d+)-{member}", key))}
            if keys != {slot}:
                return None
        header = data[f"Contents/Config-{slot}-ModelHeader"]
        if header != data["Header2"] or not _stored_header_matches(header,name,slot,created):
            return None
        return slot, name, data
    except (KeyError, ValueError, IndexError, ET.ParseError, StructError):
        return None

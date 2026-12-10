# SPDX-License-Identifier: LGPL-2.1-or-later
"""Configurations, global variables and equations of a SOLIDWORKS 2025 part (file version 18000), from the
file's bytes alone.

SyringePart1 (the one 2025 part with two configurations, "Default" and "60 mL [Syring_Body]") shows the layout:
- swXmlContents/Features lists the configurations: ConfigurationName="..." swConfigurationId="N".
- Contents/Config-<active>: the equation statements as UTF-16 CStrings, '"Barrel Length"= 55' (a global
  variable) and '"D1@Boss-Extrude1"="Barrel Length"' (a dimension driven by an equation).
- Contents/CnfgObjs: one moConfiguredRelationList_c per configuration with "Configure Equation" values:
  CString name, CString value pairs ("Barrel Diameter", "30mm"), each list ending in two empty CStrings.
  The lists carry no configuration id; the active configuration's list is the one whose values equal its
  own statements, and the others follow the remaining configurations in the file's order (only when that
  leaves exactly one way to pair them).
Only the 18000 layout is read (annotate does nothing on other versions)."""

import re

CSTRING = b"\xff\xfe\xff"
STATEMENT = re.compile(r'^\s*"([^"]+)"\s*=\s*(.+?)\s*$')
CONFIG = re.compile(rb'ConfigurationName="([^"]*)" swConfigurationId="(\d+)"')


def cstrings(data, start=0, stop=None):
    """[(offset, text)] of the UTF-16 CStrings (ff fe ff, u8 length or ff + u16 length, UTF-16LE)."""
    out = []
    stop = len(data) if stop is None else stop
    i = data.find(CSTRING, start, stop)
    while i >= 0:
        o = i + 3
        if o >= stop:
            break
        n = data[o]
        o += 1
        if n == 0xFF:
            n = int.from_bytes(data[o:o + 2], "little")
            o += 2
        raw = data[o:o + 2 * n]
        try:
            text = raw.decode("utf-16-le")
        except UnicodeDecodeError:
            text = None
        if text is not None and len(raw) == 2 * n:
            out.append((i, text))
            i = data.find(CSTRING, o + 2 * n, stop)
        else:
            i = data.find(CSTRING, i + 3, stop)
    return out


def configurations(streams):
    """[(id, name)] in the file's order, each name once."""
    xml = streams.get("swXmlContents/Features", b"")
    seen, out = set(), []
    for name, cid in CONFIG.findall(xml):
        key = int(cid)
        if key not in seen:
            seen.add(key)
            out.append((key, name.decode("utf-8", "replace").replace("&amp;", "&").replace("&lt;", "<")
                        .replace("&gt;", ">").replace("&quot;", '"')))
    return out


def statements(payload):
    """[(left, right)] of the equation statements, in the file's order, each left side once."""
    seen, out = set(), []
    for _o, text in cstrings(payload):
        m = STATEMENT.match(text)
        if not m:
            continue
        left, right = m.group(1).strip(), m.group(2).strip()
        if not left or left in seen or not right:
            continue
        seen.add(left)
        out.append((left, right))
    return out


def configured_lists(cnfg):
    """[{name: value}] per moConfiguredRelationList_c, in the stream's order."""
    lists = []
    start = cnfg.find(b"moConfiguredRelationList_c")
    if start < 0:
        return lists
    strings = [t for _o, t in cstrings(cnfg, start)]
    cur, i = {}, 0
    while i < len(strings):
        name = strings[i]
        if name == "":
            if cur:
                lists.append(cur)
                cur = {}
            i += 1
            continue
        if i + 1 >= len(strings):
            break
        cur[name] = strings[i + 1]
        i += 2
    if cur:
        lists.append(cur)
    return lists


def _num(text):
    m = re.match(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(mm|in|deg|°)?\s*$", str(text))
    if not m:
        return None
    return float(m.group(1)), (m.group(2) or "").replace("°", "deg")


def same_value(a, b):
    x, y = _num(a), _num(b)
    if x is None or y is None:
        return str(a).strip() == str(b).strip()
    return abs(x[0] - y[0]) < 1e-9 and (not x[1] or not y[1] or x[1] == y[1])


def active_id(streams):
    ids = sorted(int(m.group(1)) for k in streams for m in [re.match(r"Contents/Config-(\d+)-ResolvedFeatures$", k)] if m)
    return ids[0] if len(ids) == 1 else None


def decode(streams):
    """{"configurations": [{"id", "name", "active"}], "global_variables": [{"name", "value"}],
    "equations": [{"dimension", "expression"}], "configured_values": {configuration name: {variable: value}},
    "notes": [...]} or None when the part has no equations and one configuration."""
    configs = configurations(streams)
    active = active_id(streams)
    payload = streams.get("Contents/Config-%s" % active, b"") if active is not None else b""
    rows = statements(payload)
    if not rows and len(configs) <= 1:
        return None
    notes = []
    globals_ = [{"name": l, "value": r} for l, r in rows if "@" not in l]
    equations = [{"dimension": l, "expression": r} for l, r in rows if "@" in l]
    lists = configured_lists(streams.get("Contents/CnfgObjs", b""))
    configured = {}
    if lists and active is not None:
        values = {g["name"]: g["value"] for g in globals_}
        own = [k for k, d in enumerate(lists) if all(n in values and same_value(v, values[n]) for n, v in d.items())]
        others = [c for c in configs if c[0] != active]
        name_of = dict(configs)
        if len(own) == 1 and len(lists) == len(configs):
            configured[name_of.get(active, "Default")] = lists[own[0]]
            rest = [d for k, d in enumerate(lists) if k != own[0]]
            for (cid, cname), d in zip(others, rest):
                configured[cname] = d
        else:
            notes.append("configured values not paired with configurations (%d lists, %d configurations, %d match "
                         "the active one)" % (len(lists), len(configs), len(own)))
    return {"configurations": [{"id": cid, "name": n, "active": cid == active} for cid, n in configs],
            "global_variables": globals_, "equations": equations, "configured_values": configured, "notes": notes}


def annotate(tree, streams, version):
    """Adds the decoded configurations, global variables and equations to a 2025 tree."""
    if tree is None or version != 18000:
        return
    try:
        info = decode(streams)
    except Exception as exc:  # never stops the tree
        tree.setdefault("errors", []).append({"where": "configurations", "error": "%s: %s" % (type(exc).__name__, exc)})
        return
    if info:
        tree["configurations_2025"] = info

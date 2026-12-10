# SPDX-License-Identifier: LGPL-2.1-or-later
"""The material of a SOLIDWORKS part (name, density, swatch colour, one per configuration) and the mass
properties SOLIDWORKS stored, from the file's bytes alone, and giving the opened part that material.

- swXmlContents/MATERIALTREE (UTF-16 XML): each <material name="Library|Name"> with its <swatchcolor RGB>,
  <physicalproperties><DENS value> in kg/m^3, and <configurationslist> naming each configuration's
  material ("Library|Name|id"). Parts with no material have no such entries. Files without MATERIALTREE (most
  saved before 2025): the name from swXmlContents/KeyWords (Configuration Material="...") and the density
  stored in Contents/Config-<n> after moDensityParameter_c.
- docProps/ISolidWorksInformation.xml, SW-MassProp-Config-<n> (n counts the configurations from 0, in the
  order of swXmlContents/KeyWords): 14 numbers in SI units: centre of mass x, y, z (m), volume (m^3), area
  (m^2), mass (kg), Ixx, Iyy, Izz, Ixy, Ixz, Iyz (kg m^2), then two flags. SOLIDWORKS only writes them after
  Mass Properties was opened, so most parts have none.

Opening a part gives it its material through swstyle.material.assign: the Material row reads the name, and
Mass Properties weighs with the file's density (instead of 1000 kg/m^3). Off with
Mod/FreeWorks ReadSolidWorksMaterial = False. Without the GUI only with FW_SW_MATERIAL=1 (or when the part
already has a Material row)."""

import re

PARAM = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
SWITCH = "ReadSolidWorksMaterial"
MATERIAL = re.compile(r'<material\s+name="([^"]+)"(.*?)</material>', re.S)
CONFIG = re.compile(r'<configuration\s+name="([^"]*)"\s+material="([^"]*)"')
MASS = re.compile(r'name="SW-MassProp-Config-(\d+)"[^>]*>\s*<vt:lpstr>([^<]*)</vt:lpstr>')
KEYWORD_CONFIG = re.compile(r'<Configuration id="(\d+)" Name="([^"]*)"[^>]*Type="ConfigurationManager"')
MASS_KEYS = ("center_m", "volume_m3", "area_m2", "mass_kg", "inertia_kgm2")


def _xml(raw):
    if not raw:
        return ""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "ignore")
    return raw.decode("utf-8", "ignore")


def _unescape(text):
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'") \
        .replace("&amp;", "&")


def materials(streams):
    """{"Library|Name": {"name", "library", "density", "color"}} from MATERIALTREE."""
    out = {}
    for full, body in MATERIAL.findall(_xml(streams.get("swXmlContents/MATERIALTREE", b""))):
        full = _unescape(full)
        library, _, name = full.rpartition("|")
        dens = re.search(r'<DENS\b[^>]*\bvalue="([^"]+)"', body)
        rgb = re.search(r'<swatchcolor\s+RGB="([0-9a-fA-F]{6})"', body)
        transparency = re.search(r'<sldcolorswatch:Optical\b[^>]*\bTransparency="([^"]+)"', body)
        try:
            density = float(dens.group(1)) if dens else None
        except ValueError:
            density = None
        color = tuple(int(rgb.group(1)[i:i + 2], 16) / 255.0 for i in (0, 2, 4)) if rgb else None
        out[full] = {"name": name, "library": library, "density": density, "color": color,
                     "transparency": float(transparency.group(1)) if transparency else 0.0}
    return out


def _configuration_names(streams):
    """Configuration names in the file's order (KeyWords), for SW-MassProp-Config-<n>."""
    names = []
    for _cid, name in KEYWORD_CONFIG.findall(_xml(streams.get("swXmlContents/KeyWords", b""))):
        name = _unescape(name)
        if name not in names:
            names.append(name)
    return names


def stored_mass_properties(streams):
    """{configuration name (or "#n"): {center_m, volume_m3, area_m2, mass_kg, inertia_kgm2, density}}."""
    names = _configuration_names(streams)
    out = {}
    for n, text in MASS.findall(_xml(streams.get("docProps/ISolidWorksInformation.xml", b""))):
        try:
            v = [float(t) for t in text.split(",")]
        except ValueError:
            continue
        if len(v) < 12 or v[3] <= 0:
            continue
        key = names[int(n)] if int(n) < len(names) else "#%s" % n
        out[key] = {"center_m": tuple(v[0:3]), "volume_m3": v[3], "area_m2": v[4], "mass_kg": v[5],
                    "inertia_kgm2": tuple(v[6:12]), "density": v[5] / v[3]}
    return out


KEYWORD_MATERIAL = re.compile(r'<Configuration id="(\d+)" Name="([^"]*)"[^>]*Material="([^"]*)"')
DENSITY_CLASS = b"moDensityParameter_c"


def _stored_density(config_stream):
    """kg/m^3 kept in Contents/Config-<n> (moDensityParameter_c, a double 24 bytes after the class name;
    every 2009-2025 part checked has it there), or None."""
    import struct
    i = config_stream.find(DENSITY_CLASS)
    if i < 0:
        return None
    o = i + len(DENSITY_CLASS) + 24
    if o + 8 > len(config_stream):
        return None
    value = struct.unpack_from("<d", config_stream, o)[0]
    return value if 50.0 <= value <= 25000.0 else None


def keyword_materials(streams):
    """Parts without MATERIALTREE (most files saved before 2025): the material name of each configuration from
    swXmlContents/KeyWords and the density from its Config-<n> stream. ({"KeyWords|Name": {...}},
    {configuration: key or None})."""
    mats, configs = {}, {}
    rows = KEYWORD_MATERIAL.findall(_xml(streams.get("swXmlContents/KeyWords", b"")))
    for n, (_cid, cname, mname) in enumerate(rows):
        cname, mname = _unescape(cname), _unescape(mname).strip()
        if not mname or mname.startswith("Material <") or re.match(r"^PW\d+:", mname):
            configs[cname] = None     # <not specified>, or an appearance id written by old PhotoWorks
            continue
        density = _stored_density(streams.get("Contents/Config-%d" % n, b""))
        if density is None:
            try:
                from swstyle import material as fwmat
                density = fwmat.known_density(mname)
            except Exception:
                density = None
        key = "KeyWords|" + mname
        mats.setdefault(key, {"name": mname, "library": "", "density": density, "color": None,
                              "transparency": 0.0})
        configs[cname] = key
    return mats, configs


def read(streams):
    """{"materials": {...}, "configurations": {name: "Library|Name" or None}, "mass_properties": {...}}."""
    mats = materials(streams)
    if not mats:
        mats, configs = keyword_materials(streams)
        return {"materials": mats, "configurations": configs, "mass_properties": stored_mass_properties(streams)}
    configs = {}
    for name, ref in CONFIG.findall(_xml(streams.get("swXmlContents/MATERIALTREE", b""))):
        ref = _unescape(ref)
        parts = ref.split("|")
        if len(parts) >= 3 and parts[-1].isdigit():
            parts = parts[:-1]
        key = "|".join(parts)
        configs[_unescape(name)] = key if key in mats else None
    return {"materials": mats, "configurations": configs, "mass_properties": stored_mass_properties(streams)}


def material_of(info, configuration_name=None):
    """The material dict of a configuration (the named one, else the only one, else "Default"), or None."""
    if not info or not info["materials"]:
        return None
    configs = info["configurations"]
    key = None
    if configuration_name and configuration_name in configs:
        key = configs[configuration_name]
    elif len(configs) == 1:
        key = next(iter(configs.values()))
    elif "Default" in configs:
        key = configs["Default"]
    elif not configs and len(info["materials"]) == 1:
        key = next(iter(info["materials"]))
    return info["materials"].get(key) if key else None


def _enabled():
    try:
        import FreeCAD as App
        return App.ParamGet(PARAM).GetBool(SWITCH, True)
    except Exception:
        return True


def _wanted(doc):
    """In the GUI always (a part there gets its Material row anyway); without the GUI (save suites, scripts)
    only when the part already has a Material row or FW_SW_MATERIAL=1, so headless documents keep their
    objects as before."""
    import os
    try:
        import FreeCAD as App
        if App.GuiUp:
            return True
    except Exception:
        pass
    if os.environ.get("FW_SW_MATERIAL") == "1":
        return True
    try:
        from swstyle import material as fwmat
        return fwmat.row(doc) is not None
    except Exception:
        return False


def _library_uuid(name, density):
    """FreeCAD's own library material of the same name and about the same density, or ""."""
    try:
        from swstyle import material as fwmat
        lib = fwmat._library()
    except Exception:
        return ""
    for _folder, lname, value, uuid in lib:
        bare = lname.replace("-Generic", "").strip().lower()
        if bare == name.strip().lower() and (density is None or abs(value - density) <= 0.02 * density):
            return uuid
    return ""


def apply(doc, streams, configuration_name=None, log=None):
    """Gives the opened part the file's material. Returns the material dict used, or None."""
    if doc is None or not _enabled() or not _wanted(doc):
        return None
    info = read(streams)
    mat = material_of(info, configuration_name)
    if mat is None or not mat["density"] or mat["density"] <= 0:
        return None
    from swstyle import material as fwmat
    fwmat.assign(doc, mat["name"], mat["density"], _library_uuid(mat["name"], mat["density"]))
    if log is not None:
        log.append("material %s, %g kg/m^3" % (mat["name"], mat["density"]))
    return mat


def apply_from_file(doc, path, configuration_name=None, archives=None):
    """part.open_part's hook: never stops the open."""
    try:
        if not str(path).lower().endswith((".sldprt", ".prtdot")):
            return None
        streams = archives
        if not streams or "swXmlContents/MATERIALTREE" not in streams:
            from .sldtree.container import read_streams
            with open(path, "rb") as handle:
                _kind, streams = read_streams(handle.read())
        return apply(doc, streams, configuration_name)
    except Exception as exc:
        try:
            import FreeCAD as App
            App.Console.PrintLog("SOLIDWORKS part: material not read (%s: %s)\n" % (type(exc).__name__, exc))
        except Exception:
            pass
        return None

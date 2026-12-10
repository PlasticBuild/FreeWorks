# SPDX-License-Identifier: LGPL-2.1-or-later
"""sldlfp-050: SOLIDWORKS weldment profiles (.sldlfp) in the Structural Member's profile lists.

SolidWorks keeps a weldment profile as a library feature part (.sldlfp) in its Weldment Profiles folder,
one folder per Standard, in two layouts:
- a Type file (iso/square tube.sldlfp) whose configurations are the Sizes, as SolidWorks 2024 ships them;
- a Type folder of files, each named for its Size (iso/square tube/40 x 40 x 4.sldlfp), as older libraries
  and many shops keep them.
The file's sketch is the profile (its origin and sketch points are the pierce points). The profiles
SolidWorks ships sit in its install's data/weldment profiles folder (older installs: lang/<language>/
weldment profiles).

FreeWorks' Structural Member read FrameForge's tables and FreeCAD parts (.FCStd) in its own Weldment
Profiles folder only, so none of those .sldlfp profiles could be used. With this on:
- the Standard / Type / Size lists also show the .sldlfp files in FreeWorks' Weldment Profiles folder and in
  SolidWorks' own (found in its install, or set in Mod/FreeWorks/Weldments SolidWorksProfiles), when
  SolidWorks is on this computer (it reads them; without it they are not listed, so no row is dead);
  a Type file's Sizes are its configuration names, read from the file itself (else asked of SolidWorks
  once) and kept in the profile cache;
  a .FCStd of the same Standard, Type and Size wins over a .sldlfp;
- the first time a profile of a Type is used, SolidWorks reads all its Sizes once, hidden,
  each file read-only and closed without saving (sldlfphelper.py, run in the Python FreeWorks uses to drive
  SolidWorks). Each profile is kept as a FreeCAD part in FreeWorks' profile cache, with the sketch's
  points as its pierce points (Point1, Point2...), so it is read again only when the .sldlfp changes;
- a file SolidWorks cannot read says so in plain words, and the other profiles still work.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksWeldmentProfiles (bool; read at
start-up). wemember.py is not edited: _folder_profiles and custom_profile are wrapped at start-up.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import glob
import hashlib
import json
import math
import os
import subprocess
import tempfile

import FreeCAD as App

PARAM = "SolidWorksWeldmentProfiles"
EXT = ".sldlfp"
HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(HERE, "sldlfphelper.py")
CACHE = "Weldment Profiles Cache"
SW_FOLDERS = ("C:/Program Files/SOLIDWORKS Corp/SOLIDWORKS/data/weldment profiles",
              "C:/Program Files/SOLIDWORKS Corp*/SOLIDWORKS/data/weldment profiles",
              "C:/Program Files/SOLIDWORKS Corp/SOLIDWORKS/lang/*/weldment profiles",
              "C:/Program Files/SOLIDWORKS Corp*/SOLIDWORKS/lang/*/weldment profiles")
SEP = "|"                  # "<Type file>.sldlfp|<configuration>": one Size of a Type file (| is not allowed in
                           # a Windows file name)
CONFIG_INDEX = "configurations.json"
ORIGINAL = {}
TIMEOUT = 900


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _wm():
    from . import wemember
    return wemember


# ---------------------------------------------------------------- where the profiles are
def solidworks_here():
    try:
        from swfiles import swapp
        return swapp.use_solidworks()
    except Exception as _fw_err:
        _fw_log("sldlfp.py:swapp", _fw_err)
        return False


def sw_folders():
    """SolidWorks' own weldment profiles folders: the setting alone when set, else its install's data folder
    and its lang folders (English first), each once."""
    try:
        own = App.ParamGet(_wm().PARAMS).GetString("SolidWorksProfiles", "")
    except Exception:
        own = ""
    if own:
        return [own] if os.path.isdir(own) else []
    found = []
    for pattern in SW_FOLDERS:
        try:
            hits = [p for p in glob.glob(pattern) if os.path.isdir(p)]
        except Exception as _fw_err:
            _fw_log("sldlfp.py:glob", _fw_err)
            continue
        hits.sort(key=lambda p: (0 if "english" in p.lower() else 1, p))
        for p in hits:
            if os.path.normcase(os.path.abspath(p)) not in {os.path.normcase(os.path.abspath(q)) for q in found}:
                found.append(p)
    return found


def sw_folder():
    """The first of SolidWorks' weldment profiles folders, else ""."""
    found = sw_folders()
    return found[0] if found else ""


def roots():
    out = [_wm().profiles_folder()]
    for sw in sw_folders():
        if os.path.normcase(os.path.abspath(sw)) not in {os.path.normcase(os.path.abspath(p)) for p in out}:
            out.append(sw)
    return out


def split_ref(ref):
    """(file, configuration or "") of a profile reference."""
    path, sep, config = str(ref).partition(SEP)
    return path, (config if sep else "")


def is_sldlfp(ref):
    return split_ref(ref)[0].lower().endswith(EXT)


# ---------------------------------------------------------------- the Sizes of a Type file
def _index_key(path):
    try:
        stamp = "%d" % int(os.path.getmtime(path))
    except OSError:
        stamp = "0"
    return os.path.normcase(os.path.abspath(path)) + "|" + stamp


def _load_index():
    try:
        with open(os.path.join(cache_dir(), CONFIG_INDEX), encoding="utf-8") as fh:
            got = json.load(fh)
        return got if isinstance(got, dict) else {}
    except Exception:
        return {}


def _save_index(index):
    try:
        os.makedirs(cache_dir(), exist_ok=True)
        with open(os.path.join(cache_dir(), CONFIG_INDEX), "w", encoding="utf-8") as fh:
            json.dump(index, fh, indent=0, sort_keys=True)
    except Exception as _fw_err:
        _fw_log("sldlfp.py:index", _fw_err)


def file_configurations(path):
    """The configuration names stored in the file itself (its swXmlContents/Features), [] if none are found."""
    try:
        from swfiles.sldtree.container import read_streams
        from swfiles.sldtree.configs_2025 import configurations
        with open(path, "rb") as fh:
            _kind, streams = read_streams(fh.read())
        return [name for _cid, name in configurations(streams) if name]
    except Exception as _fw_err:
        _fw_log("sldlfp.py:configs", _fw_err)
        return []


def configurations_of(paths, ask_solidworks=True):
    """{path: [configuration names]} of Type files: from the cache, else the file, else one SolidWorks run
    for all the rest (only when ask_solidworks). A file with none read is left out."""
    index = _load_index()
    out, missing, changed = {}, [], False
    for path in paths:
        key = _index_key(path)
        names = index.get(key)
        if not names:
            names = file_configurations(path)
            if names:
                index[key], changed = names, True
        if names:
            out[path] = list(names)
        else:
            missing.append(path)
    if missing and ask_solidworks:
        try:
            got = read_with_solidworks(missing, mode="--configurations")
        except Exception as _fw_err:
            _fw_log("sldlfp.py:sw-configs", _fw_err)
            got = {}
        for path in missing:
            names = (got.get(path) or {}).get("configurations") or []
            if names:
                out[path] = list(names)
                index[_index_key(path)], changed = list(names), True
    if changed:
        _save_index(index)
    return out


def scan(root, ask_solidworks=True):
    """{standard: {type: [(size, reference)]}} of the .sldlfp profiles under root: a Type folder's files (the
    reference is the file), and a Type file's configurations (the reference is "file|configuration")."""
    out = {}
    try:
        standards = sorted(os.listdir(root))
    except OSError:
        return out
    type_files = []
    for std in standards:
        sdir = os.path.join(root, std)
        if not os.path.isdir(sdir):
            continue
        try:
            entries = sorted(os.listdir(sdir))
        except OSError:
            continue
        for kind in entries:
            kdir = os.path.join(sdir, kind)
            if os.path.isdir(kdir):
                try:
                    files = [(os.path.splitext(f)[0], os.path.join(kdir, f)) for f in sorted(os.listdir(kdir))
                             if f.lower().endswith(EXT)]
                except OSError:
                    files = []
                if files:
                    out.setdefault(std, {}).setdefault(kind, []).extend(files)
            elif kind.lower().endswith(EXT):
                type_files.append((std, os.path.splitext(kind)[0], kdir))
    configs = configurations_of([p for _s, _k, p in type_files], ask_solidworks) if type_files else {}
    for std, kind, path in type_files:
        names = configs.get(path) or []
        if len(names) == 1 and names[0].lower() == "default":
            continue                                   # a plain part kept beside the Types: no Sizes
        rows = out.setdefault(std, {}).setdefault(kind, [])
        have = {r[0].lower() for r in rows}
        for name in names:
            if name.lower() not in have:
                rows.append((name, path + SEP + name))
                have.add(name.lower())
    return {std: kinds for std, kinds in ((s, {k: r for k, r in ks.items() if r}) for s, ks in out.items()) if kinds}


def merged(own, extra_roots):
    """FreeWorks' folder rows (own) with the .sldlfp rows of the roots added; a size own has already wins."""
    wm = _wm()
    out = {std: {k: list(rows) for k, rows in kinds.items()} for std, kinds in own.items()}
    for root in extra_roots:
        for std, kinds in scan(root).items():
            for kind, files in kinds.items():
                rows = out.setdefault(std, {}).setdefault(kind, [])
                have = {r[0].lower() for r in rows}
                for size, path in files:
                    if size.lower() not in have:
                        rows.append((size, wm.CUSTOM, path, size))
                        have.add(size.lower())
                rows.sort(key=lambda r: r[0].lower())
    return out


def folder_profiles():
    """wemember._folder_profiles with the .sldlfp profiles (only while SolidWorks can read them)."""
    own = ORIGINAL["folder"]()
    if not solidworks_here():
        return own
    return merged(own, roots())


# ---------------------------------------------------------------- the cache
def cache_dir():
    return os.path.join(App.getUserAppDataDir(), "FreeWorks", CACHE)


def _safe(name):
    return "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in name).strip(" .") or "profile"


def size_name(ref):
    path, config = split_ref(ref)
    return config or os.path.splitext(os.path.basename(path))[0]


def cache_path(ref):
    """The FreeCAD part kept for a .sldlfp profile: named for its size, keyed by its file, its configuration
    and the file's time."""
    path, config = split_ref(ref)
    try:
        stamp = "%d" % int(os.path.getmtime(path))
    except OSError:
        stamp = "0"
    base = os.path.normcase(os.path.abspath(path)) + "|" + stamp + ("|" + config if config else "")
    key = hashlib.md5(base.encode("utf-8")).hexdigest()[:10]
    return os.path.join(cache_dir(), "%s-%s.FCStd" % (_safe(size_name(ref)), key))


# ---------------------------------------------------------------- reading with SolidWorks
def read_with_solidworks(paths, mode=None):
    """{reference: data or {"error": ...}} read by sldlfphelper.py in SolidWorks' helper Python
    (mode "--configurations": {file: {"configurations": [names]}})."""
    from swfiles import swapp
    python = swapp.com_python()
    if not python:
        raise RuntimeError("No Python that can drive the other CAD program was found (pywin32 is needed).")
    fd, out = tempfile.mkstemp(prefix="fw-sldlfp-", suffix=".json")
    os.close(fd)
    os.remove(out)
    log = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
    proc = subprocess.Popen([python, "-I", HELPER] + ([mode] if mode else []) + [out] + list(paths), stdout=log, stderr=subprocess.STDOUT,
                            creationflags=swapp._flags())
    cancelled = swapp._wait(proc, "Reading weldment profiles...", TIMEOUT)
    log.seek(0)
    text = log.read()
    log.close()
    if cancelled:
        raise RuntimeError("Reading the weldment profiles was cancelled.")
    result = None
    if os.path.exists(out):
        try:
            with open(out, encoding="utf-8") as fh:
                result = json.load(fh)
        finally:
            os.remove(out)
    if not result or not result.get("ok"):
        why = (result or {}).get("error") or (text.strip().splitlines() or ["no answer"])[-1]
        App.Console.PrintLog("FreeCAD sldlfphelper:\n%s\n" % text)
        raise RuntimeError("The weldment profiles could not be read: %s" % why)
    return result.get("files", {})


# ---------------------------------------------------------------- building the FreeCAD part
def arc_angles(c, a, b, ccw):
    """(start, end) angles in radians of the arc from a to b about c, end > start, counterclockwise."""
    s = math.atan2(a[1] - c[1], a[0] - c[0])
    e = math.atan2(b[1] - c[1], b[0] - c[0])
    if not ccw:
        s, e = e, s
    while e <= s + 1e-12:
        e += 2 * math.pi
    return s, e


def geometry(data):
    """Part geometry (in the sketch's plane, z = 0) of the helper's segments."""
    import Part
    V = App.Vector
    out = []
    for seg in data.get("segments", []):
        kind = seg.get("kind")
        if kind == "line":
            a, b = seg["a"], seg["b"]
            if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-9:
                out.append(Part.LineSegment(V(a[0], a[1], 0), V(b[0], b[1], 0)))
        elif kind == "circle":
            out.append(Part.Circle(V(seg["c"][0], seg["c"][1], 0), V(0, 0, 1), float(seg["r"])))
        elif kind == "arc":
            c, a = seg["c"], seg["a"]
            r = math.hypot(a[0] - c[0], a[1] - c[1])
            s, e = arc_angles(c, a, seg["b"], seg.get("ccw", True))
            out.append(Part.ArcOfCircle(Part.Circle(V(c[0], c[1], 0), V(0, 0, 1), r), s, e))
    return out


def pierce_points(data):
    """{"Point1": (x, y), ...}: the sketch's points, as wemember keeps predefined pierce points."""
    return {"Point%d" % i: (float(p[0]), float(p[1])) for i, p in enumerate(data.get("points", []), 1)}


def _shown(ref):
    """How a profile is named in a message: the file, and its Size when it is a configuration."""
    path, config = split_ref(ref)
    name = os.path.basename(path)
    return "%s (%s)" % (name, config) if config else name


def write_part(path, data, target):
    """A FreeCAD part at target holding the profile sketch (and its pierce points)."""
    wm = _wm()
    geo = geometry(data)
    if not geo:
        raise ValueError("%s: its sketch has no lines or arcs" % _shown(path))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    try:
        doc = App.newDocument("FWWeldProfile", hidden=True)
    except TypeError:
        doc = App.newDocument("FWWeldProfile")
    try:
        sk = doc.addObject("Sketcher::SketchObject", "Profile")
        sk.Label = size_name(path)
        sk.addGeometry(geo, False)
        points = pierce_points(data)
        if points:
            sk.addProperty("App::PropertyString", wm.PIERCE_PROPERTY, "Weldment", "Pierce points (from the .sldlfp)")
            setattr(sk, wm.PIERCE_PROPERTY, json.dumps(points))
        sk.addProperty("App::PropertyString", "SolidWorksProfile", "Weldment", "The .sldlfp this was read from")
        sk.SolidWorksProfile = path
        doc.recompute()
        if not any(w.isClosed() for w in sk.Shape.Wires):
            raise ValueError("%s: its sketch is not closed" % _shown(path))
        doc.saveAs(target)
    finally:
        App.closeDocument(doc.Name)
    return target


def _type_batch(ref):
    """Every unread profile of ref's Type: the Type file's configurations, or the Type folder's files."""
    path, config = split_ref(ref)
    if config:
        names = configurations_of([path], ask_solidworks=False).get(path) or []
        batch = [path + SEP + n for n in names if not os.path.exists(cache_path(path + SEP + n))]
    else:
        folder = os.path.dirname(path)
        try:
            listed = sorted(os.listdir(folder))
        except OSError:
            listed = []
        batch = [os.path.join(folder, f) for f in listed
                 if f.lower().endswith(EXT) and not os.path.exists(cache_path(os.path.join(folder, f)))]
    if ref not in batch:
        batch.insert(0, ref)
    return batch


def prepare(path):
    """The cached FreeCAD part of a .sldlfp profile; reads it, with every unread profile of its Type, first."""
    target = cache_path(path)
    if os.path.exists(target):
        return target
    batch = _type_batch(path)
    got = read_with_solidworks(batch)
    problems = {}
    for p in batch:
        data = got.get(p) or {"error": "The other CAD program gave nothing back"}
        if "error" in data:
            problems[p] = data["error"]
            continue
        try:
            write_part(p, data, cache_path(p))
        except Exception as exc:
            problems[p] = str(exc)
    if path in problems:
        raise ValueError("The profile %s could not be read: %s" % (_shown(path), problems[path]))
    for p, why in problems.items():
        App.Console.PrintWarning("FreeCAD: weldment profile %s not read: %s\n" % (_shown(p), why))
    return target


def custom_profile(path):
    """wemember.custom_profile for a .sldlfp: its cached FreeCAD part."""
    if is_sldlfp(path):
        return ORIGINAL["custom"](prepare(path))
    return ORIGINAL["custom"](path)


def install():
    """startup: the Structural Member lists .sldlfp profiles and reads them through SolidWorks."""
    if not enabled():
        return False
    wm = _wm()
    if getattr(wm.custom_profile, "_fw_sldlfp", False):
        return True
    ORIGINAL["folder"], ORIGINAL["custom"] = wm._folder_profiles, wm.custom_profile
    folder_profiles._fw_sldlfp = True
    custom_profile._fw_sldlfp = True
    wm._folder_profiles, wm.custom_profile = folder_profiles, custom_profile
    return True

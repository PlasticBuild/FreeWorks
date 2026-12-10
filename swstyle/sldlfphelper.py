# SPDX-License-Identifier: LGPL-2.1-or-later
"""sldlfp-050 helper: reads the profile sketch of SOLIDWORKS weldment profile files (.sldlfp).

Runs OUTSIDE FreeCAD, in the Python swfiles.swapp finds for driving SolidWorks (pywin32):
    python -I sldlfphelper.py OUT.json PROFILE1 [PROFILE2 ...]
    python -I sldlfphelper.py --configurations OUT.json FILE1.sldlfp [FILE2.sldlfp ...]
A PROFILE is a file (a Type folder's Size file) or "FILE|CONFIGURATION" (one Size of a Type file, as
SolidWorks 2024 ships them). Each file is opened read-only and silent, in each configuration asked, and the profile sketch's segments and points are read in the
sketch's own coordinates (mm). r4: each configuration is opened directly (no configuration is switched
in a read-only document) and the file is closed again WITHOUT saving. A file the user already has
open in SolidWorks is read and left open. SolidWorks is left running if it was running, and asked to
exit if this helper started it. Nothing is ever written to a SolidWorks file.

OUT.json: {"ok": true, "files": {PROFILE: {"sketch": name, "segments": [...], "points": [[x, y], ...]} or
{"error": text}}}; with --configurations, {FILE: {"configurations": [names]} or {"error": text}}. A segment is {"kind": "line", "a": [x, y], "b": [x, y]}, {"kind": "arc", "c": [x, y],
"a": [x, y], "b": [x, y], "ccw": bool} or {"kind": "circle", "c": [x, y], "r": r}.
"""
import json
import math
import sys

MM = 1000.0
DOC_PART = 1                       # swDocPART
OPEN_SILENT, OPEN_READONLY = 1, 2  # swOpenDocOptions_Silent, swOpenDocOptions_ReadOnly
SEG_LINE, SEG_ARC = 0, 1           # swSketchSegments_e
PROFILE_TYPES = ("ProfileFeature",)
SEP = "|"


def _xy(point):
    return [round(float(point.X) * MM, 6), round(float(point.Y) * MM, 6)]


def _call(obj, name, *args):
    """A property of a SolidWorks object (late bound: some come as methods)."""
    attr = getattr(obj, name)
    return attr(*args) if callable(attr) and not hasattr(attr, "_oleobj_") else attr


def _m(obj, name, *args):
    """Call a SolidWorks METHOD. r4: pywin32's late binding first reads a method name as a property, so
    a method without arguments (FirstFeature, GetStartPoint2...) already ran and gave back its result,
    and calling that result raised "Member not found" (chain 66). The name is flagged as a method first."""
    _methods(obj, name)
    return getattr(obj, name)(*args)


def segment(seg):
    """One sketch segment as a dict, or None for what a profile does not use (construction, text...)."""
    try:
        if _call(seg, "ConstructionGeometry"):
            return None
    except Exception:
        pass
    kind = _m(seg, "GetType")
    if kind == SEG_LINE:
        return {"kind": "line", "a": _xy(_m(seg, "GetStartPoint2")), "b": _xy(_m(seg, "GetEndPoint2"))}
    if kind == SEG_ARC:
        c = _xy(_m(seg, "GetCenterPoint2"))
        a = _xy(_m(seg, "GetStartPoint2"))
        b = _xy(_m(seg, "GetEndPoint2"))
        r = math.hypot(a[0] - c[0], a[1] - c[1])
        circle = False
        try:
            circle = bool(_m(seg, "IsCircle"))
        except Exception:
            circle = abs(a[0] - b[0]) < 1e-9 and abs(a[1] - b[1]) < 1e-9
        if circle:
            return {"kind": "circle", "c": c, "r": round(r, 6)}
        ccw = True
        try:
            ccw = int(_m(seg, "GetRotationDir")) != -1      # 1 counterclockwise, -1 clockwise
        except Exception:
            pass
        return {"kind": "arc", "c": c, "a": a, "b": b, "ccw": ccw}
    return {"kind": "other", "type": int(kind)}


def profile_sketches(doc):
    """[(name, sketch)] of the part: its ProfileFeature sketches in tree order."""
    out = []
    feat = _m(doc, "FirstFeature")
    while feat is not None:
        try:
            if _m(feat, "GetTypeName2") in PROFILE_TYPES:
                out.append((feat.Name, _m(feat, "GetSpecificFeature2")))
        except Exception:
            pass
        feat = _m(feat, "GetNextFeature")
    return out


def read_sketch(name, sketch):
    segs = [s for s in (segment(x) for x in (_m(sketch, "GetSketchSegments") or ())) if s is not None]
    points = []
    try:
        for p in _m(sketch, "GetSketchPoints2") or ():
            points.append(_xy(p))
    except Exception:
        pass
    return {"sketch": name, "segments": segs, "points": points}


def read_doc(doc):
    """The profile sketch of the open document, as it is in its active configuration."""
    sketches = profile_sketches(doc)
    if not sketches:
        return {"error": "no sketch in the file"}
    for name, sk in sketches:
        got = read_sketch(name, sk)
        if any(s["kind"] in ("line", "arc", "circle") for s in got["segments"]):
            return got
    return {"error": "the sketch has no lines or arcs"}


def _methods(obj, *names):
    """Late-bound pywin32 objects try a method name as a property first (calling it with no
    arguments); flag the names as methods so each call goes to SolidWorks once, with its arguments."""
    flag = getattr(obj, "_FlagAsMethod", None)
    if flag is not None:
        try:
            flag(*names)
        except Exception:
            pass
    return obj


def configuration_names(sw, path):
    """The file's configuration names, asked of SolidWorks without opening the file."""
    _methods(sw, "GetConfigurationNames")
    names = sw.GetConfigurationNames(path)
    return [str(n) for n in (names or ()) if str(n)]


def _active(doc):
    try:
        return str(doc.ConfigurationManager.ActiveConfiguration.Name)
    except Exception:
        return None


def _show(doc, config):
    """Show a configuration of an open document: True when it is the active one afterwards."""
    if _active(doc) != config:
        try:
            _m(doc, "ShowConfiguration2", config)
        except Exception:
            pass
    if _active(doc) not in (None, config):
        return False
    try:
        _m(doc, "EditRebuild3")
    except Exception:
        pass
    return True


def _open(sw, path, config):
    """Open a part read-only and silent, straight in a configuration ("" = the one it was saved in)."""
    import pythoncom
    from win32com.client import VARIANT
    err = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    warn = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    doc = sw.OpenDoc6(path, DOC_PART, OPEN_SILENT | OPEN_READONLY, config or "", err, warn)
    return doc, err.value


def _close(sw, doc):
    try:
        sw.CloseDoc(_m(doc, "GetTitle"))         # read-only: closed without saving
    except Exception:
        pass


def read_file(sw, path, configs=None):
    """{config: data} for each configuration asked (None: the file as it opens, keyed None).

    r4: a file that is not open already is opened once per configuration, straight in that
    configuration (OpenDoc6's configuration argument), and closed again before the next one, so
    no configuration is ever switched in a read-only document. A file the user has open is read in
    place: each configuration shown, then back to the one it showed."""
    _methods(sw, "GetOpenDocumentByName", "OpenDoc6", "CloseDoc")
    configs = list(configs) if configs else [None]
    already = None
    try:
        already = sw.GetOpenDocumentByName(path)
    except Exception:
        already = None
    out = {}
    if already is not None:
        shown = _active(already)
        try:
            for config in configs:
                try:
                    if config is not None and not _show(already, config):
                        out[config] = {"error": "it has no configuration %s (it shows %s)" % (config, _active(already))}
                        continue
                    out[config] = read_doc(already)
                except Exception as exc:
                    out[config] = {"error": str(exc)}
        finally:
            if shown and configs != [None]:
                try:
                    _show(already, shown)          # the user's open file: back to the configuration it showed
                except Exception:
                    pass
        return out
    for config in configs:
        doc = None
        try:
            doc, err = _open(sw, path, config)
            if doc is None:
                out[config] = {"error": "The other CAD program could not open the file (error %s)" % err}
                continue
            if config is not None and not _show(doc, config):
                out[config] = {"error": "it has no configuration %s (it opened on %s)" % (config, _active(doc))}
                continue
            out[config] = read_doc(doc)
        except Exception as exc:
            out[config] = {"error": str(exc)}
        finally:
            if doc is not None:
                _close(sw, doc)
    return out


def read_profiles(sw, refs):
    """{ref: data}: each file opened once for all its configurations, in the order asked."""
    groups = {}
    for ref in refs:
        path, sep, config = ref.partition(SEP)
        groups.setdefault(path, []).append(config if sep else None)
    result = {}
    for path, configs in groups.items():
        try:
            got = read_file(sw, path, [c for c in configs if c is not None] or None)
        except Exception as exc:
            got = {c: {"error": str(exc)} for c in configs}
        for config in configs:
            data = got.get(config) or {"error": "The other CAD program gave nothing back"}
            result[path + SEP + config if config is not None else path] = data
    return result


def main(out, paths, mode=None):
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    started = False
    try:
        sw = win32com.client.GetActiveObject("SldWorks.Application")
    except Exception:
        sw = win32com.client.Dispatch("SldWorks.Application")
        started = True
    result = {"ok": True, "files": {}}
    try:
        if mode == "--configurations":
            for path in paths:
                try:
                    result["files"][path] = {"configurations": configuration_names(sw, path)}
                except Exception as exc:
                    result["files"][path] = {"error": str(exc)}
        else:
            result["files"] = read_profiles(sw, paths)
    finally:
        if started:
            try:
                sw.ExitApp()
            except Exception:
                pass
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f)


if __name__ == "__main__":
    ARGS = sys.argv[1:]
    MODE = ARGS.pop(0) if ARGS and ARGS[0] == "--configurations" else None
    try:
        main(ARGS[0], ARGS[1:], MODE)
    except Exception as exc:
        with open(ARGS[0], "w", encoding="utf-8") as f:
            json.dump({"ok": False, "error": str(exc)}, f)

# SPDX-License-Identifier: LGPL-2.1-or-later
"""What FreeWorks changes in FreeCAD's own Python code, and what happens to that when FreeCAD is updated.

A few of FreeCAD's Python functions are wrapped or replaced by FreeWorks (TABLE below). Each was written for the
function as it is in the FreeCAD versions we tested. Before one goes on, fits() compares FreeCAD's function, as it stands
in FreeCAD's own file, with the one it was written for:

- the same: it goes on, as always.
- FreeCAD changed it, and ours stands in for FreeCAD's (ASIDE): ours stays off and FreeCAD's new one is used.
- FreeCAD changed it, and ours runs FreeCAD's and adds to it (KEEP): FreeCAD's new one is used either way, so ours stays on
  as long as the function is still called the same way. That a function was changed does not say that the fault behind it is
  gone, and most of these keep mates or exported shapes right. Called another way, or gone: ours stays off.

Whatever is off, or on over a changed function, is said once for each FreeCAD version in the Report view, and always in
Help > About. FreeCAD's file is read, not the function in memory, so another add-on that wraps the same function is not
taken for an update of FreeCAD. Comments, texts that only describe, line ends and layout do not count as a change.

This says nothing about FreeCAD's compiled part: its code can't be compared from here. fcprobe.py tries that out.
Mod/FreeWorks StepAsideForFreeCADUpdates (default on); off = everything goes on whatever FreeCAD changed.

TABLE is written by the tool in the package's extra folder (make_table.py FREECAD_FOLDER), after a FreeCAD version has been
tested. A function may have several known states, one for each tested version. Name only functions that are replaced or called
from here: FreeCAD 27.1 gives exportIFC.getRepresentation one more argument, which is nothing to ours."""
import ast
import hashlib
import importlib
import sys

import FreeCAD as App

TESTED = ("26.3.0",)
# What is known not to be safe on a FreeCAD newer than those: {"27.1": ("a short sentence for people.",)}. The start and
# Help > About name it (fcnew.py). Take a line out when it is cured, all of a version when that stands in TESTED.
KNOWN = {}
WAS_TESTED = "This version was tested with FreeCAD"
ASIDE, KEEP = "aside", "keep"

# what it is (for people): (what happens when FreeCAD changed it, {module: {function or class: (known states)}})
TABLE = {
    "Quick drawing of mate markers": (ASIDE, {
        "SoSwitchMarker": {
            "SoSwitchMarker": ("6fbb9d3d9e5a:1bad3eaa08fa",),
        },
    }),
    "Quick marks on mate rows": (ASIDE, {
        "JointObject": {
            "ViewProviderJoint.getOverlayIcons": ("d516e69afc18:a1ae0d4ffc78",),
        },
    }),
    "FreeCAD's joint buttons open the Mate page": (ASIDE, {
        "CommandCreateJoint": {
            "activateJoint": ("137e18764ec3:2e2aa0ac4512",),
        },
        "JointObject": {
            "JointTypes": ("f346ed055e3d:8ece895c9b32",),
        },
    }),
    "FreeCAD's joint panel leaves the parts solid": (ASIDE, {
        "JointObject": {
            "TaskAssemblyCreateJoint.updateIsolation": ("816d764a75cc:a1ae0d4ffc78",),
        },
    }),
    "Double-click on a mate opens the Mate page": (KEEP, {
        "JointObject": {
            "ViewProviderJoint.doubleClicked": ("401335eb5a10:c2af200aad4f",),
            "ViewProviderJoint.editJoint": ("4bfdea44d489:c2af200aad4f",),
            "ViewProviderJoint.setupContextMenu": ("f4db80468f21:a81cb549cf5d",),
        },
    }),
    "Double-click on an exploded view opens its page": (KEEP, {
        "CommandCreateView": {
            "ViewProviderExplodedView.doubleClicked": ("f5c9be208054:c2af200aad4f",),
        },
    }),
    "Mates find a lost face again": (KEEP, {
        "JointObject": {
            "Joint.onChanged": ("00c2fd836605:ff698ab8848f",),
        },
    }),
    "Mates wait for a cut to be finished": (KEEP, {
        "JointObject": {
            "Joint.onChanged": ("00c2fd836605:ff698ab8848f",),
        },
    }),
    "Round faces in IFC files": (KEEP, {
        "importers.exportIFC": {
            "createCurve": ("845e735ee5e3:5e42cc92ddbb",),
            "createCurveWithArcs": ("7da0724f263a:5e42cc92ddbb",),
        },
        "importers.exportIFCHelper": {
            "ContextCreator.createGeometricRepresentationContext": ("587a056c7c45:a1ae0d4ffc78",),
        },
        "importers.importDAE": {
            "triangulate": ("c64572adb463:1c717b723e6c",),
        },
    }),
    "Study results with two equal steps": (KEEP, {
        "feminout.importCcxFrdResults": {
            "setupPipeline": ("7f61aba2184a:2d2d4f59336e",),
        },
    }),
    "Mesh controls of a study": (KEEP, {
        "femmesh.gmshtools": {
            "GmshTools.write_geo": ("7517fc4ea7e6:a1ae0d4ffc78",),
        },
    }),
    "Fixtures of a study on several bodies": (KEEP, {
        "femmesh.meshsetsgetter": {
            "MeshSetsGetter.get_constraints_fixed_nodes": ("7fa184a28c95:a1ae0d4ffc78",),
            "MeshSetsGetter.get_constraints_displacement_nodes": ("8f52e23e873d:a1ae0d4ffc78",),
        },
    }),
    "Contact and bonded sets of a study": (KEEP, {
        "femmesh.meshsetsgetter": {
            "MeshSetsGetter.get_constraints_contact_faces": ("18fd2c1f7b12:a1ae0d4ffc78",),
            "MeshSetsGetter.get_constraints_tie_faces": ("752a66f9689e:a1ae0d4ffc78",),
        },
    }),
    "Connectors, supports and drop tests of a study": (KEEP, {
        "femtools.ccxtools": {
            "FemToolsCcx.write_inp_file": ("d35726ec9935:a1ae0d4ffc78",),
            "FemToolsCcx.check_prerequisites": ("245b5fc3ed28:a1ae0d4ffc78",),
        },
    }),
}
FILES = {          # sha256 of FreeCAD's whole files as tested: these need no closer look
    "JointObject": ("e430ef406257cb78070a3ad700281a6da71c76cf6813222a9a0e29581196df41",),
    "CommandCreateJoint": ("0e03efb74897df1dcb4ed382196570c4f445139c135925332a6d9c8cc2e489a7",),
    "CommandCreateView": ("8aa3225a9ba4ce0d44f6966830a09cdac303890a2cd331e93319f58b5760a1cd",),
    "SoSwitchMarker": ("4dfab301bc11ff772449544327e3299bb1e8765706ce71a45a44aa63ee641460",),
    "femtools.ccxtools": ("1fcd7126a20e0458f20d54427f260bf9256930f2e3d6753f7d59cdd7326a2bb8",),
    "femmesh.gmshtools": ("b9b774afd6e461e5b9bfd87255f06553a3edd90f534281607ccbb6a7e5649a5e",),
    "femmesh.meshsetsgetter": ("701e1ec5c48255197c56d95fd28985933f78edc0328c8ff9c793e0dd71ca5846",),
    "feminout.importCcxFrdResults": ("5046d55be9e47b67671db464b9148daa63431ecbd23ce4112d8fe70dbe7e81e0",),
    "importers.exportIFC": ("18ad556cebd0f9e7efd2778fe63538ae0d987d365b509e995c59187f19ac9e41",),
    "importers.exportIFCHelper": ("b12a23e9e8edde1ef93882653039ff2e85725ba6d8ee76fbf0c68dee248bf147",),
    "importers.importDAE": ("52bb9adbd7052ea207d8cef638c99f19bc676e67765c5f234708f66098e89a26",),
}

_answers = {}       # name -> (goes on, "" or what is different)
_parsed = {}
_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


# ---- one function's state ------------------------------------------------------------------------

def _plain(node):
    """The code of a syntax tree as text that is the same in every Python version, without the describing texts."""
    if isinstance(node, ast.AST):
        parts = []
        for name in node._fields:
            value = getattr(node, name, None)
            if value is None or value == [] or name in ("ctx", "kind", "type_comment", "type_params"):
                continue
            if name == "body" and isinstance(value, list) and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                first = value[0]
                if isinstance(first, ast.Expr) and isinstance(getattr(first.value, "value", None), str):
                    value = value[1:]
            parts.append("%s=%s" % (name, _plain(value)))
        return "%s(%s)" % (type(node).__name__, ",".join(parts))
    if isinstance(node, list):
        return "[%s]" % ",".join(_plain(x) for x in node)
    return repr(node)


def _find(tree, name):
    node = tree
    for part in name.split("."):
        found = None
        for x in node.body:         # the last one of a name counts, as in Python
            if getattr(x, "name", None) == part or isinstance(x, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == part for t in x.targets):
                found = x
        if found is None:
            return None
        node = found
    return node


def state(tree, name):
    """"code:call" of a function, class or list in a parsed file: call is how it is called. "" = it is not there."""
    node = _find(tree, name)
    if node is None:
        return ""
    call = _plain(node.args) if hasattr(node, "args") else type(node).__name__
    return ":".join(hashlib.sha256(x.encode("utf-8", "replace")).hexdigest()[:12] for x in (_plain(node), call))


def _source(module):
    """The text of a module's own file, or None where there is only compiled code."""
    found = sys.modules.get(module) or importlib.import_module(module)
    path = getattr(found, "__file__", None) or ""
    if not path.endswith(".py"):
        return None
    with open(path, "rb") as f:
        return f.read().replace(b"\r\n", b"\n")


def _look(module, names):
    """{name: state now} of the names that are not as tested. {} = all as tested."""
    data = _source(module)
    if data is None:
        _fw_log("fcupdate:" + module, "no source, taken as tested")
        return {}
    digest = hashlib.sha256(data).hexdigest()
    if digest in FILES.get(module, ()):
        return {}
    if _parsed.get(module, (None,))[0] != digest:
        _parsed[module] = (digest, ast.parse(data))
    tree = _parsed[module][1]
    now = {name: state(tree, name) for name in names}
    return {name: s for name, s in now.items() if s not in names[name]}


# ---- the question every change of ours asks first ------------------------------------------------

def _on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("StepAsideForFreeCADUpdates", True)


def fits(what):
    """True when the change of ours named what may go on."""
    if what in _answers:
        return _answers[what][0]
    if [int(x) for x in App.Version()[:2]] < [26, 3]:
        return True         # FreeCAD 1.1: these all ran there before there was this check
    try:
        action, modules = TABLE[what]
        changed, away = [], False
        for module, names in modules.items():
            for name, now in _look(module, names).items():
                changed.append(name)
                if action == ASIDE or now.partition(":")[2] not in [s.partition(":")[2] for s in names[name]]:
                    away = True
        answer = (not away or not _on(), ", ".join(changed))
    except Exception as error:      # it can't be told: as before there was this check
        _fw_log("fcupdate:" + what, error)
        answer = (True, "")
    _answers[what] = answer
    if answer[1]:
        _say_later()
    return answer[0]


def missing(*names):
    """Those of names that are off because FreeCAD changed what they need: for work that would go wrong without them."""
    return [name for name in names if not fits(name)]


def stop_if_changed(what, error):
    """An error of ours in a function FreeCAD has changed: ours doesn't fit it any more, and the work must not go on to a
    result that is wrong. On a FreeCAD we tested nothing happens here: the caller logs the error, as always."""
    if _answers.get(what, (True, ""))[1]:
        raise RuntimeError("%s doesn't work with FreeCAD %s, which has changed %s (%s). Look for an update of this add-on." % (
            what, freecad_version(), _answers[what][1], error)) from error


# ---- telling ---------------------------------------------------------------------------------------

def freecad_version():
    return ".".join(str(x) for x in App.Version()[:3])


def _lines():
    off = sorted(k for k, (on, changed) in _answers.items() if changed and not on)
    kept = sorted(k for k, (on, changed) in _answers.items() if changed and on)
    out = []
    if freecad_version() not in TESTED:
        out.append(WAS_TESTED + " %s. You have FreeCAD %s." % (" and ".join(TESTED), freecad_version()))
    if off:
        out.append("FreeCAD has changed these parts itself, so FreeCAD's own are used: %s." % "; ".join(off))
    if kept:
        out.append("FreeCAD has changed what these build on. They still fit and stay on: %s." % "; ".join(kept))
    return out


def report():
    """The lines for Help > About. [] on a FreeCAD version we tested."""
    try:
        from . import fcprobe
        return _lines() + fcprobe.report()
    except Exception as error:
        _fw_log("fcupdate:report", error)
        return []


_waiting = []


def _say_later():
    """One note in the Report view, once for each FreeCAD version and each new answer, after all have asked."""
    if not getattr(App, "GuiUp", False) or _waiting:
        return
    try:
        from PySide import QtCore
        _waiting.append(True)
        QtCore.QTimer.singleShot(5000, _say)
    except Exception as error:
        _fw_log("fcupdate:later", error)


def _say():
    del _waiting[:]
    try:
        group = App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")
        text = " ".join(_lines())
        mark = hashlib.sha256((freecad_version() + text).encode("utf-8")).hexdigest()[:16]
        told = group.GetString("FreeCADUpdateTold", "").split()
        if text and mark not in told:
            App.Console.PrintMessage("FreeCAD update: %s\n" % text)
            group.SetString("FreeCADUpdateTold", " ".join((told + [mark])[-20:]))
    except Exception as error:
        _fw_log("fcupdate:say", error)

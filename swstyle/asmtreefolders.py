# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: an assembly's Sensors and Annotations folders hold the assembly's sensors and 3D annotations, as a
part's do. A sensor added in the assembly (Sensors > Add Sensor; Mass Properties, Interference Detection, Proximity
...) is a row under Sensors (its warning mark there and on the folder when it alerts; double-click or Edit Sensor
opens it); the assembly's notes, balloons, surface finish and weld symbols sit under Annotations, by annotation view
(Notes Area, *Front, ... Unassigned Items) as in a part. Each folder's tooltip counts what is in it.

Before this asmui laid out the three folders empty: the sensors and the Annotations group are rows of the document,
not of the assembly object, and only the assembly's rows were taken, so an assembly's sensors and annotations had no
row anywhere in the tree.

Off by default until the PC check passes: Preferences parameter "AssemblySensorFolders" (Mod/FreeWorks/Assembly) =
True. install() (asmui calls it when it loads) wraps asmui.assembly_layout; fmtree is not changed (its own
_mirror / _fw_annotation_views lay the rows out, as for a part).
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Assembly"
PARAM = "AssemblySensorFolders"

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


def folder(part, name):
    """The virtual folder row name (History, Sensors, Annotations) under the assembly's top row."""
    for n in getattr(part, "children", []) or []:
        if getattr(n, "src", None) is None and getattr(n, "obj", None) is None and getattr(n, "text", None) == name:
            return n
    return None


def doc_rows(model, doc, plain):
    """[(index, object)] of the document's own top rows (not the assembly's)."""
    from PySide import QtCore
    from . import fmtree
    src = model.src
    tops = [src.index(r, 0, QtCore.QModelIndex()) for r in range(src.rowCount(QtCore.QModelIndex()))]
    doc_index = next((i for i in tops if plain(i.data(0)) == doc.Label), None)
    if doc_index is None:
        return []
    return [(i, fmtree._object(doc, plain(i.data(0)))) for i in model._children(doc_index)]


def fill(model, doc, plain):
    """The assembly's Sensors and Annotations folders filled. Returns (sensors, annotation groups) laid out."""
    from . import fmtree
    part = getattr(model, "part", None)
    if part is None:
        return 0, 0
    sensors, annots = folder(part, "Sensors"), folder(part, "Annotations")
    if sensors is None and annots is None:
        return 0, 0
    have = set()

    def seen(n):
        o = getattr(n, "obj", None)
        if o is not None:
            have.add(o.Name)
        for c in getattr(n, "children", []) or []:
            seen(c)
    seen(part)
    ns = na = 0
    for i, o in doc_rows(model, doc, plain):
        if o is None or o.Name in have:
            continue
        if sensors is not None and fmtree._is_sensor(o):
            model._mirror(sensors, i, doc)
            ns += 1
        elif annots is not None and fmtree._is_annotation_folder(o):
            lay = getattr(model, "_fw_annotation_views", None)
            if lay is not None:
                lay(annots, i, doc)
            else:
                for c in model._children(i):
                    model._mirror(annots, c, doc)
            na += 1
    tips = dict((v[0], v[2]) for v in fmtree.VIRTUAL)
    if sensors is not None:
        n = len(sensors.children)
        sensors.tip = ("%d sensor(s)" % n) if n else "Sensors watch a value of the assembly (right-click: Add Sensor)"
    if annots is not None:
        n = sum(len(c.children) if c.src is None else 1 for c in annots.children)
        annots.tip = ("%d annotation(s)" % n) if n else tips.get("Annotations", "")
    return ns, na


def install(AU):
    layout0 = AU.assembly_layout
    if getattr(layout0, "_fw_sensor_folders", False):
        return

    def assembly_layout(model, doc, _layout0=layout0):
        done = _layout0(model, doc)
        if done and enabled():
            try:
                fill(model, doc, AU.plain)
            except Exception as error:
                _fw_log("asmtreefolders fill", error)
        return done
    assembly_layout._fw_sensor_folders = True
    if getattr(layout0, "_fw_treeorder", False):
        assembly_layout._fw_treeorder = True
    AU.assembly_layout = assembly_layout

# SPDX-License-Identifier: LGPL-2.1-or-later
"""Called from InitGui.py while FreeCAD starts, before its window is shown."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore

from . import icons, paths

Qt = QtCore.Qt
_poll = None


class ToggleCommand:
    def GetResources(self):
        return {
            "MenuText": "Feature-based interface",
            "ToolTip": "Switch between the feature-based interface and the classic FreeCAD interface",
        }

    def Activated(self):
        from . import shell
        shell.toggle()

    def IsActive(self):
        return True


class Manipulator:
    """Menu entries in every workbench: the toggle under Edit > Preferences, Automatic Relations
    near the top of Tools, where SolidWorks has Tools > Sketch Settings > Automatic Relations, the
    view keys' commands and Zoom About Screen Center in the View menu."""

    def modifyMenuBar(self):
        have = set(Gui.listCommands())
        # "insert" with "after" does nothing when the anchor ends its menu; "append" puts it after
        items = [{"append": "SWStyle_Toggle", "menuItem": "Std_DlgPreferences"}]
        # SolidWorks' New box (Ctrl+N) and Options box (the gear); FreeCAD's own stay beside them
        if "SWStyle_NewDocument" in have:
            items.append({"insert": "SWStyle_NewDocument", "menuItem": "Std_New"})
        # SolidWorks' Open and Save As boxes (saveas.py) take the place of FreeCAD's in the File menu
        for ours, theirs in (("SWStyle_Open", "Std_Open"), ("SWStyle_SaveAs", "Std_SaveAs"),
                            ("SWStyle_Export", "Std_Export")):
            if ours in have:
                items += [{"insert": ours, "menuItem": theirs}, {"remove": theirs}]
        if "SWStyle_Options" in have:
            items.append({"insert": "SWStyle_Options", "menuItem": "Std_DlgPreferences"})
        # Std_Measure is in FreeCAD 1.1's Tools menu in every build; the Addon Manager is not.
        # Automatic Relations, Detach Segment on Drag, Override Dims on Drag/Move and No Solve Move are SolidWorks' Tools > Sketch Settings toggles
        tools = [name for name in ("SWStyle_AutomaticRelations", "SWStyle_DetachSegmentOnDrag", "SWStyle_OverrideDimsOnDrag",
                                   "SWStyle_NoSolveMove", "SWStyle_ShortcutBar", "SWStyle_MouseGestures") if name in have]
        items += [{"insert": name, "menuItem": "Std_Measure"} for name in tools]
        if "SWStyle_FeaturePaint" in have and "Std_ClarifySelection" in have:
            # SolidWorks: right after Measure, which FreeCAD 1.1 follows with Clarify Selection
            items.append({"insert": "SWStyle_FeaturePaint", "menuItem": "Std_ClarifySelection"})
        if "SWStyle_Compare" in have and "Std_ClarifySelection" in have:
            # SolidWorks: Tools > Compare, next to Feature Paint
            items.append({"insert": "SWStyle_Compare", "menuItem": "Std_ClarifySelection"})
        if "SWStyle_FindModify" in have and "Std_ClarifySelection" in have:
            items.append({"insert": "SWStyle_FindModify", "menuItem": "Std_ClarifySelection"})
        try:
            from . import sketchtoolsmenu
            items += sketchtoolsmenu.menu_items(set(Gui.listCommands()))
        except Exception as error:
            App.Console.PrintLog("FreeCAD: no Sketch Tools menu (%s)\n" % error)
        try:
            from . import blocksmenu
            items += blocksmenu.menu_items(have)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: no Blocks menu (%s)\n" % error)
        if tools:
            items.append({"insert": "Separator", "menuItem": "Std_Measure"})
        try:
            from . import keys
            items += keys.menu_items(have)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: no key commands in menus (%s)\n" % error)
        try:
            from . import swkeys
            items += swkeys.menu_items(have)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: no key commands in menus (%s)\n" % error)
        try:
            from . import wheelzoom
            items += wheelzoom.menu_items(have)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: no zoom switch in the View menu (%s)\n" % error)
        try:
            from . import sectionview
            items += sectionview.menu_items(set(Gui.listCommands()))
        except Exception as error:
            App.Console.PrintLog("FreeCAD: no Section View in the View menu (%s)\n" % error)
        # SolidWorks' View > Display ends with the three tangent edge choices (FreeCAD's Draw style
        # stands for Display), View > Modify has Rotate About Scene Floor and Turn Camera beside Zoom About Screen Center
        have = set(Gui.listCommands())
        tangent = [name for name in ("SWStyle_TangentEdgesRemoved", "SWStyle_TangentEdgesPhantom",
                                     "SWStyle_TangentEdgesVisible") if name in have]
        items += [{"insert": name, "menuItem": "Std_DrawStyle", "after": ""} for name in tangent]
        if "SWStyle_RotateAboutSceneFloor" in have and "SWStyle_ZoomAboutScreenCenter" in have:
            items.append({"insert": "SWStyle_RotateAboutSceneFloor", "menuItem": "SWStyle_ZoomAboutScreenCenter",
                          "after": ""})
        if "SWStyle_TurnCamera" in have and "SWStyle_ZoomAboutScreenCenter" in have:
            items.append({"insert": "SWStyle_TurnCamera", "menuItem": "SWStyle_ZoomAboutScreenCenter", "after": ""})
        # viewmenu.py sorts these into View > Lights and Cameras
        if "SWStyle_ZoomAboutScreenCenter" in have:
            items += [{"insert": name, "menuItem": "SWStyle_ZoomAboutScreenCenter", "after": ""}
                      for name in ("SWStyle_CameraView", "SWStyle_AddCamera", "SWStyle_GoToMarkupView",
                                   "SWStyle_ModelBreakView", "SWStyle_ToggleModelBreak", "SWStyle_ChangeDisplayStates",
                                   "SWStyle_AddDisplayState", "SWStyle_AddWalkThrough", "SWStyle_Cartoon",
                                   "SWStyle_DraftQualityHLR", "SWStyle_PlayWalkThrough") if name in have]
        # SolidWorks' View > Modify > Orientation and Set Current View As (keys.py's submenus)
        if "SWStyle_OrientationMenu" in have and "SWStyle_StandardFront" in have:
            items.append({"insert": "SWStyle_OrientationMenu", "menuItem": "SWStyle_RotateAboutSceneFloor", "after": ""})
            items.append({"insert": "SWStyle_SetCurrentViewAsMenu", "menuItem": "SWStyle_OrientationMenu", "after": ""})
        return items


# FreeCAD 1.1 keeps no reference to a manipulator: an unreferenced one is dropped with its entries.
_manipulator = None


_cover = {"widget": None, "filter": None, "covered": 0.0, "built": 0.0, "uncovered": 0.0}
COVER_MS = 250          # after the shell is built: its own placing passes (0 and 200 ms) are done by then
COVER_LIMIT_MS = 20000  # never longer than this, whatever happens at start-up


class _CoverFilter(QtCore.QObject):
    """Keeps the cover over the whole window and over anything FreeCAD adds while it starts."""

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        w = _cover["widget"]
        if w is None:
            return False
        try:
            t = event.type()
            if t == QtCore.QEvent.Resize:
                w.setGeometry(obj.rect())
            elif t == QtCore.QEvent.ChildAdded:
                QtCore.QTimer.singleShot(0, _raise_cover)
        except Exception as _fw_err:
            _fw_log("startup.py:cover-filter", _fw_err)
        return False


def _raise_cover():
    w = _cover["widget"]
    if w is not None:
        try:
            w.raise_()
        except Exception as _fw_err:
            _fw_log("startup.py:cover-raise", _fw_err)


def _cover_start(mw):
    """hudbelow-1122: a cold start showed stock FreeCAD's toolbars and panes for a moment before the
    add-on's window was built over them. A plain panel in the theme's chrome colour covers the main
    window from its first paint until the add-on's window is in place (or COVER_LIMIT_MS at most).
    Option: CoverStart in the add-on's settings (paths.params, default True)."""
    import time
    from PySide import QtGui, QtWidgets
    from . import style
    w = QtWidgets.QWidget(mw)
    w.setObjectName("FW_StartCover")
    w.setAutoFillBackground(True)
    pal = w.palette()
    pal.setColor(QtGui.QPalette.Window, QtGui.QColor(style.tokens()["pane"]))
    w.setPalette(pal)
    w.setGeometry(mw.rect())
    w.show()
    w.raise_()
    # coverfix-1127: the panel alone did not hide the stock window (screen frames on the PC: FreeCAD's own menus,
    # toolbars and Model pane showed for about 1 s with the panel on top in Qt's stack; the 3D view's GL surface
    # takes the window's composition). The whole window stays fully see-through until the add-on's window is in place.
    try:
        mw.setWindowOpacity(0.0)
        _cover["opacity"] = True
    except Exception as _fw_err:
        _show_window()          # coverfix-1127-v2: never left see-through
        _fw_log("startup.py:cover-opacity", _fw_err)
    f = _CoverFilter(mw)
    mw.installEventFilter(f)
    _cover.update(widget=w, filter=f, covered=time.time())
    QtCore.QTimer.singleShot(COVER_LIMIT_MS, _uncover)


def _show_window():
    """coverfix-1127-v2: the main window fully shown, whatever state the cover is in."""
    try:
        mw = Gui.getMainWindow()
        if mw is not None:
            mw.setWindowOpacity(1.0)
    except Exception as _fw_err:
        _fw_log("startup.py:show-window", _fw_err)


def _uncover():
    import time
    _show_window()      # coverfix-1127-v2: unconditional, also when the cover is already gone (the 20 s fallback)
    w, f = _cover["widget"], _cover["filter"]
    _cover["widget"] = _cover["filter"] = None
    if w is None:
        return
    _cover["uncovered"] = time.time()
    if _cover.pop("opacity", False):        # coverfix-1127: the window shows again, all at once
        try:
            mw = w.parentWidget()
            if mw is not None:
                mw.setWindowOpacity(1.0)
        except Exception as _fw_err:
            _fw_log("startup.py:uncover-opacity", _fw_err)
    try:
        mw = w.parentWidget()
        if mw is not None and f is not None:
            mw.removeEventFilter(f)
        w.hide()
        w.deleteLater()
        if f is not None:
            f.deleteLater()
    except Exception as _fw_err:
        _fw_log("startup.py:uncover", _fw_err)


def _start_when_ready():
    global _poll
    mw = Gui.getMainWindow()
    try:
        active = Gui.activeWorkbench() is not None
    except Exception:
        active = False
    if mw is None or not mw.isVisible() or not active:
        return
    _poll.stop()
    _poll = None
    try:
        # extapps/64: the add-on's application filters, held while FreeCAD started and while the shell below is built,
        # are installed once this start-up step is over (in the order they were asked for)
        from . import safeguards as _safeguards
        QtCore.QTimer.singleShot(0, _safeguards.release)
    except Exception as _fw_err:
        _fw_log("startup.py:release", _fw_err)
    from . import shell
    try:
        shell.set_enabled(True)
    except Exception:
        import traceback
        App.Console.PrintError("FreeCAD could not start:\n%s\n" % traceback.format_exc())
        try:
            shell.set_enabled(False)
        except Exception as _fw_err:
            _fw_log("startup.py:152", _fw_err)
        paths.params().SetBool("Enabled", True)
    finally:
        if _cover["widget"] is not None:
            import time
            _cover["built"] = time.time()
            QtCore.QTimer.singleShot(COVER_MS, _uncover_when_placed)


COVER_PLACED_LIMIT = 6.0     # coverfix-1127: s after the shell is built at most, then uncovered anyway


def _uncover_when_placed():
    """coverfix-1127: uncovered once the add-on's title row is on screen (the PC showed a bare 3D view for a
    moment when the cover went a fixed 250 ms after the build), then COVER_MS more for its placing passes."""
    import time
    if _cover["widget"] is None:
        return
    placed = False
    try:
        from . import shell
        s = getattr(shell, "_shell", None)
        top = getattr(s, "topbar", None) if s is not None else None
        placed = top is not None and top.isVisible() and top.width() > 0
        if s is None or not getattr(s, "enabled", True):
            placed = True        # the look is off or failed: nothing to wait for
    except Exception as _fw_err:
        _fw_log("startup.py:uncover-placed", _fw_err)
        placed = True
    if placed or time.time() - _cover.get("built", 0.0) > COVER_PLACED_LIMIT:
        QtCore.QTimer.singleShot(COVER_MS, _uncover)
    else:
        QtCore.QTimer.singleShot(50, _uncover_when_placed)


REQUEST_FILE = "swstyle-theme.request"


def theme_request():
    """A theme asked for from outside FreeCAD (a file with Light, Dark or AMOLED in FreeCAD's user
    data folder, written while FreeCAD runs or is closed): stored as the theme at the next start,
    the theme's own viewport, and the file removed. FreeCAD rewrites user.cfg when it closes, so
    the setting itself cannot be edited from outside while it runs."""
    import os
    from . import style
    path = os.path.join(App.getUserAppDataDir(), REQUEST_FILE)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            name = f.read().strip()
        os.remove(path)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: theme request not read: %s\n" % error)
        return None
    match = [t for t in style.THEMES if t.lower() == name.lower()]
    if not match:
        App.Console.PrintWarning("FreeCAD: unknown theme requested: %r\n" % name)
        return None
    store = paths.params()
    store.SetString(style.THEME_SETTING, match[0])
    store.SetInt(style.SCENE_SETTING, -1)
    App.Console.PrintLog("FreeCAD: theme %s requested from outside\n" % match[0])
    return match[0]


FEM_WARM_TYPES = ("Fem::FemMeshObject", "Fem::FemMeshObjectPython", "Fem::FemMeshShapeObject",
                  "Fem::FemMeshShapeBaseObjectPython", "Fem::FemMeshShapeNetgenObject")


def _warm_fem_first():
    """femwarm-1127: one of each FEM mesh object (with its view provider) made and dropped before anything of the
    add-on starts. Once the add-on is up, FreeCAD 1.1 refuses every FEM mesh object for the rest of the session
    ("Cannot add static property"): New Study, Fatigue and Drop Test made studies with no mesh (PC modal132,
    simtypes132, walk132). addintabs.warm_fem_meshes ran too late for that (after the event loop started) and in a
    hidden document, which makes no view provider. A mesh object made this early keeps it working all session."""
    doc = None
    try:
        doc = App.newDocument("FwWarmFem", "FwWarmFem", False, True)       # visible (view providers), temporary
        for t in FEM_WARM_TYPES:
            try:
                o = doc.addObject(t, "Warm")
                doc.removeObject(o.Name)
            except Exception as _fw_err:
                _fw_log("startup.py:femwarm %s" % t, _fw_err)
    except Exception as _fw_err:
        _fw_log("startup.py:femwarm", _fw_err)
    finally:
        if doc is not None:
            try:
                App.closeDocument(doc.Name)
            except Exception as _fw_err:
                _fw_log("startup.py:femwarm close", _fw_err)


def init():
    global _poll, _manipulator
    _warm_fem_first()       # femwarm-1127: before anything else of the add-on
    try:
        from . import fcnames
        fcnames.install()       # once more: now FreeCAD's window side is there too
    except Exception as error:
        _fw_log("startup.py:fcnames", error)
    try:
        # fc263-grid: FreeCAD 26.3 shows the sketch grid (and the axes with it) in a new sketch by default;
        # 1.1 does not. Keep the old default unless the user has chosen one (a key that is set stays).
        _sk = App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General")
        if "ShowGrid" not in _sk.GetBools():
            _sk.SetBool("ShowGrid", False)
    except Exception as error:
        _fw_log("startup.py:fc263-grid", error)
    try:
        # first: observers and Python-owned Qt objects go before FreeCAD shuts down (exit crashes, review 1119)
        from . import teardown
        teardown.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: teardown guard: %s\n" % error)
    try:
        # recover89: the documents to recover go to the Task Pane's Document Recovery tab (SolidWorks), so FreeCAD's
        # own recovery box, shown before the window is up, does not list them
        from . import recovery
        recovery.hold_for_task_pane()
    except Exception as _fw_err:
        _fw_log("startup.py:recovery", _fw_err)
    try:
        # extapps/64: FreeCADGui.getMainWindow() leaks a connection per call in FreeCAD 1.1.4 (mainwin.py)
        from . import mainwin
        mainwin.install()
    except Exception as _fw_err:
        _fw_log("startup.py:mainwin", _fw_err)
    try:
        # infoleak r2: FreeCAD.listDocuments() leaks a string per open document per call (doclist.py)
        from . import doclist
        doclist.install()
    except Exception as _fw_err:
        _fw_log("startup.py:doclist", _fw_err)
    try:
        # FreeCAD 26.3 calls a closed assembly at a workbench change and ends (asmleftcall.py): before any file opens
        from . import asmleftcall
        asmleftcall.install()
    except Exception as _fw_err:
        _fw_log("startup.py:asmleftcall", _fw_err)
    try:
        # a FreeCAD build we have not tested: are the faults we work around still there? (fcprobe.py; nothing on one we tested)
        from . import fcprobe
        fcprobe.install()
    except Exception as _fw_err:
        _fw_log("startup.py:fcprobe", _fw_err)
    try:
        # iconleak r1: Gui.getIcon leaks a little per call, and 47 kB per unknown name on 26.3 (cmdinfo.py)
        from . import cmdinfo
        cmdinfo.install_icons()
    except Exception as _fw_err:
        _fw_log("startup.py:iconcache", _fw_err)
    try:
        # FreeCAD's own settings as they were before FreeWorks, so a removed or disabled add-on
        # leaves stock FreeCAD as it was (toolbars showing again at every close)
        from . import stockrestore
        stockrestore.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: stock settings baseline: %s\n" % error)
    try:
        # every FreeWorks event filter skips a deleted widget (a crash after a part or drawing closed)
        from . import safeguards
        safeguards.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: event filter guard: %s\n" % error)
    try:
        # one document observer for the property changes the others ask for (each change was 38 Python calls)
        from . import obshub
        obshub.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: observer hub: %s\n" % error)
    try:
        # the pollers rest while nothing happens (extapps/58): installed before any of them starts
        from . import ticks
        ticks.install_hook()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: idle rest: %s\n" % error)
    try:
        # settings saved under the add-on's old name (SolidWorksStyle) are copied over once
        from . import migrate
        migrate.run()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: old settings not copied: %s\n" % error)
    try:
        # a FreeCAD newer than the newest one we tested: said once, in a window that holds nothing up
        from . import fcnew
        fcnew.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: newer version: %s\n" % error)
    try:
        # documents saved before the name left the interface: property group and tooltip say FreeCAD
        from . import fwnames
        fwnames.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: property names: %s\n" % error)
    try:
        # freshdark-1121: stock FreeCAD's navigation indicator names the style with another company's name
        from . import navlabel
        navlabel.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: navigation label: %s\n" % error)
    try:
        # message boxes draw the add-on's own pictures instead of the Windows stock ones
        from . import msgicons
        msgicons.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: message box pictures: %s\n" % error)
    try:
        # every dialog fits its screen with its buttons on it (1080p at 200 %, 1366 x 768): fh246
        from . import screenfit
        screenfit.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: screen fit: %s\n" % error)
    try:
        # a sketch dimension called W or H keeps its formula when the file is opened again
        from . import formulanames
        formulanames.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: dimension names: %s\n" % error)
    params = paths.params()
    Gui.addCommand("SWStyle_Toggle", ToggleCommand())
    try:
        # Multibody parts: Solid Bodies folder, Merge result, Delete/Keep, Move/Copy, Combine, Mirror Body
        from . import multibody
        multibody.install()
        from . import memtrim             # extapps/63: shape caches let go of a part when it closes
        memtrim.install()
        from . import keptshapes          # an assembly with a failed mate is measured and written as it is now
        keptshapes.install()
        from . import deepshapes          # a shape in hundreds of layers closes FreeCAD
        deepshapes.install()
        try:
            from . import gcmain          # Python's collector stays on the main thread while a worker thread runs
            gcmain.install()
        except Exception as _fw_err:
            _fw_log("startup.py:gcmain", _fw_err)
        try:
            from . import gcquiet         # speed-gc: Python's full collection runs while the user is idle
            gcquiet.install()
        except Exception as _fw_err:
            _fw_log("startup.py:gcquiet", _fw_err)
        try:
            from . import winreap         # winreap-1127: a closed window a newer one replaced is freed
            winreap.install()
        except Exception as _wr_err:
            App.Console.PrintLog("FreeCAD: winreap not added: %s\n" % _wr_err)
        from . import surfacebodies       # the Surface Bodies folder
        surfacebodies.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: multibody parts not added: %s\n" % error)
    try:
        # the SheetMetal and FrameForge add-ons' commands, behind the Sheet Metal and Weldments tabs
        from . import smengine
        smengine.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: sheet metal and weldments engines not loaded: %s\n" % error)
    try:
        # Sketcher > Relations/Snaps and > Sketch in Options, the Automatic Relations command
        from . import sketchoptions
        sketchoptions.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: sketch options not added: %s\n" % error)
    try:
        # Decision 35 (29 Oct 2026): FreeWorks runs on stock FreeCAD; the Python sketch tools
        # (FreeWorks_Line etc.) take the sketch buttons
        from .fwsketch import commands as fwsketch_commands
        fwsketch_commands.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Python sketch tools not added: %s\n" % error)
    try:
        # Fully Define Sketch, Auto Insert Dimension and the other dimensioning commands
        from . import checkstate, dimcommands, sketchview
        dimcommands.register()
        # the CommandManager's toggles show pressed while on (no QAction to read for them)
        checkstate.register("SWStyle_Instant2D", dimcommands.instant2d_on)
        checkstate.register("SWStyle_ViewSketchRelations", lambda: sketchview.shown("Relations"))
        checkstate.register("SWStyle_ViewSketchDimensions", lambda: sketchview.shown("Dimensions"))
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: dimension commands not added: %s\n" % error)
    try:
        # SolidWorks' New Document box (Ctrl+N) and Options box (the gear)
        from . import newdoc, options
        newdoc.register()
        from . import saveas
        saveas.register()
        options.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: New and Options boxes not added: %s\n" % error)
    try:
        # View Orientation (Space), Shortcut Bar (S), Normal To (Ctrl+8), Forced Rebuild (Ctrl+Q)
        from . import keys
        keys.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: key commands not added: %s\n" % error)
    try:
        # the rest of SolidWorks' default keys (R, L, T, W, H, C, Q, Home, End, F9, F10, Ctrl+R...)
        from . import swkeys
        swkeys.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: key commands not added: %s\n" % error)
    try:
        # File menu: Page Setup, Print Preview, Print (Ctrl+P), Print3D, Pack and Go, Send To, Find References
        from . import filecmds
        filecmds.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: File menu commands not added: %s\n" % error)
    try:
        # Tools > Blocks: sketch blocks (Make, Edit, Insert, Add/Remove, Rebuild, Save, Explode)
        from . import blocksmenu
        blocksmenu.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: sketch blocks not added: %s\n" % error)
    try:
        # Tools > Sketch Tools > Make Path / Dissolve Path (sketchpath.py)
        from . import sketchpath
        sketchpath.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Make Path not added: %s\n" % error)
    try:
        # Tools > Mouse Gestures
        from . import gestures
        gestures.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: mouse gestures switch not added: %s\n" % error)
    try:
        # Display > View in Options, Zoom About Screen Center in the View menu
        from . import wheelzoom
        wheelzoom.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: view options not added: %s\n" % error)
    try:
        # Display > FreeWorks in Options: Light / Dark / AMOLED, the viewport scene, What's Wrong,
        # the View Selector
        from . import themeoptions
        themeoptions.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: look options not added: %s\n" % error)
    try:
        # the Start page's first-start Theme row (Light / Dark) picks the FreeWorks theme
        from . import firststart
        firststart.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Start page theme row not linked: %s\n" % error)
    try:
        # 3D Slicer tab after Sketch: Orca Slicer and Bambu Studio (before the CommandManager is built)
        from . import slicerui
        slicerui.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: 3D Slicer tab not added: %s\n" % error)
    try:
        # SolidWorks assemblies: Insert Components, Mate, the Assembly tab and tree (asmui.py)
        from . import asmui
        asmui.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: assemblies not added: %s\n" % error)
    try:
        # Evaluate tab: Section Properties, Interference Detection, Draft Analysis, Geometry Analysis,
        # Performance Evaluation, Symmetry Check, Check
        from . import evaluate
        evaluate.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: evaluate tools not added: %s\n" % error)
    try:
        # Hide/Show Items by type (View Planes, View Sketches... Hide All Types) and Curves
        # (Composite, Through XYZ Points, Through Reference Points) + Center of Mass
        from . import viewtypes, curves, sketchextras
        viewtypes.install()
        curves.install()
        sketchextras.install()
        from . import featurecopy
        featurecopy.install()           # Ctrl+C / Ctrl+V and Ctrl-drag of a feature onto a face
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: view types, curves and sketch extras not added: %s\n" % error)
    try:
        # Tangent edges visible/phantom/removed, Rotate About Scene Floor, Isolate
        from . import displayextras
        displayextras.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: display extras not added: %s\n" % error)
    try:
        # New View, Update/Reset Standard Views, Set Current View As
        from . import namedviews
        namedviews.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: named views not added: %s\n" % error)
    try:
        # Curvature, Zebra Stripes, Body Compare, Sensor; Invert Selection, Delete Hole, Save Bodies;
        # Quick Snaps (one-shot snap filters)
        from . import evaluate2, parttools, quicksnaps, pmprompts
        evaluate2.install()
        pmprompts.install()
        parttools.install()
        quicksnaps.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: evaluate extras, part tools and quick snaps not added: %s\n" % error)
    try:
        # Instant3D: drag an arrow on a picked extrude face to change its depth; Sketch Text and
        # Dissolve Sketch Text; the move triad on a picked sketch
        from . import instant3d, sketchtext, deleteface, sketchtriad, rapidsketch, slicingpm, pmconfirm
        instant3d.install()
        sketchtriad.install()
        rapidsketch.install()      # Rapid Sketch (Sketch tab)
        sketchtext.install()
        deleteface.install()
        slicingpm.install()      # SolidWorks' Slicing PM (pkg92)
        pmconfirm.install()      # Enter = OK, Esc = Cancel on every PropertyManager (pkg93)
        from . import pmundo
        pmundo.start()           # Ctrl+Z inside a PropertyManager (pkg96)
        from . import pagesave
        pagesave.install()       # a save while a page is open writes the finished part on the screen
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Instant3D and sketch text not added: %s\n" % error)
    try:
        # Options that need something running: spin box increments, the unsaved reminder,
        # open last used documents at startup
        from . import optionsextras
        optionsextras.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: options extras not added: %s\n" % error)
    try:
        # SolidWorks 2026: the dismissed-messages icon on the status bar
        from . import dismissedicon
        dismissedicon.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: dismissed messages icon not added: %s\n" % error)
    try:
        # Selection Filter toolbar (F5) and its filters (F6, E, V, X)
        from . import selfilter
        selfilter.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: selection filter not added: %s\n" % error)
    try:
        # Line Format toolbar (off by default): Line Color, Line Thickness, Line Style
        from . import linebar
        linebar.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Line Format toolbar not added: %s\n" % error)
    try:
        # the View menu in SolidWorks' shape: Display, Modify, Hide / Show, Toolbars, User Interface
        from . import viewmenu
        viewmenu.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: View menu not grouped: %s\n" % error)
    try:
        # Edit > Undo / Redo name the step, as SolidWorks ("Undo Pad")
        from . import undowording
        undowording.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Undo wording not added: %s\n" % error)
    try:
        # SolidWorks' Window menu (Viewport, New Window, Cascade, Tile, the open windows)
        from . import windowmenu
        windowmenu.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Window menu not added: %s\n" % error)
    try:
        # SolidWorks' File, Edit, View, Insert, Tools and Help menus; FreeCAD's under Tools > FreeCAD
        from . import swmenus, swkeys
        swmenus.install()
        swkeys.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: menus not added: %s\n" % error)
    try:
        # SolidWorks' "Save modified documents" box when a changed part closes, on Close All and on Exit
        from . import closeprompt
        closeprompt.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: close prompt not added: %s\n" % error)
    try:
        # parts saved with FreeCAD's shiny default look are shown matte
        from . import matte
        matte.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: matte faces not set: %s\n" % error)
    try:
        # keys and clicks made while the part rebuilds wait for its end (holdinput.py)
        from . import holdinput
        holdinput.install()
    except Exception as _fw_err:
        _fw_log("startup.py:holdinput", _fw_err)
    try:
        # arcs a sketch takes from the part, put right as a file opens (extarcs.py)
        from . import extarcs
        extarcs.install()
    except Exception as _fw_err:
        _fw_log("startup.py:extarcs", _fw_err)
    try:
        # model edges keep their weight at 150 % / 200 % screen scaling (edgescale.py)
        from . import edgescale
        edgescale.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: edge width scaling not set: %s\n" % error)
    try:
        # a conflicting relation no longer turns the whole sketch yellow (sketchconflict.py)
        from . import sketchconflict
        sketchconflict.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: sketch conflict colours not set: %s\n" % error)
    try:
        # Tools > Evaluate > Import Diagnostics: faulty faces and gaps of an imported body, healed
        from . import importdiag
        importdiag.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Import Diagnostics not added: %s\n" % error)
    try:
        # Insert Line and Trim PropertyManagers beside FreeCAD's tools; Mirror Entities page
        from . import nativepms
        nativepms.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Line, Trim and Mirror PropertyManagers not added: %s\n" % error)
    try:
        # SolidWorks' Confirm Delete and Sketcher Confirm Delete ahead of FreeCAD's Delete
        from . import confirmdelete
        confirmdelete.install()
        QtCore.QTimer.singleShot(3000, confirmdelete.install)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Confirm Delete not added: %s\n" % error)
    try:
        # SolidWorks' Continue (Ignore Error) / Stop and Repair after a rebuild with a sketch error
        from . import stoprepair
        stoprepair.install()
        from . import rebuilderrors          # dangling relations, error tooltips (features/84)
        rebuilderrors.install()
        from . import featuredimshow         # double-click shows a feature's dimensions (features/85)
        featuredimshow.install()
        from . import treefilter             # Tags and the tree filter's funnel menu (features/88)
        treefilter.install()
        from . import treerefs               # reference arrows on the SolidWorks-ordered tree (features/88)
        treerefs.install()
        from . import treecatchup            # a feature made right after a deleted one gets its row, and is drawn
        treecatchup.install()
        from . import insertpart, bodycheck  # Insert > Part, Bodies to Keep (features/89)
        insertpart.register()
        bodycheck.install()
        from . import upbody     # Up To Body in multibody parts (features/91)
        upbody.install()
        from . import refpattern     # planes / axes / points in patterns and mirrors (features/256)
        refpattern.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Stop and Repair not added: %s\n" % error)
    try:
        # FreeCAD 27.1 stands still for good when an open cut draws its preview inside a rebuild
        from . import quickrebuild
        quickrebuild.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: rebuilds with an open feature are not guarded: %s\n" % error)
    try:
        # "Rebuilding, Please wait ..." in the status bar while the part rebuilds
        from . import rebuildstatus
        rebuildstatus.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: rebuild message not added: %s\n" % error)
    try:
        # a macro that saves a document over the file of another open one
        from . import savefirst
        savefirst.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: watch for two documents of one file not added: %s\n" % error)
    try:
        # SolidWorks' Fillet Type / Chamfer Type rows start new ones from the last values used
        from . import filletchamfer
        filletchamfer.install_observer()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Fillet and Chamfer last values not added: %s\n" % error)
    try:
        # SolidWorks' Offset Entities PropertyManager (Sketch > Offset Entities)
        from . import offsetentities
        offsetentities.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Offset Entities not added: %s\n" % error)
    try:
        # dimension names hidden at first, as in SolidWorks (View > Hide/Show > Dimension Names
        # is viewtypes' SWStyle_ViewDimensionNames)
        from . import dimensionnames
        dimensionnames.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Dimension Names not set: %s\n" % error)
    try:
        # SolidWorks' Convert Entities (converted entities tied to the model edges)
        from . import convertentities
        convertentities.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Convert Entities not added: %s\n" % error)
    try:
        # SolidWorks' Plane PropertyManager (references and constraints on a datum plane)
        from . import refplane
        refplane.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Plane PropertyManager not added: %s\n" % error)
    try:
        # SolidWorks' Axis PropertyManager (five ways to define a datum line)
        from . import refaxis
        refaxis.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Axis PropertyManager not added: %s\n" % error)
    try:
        # SolidWorks' Mirror PropertyManager (mirror face/plane, then features or bodies)
        from . import mirrorpm
        mirrorpm.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Mirror PropertyManager not added: %s\n" % error)
    try:
        # SolidWorks' appearances: Face / Feature / Body / Part, kept on the body
        from . import appearance
        appearance.register()
        from . import scenepm     # Edit Scene PropertyManager (features/90)
        scenepm.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Appearances not added: %s\n" % error)
    try:
        # SolidWorks' Fillet and Chamfer PropertyManagers (take over FreeCAD's own panels)
        from . import filletpm
        filletpm.install()
        try:
            from . import feedbackpill      # feedbackpill-1127: Donate | Feedback button, bottom right
            feedbackpill.install()
        except Exception as error:
            App.Console.PrintLog("FreeCAD: feedback button: %s\n" % error)
        from . import extrudepm
        extrudepm.startup()
        from . import pmtakeover
        pmtakeover.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Fillet/Chamfer PropertyManagers not added: %s\n" % error)
    try:
        # an open feature page takes planes from its own body, also when no body or another one was active
        from . import activebody
        activebody.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: active body on feature pages not added: %s\n" % error)
    try:
        # SolidWorks' Linear and Circular Pattern PropertyManagers
        from . import patternpm
        patternpm.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Pattern PropertyManagers not added: %s\n" % error)
    try:
        # Revolve / Revolved Cut about the sketch's one centerline, as SolidWorks
        from . import revolveaxis
        revolveaxis.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Revolve centerline not added: %s\n" % error)
    try:
        # SolidWorks' Face Fillet and Full Round Fillet (Fillet Type rows FreeCAD lacks)
        from . import filletkinds
        filletkinds.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Face / Full Round Fillet not added: %s\n" % error)
    try:
        # SolidWorks' rectangle and slot types as commands of their own (flyouts, menus, search)
        from . import shapetypes
        shapetypes.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: rectangle and slot types not added: %s\n" % error)
    try:
        # SolidWorks' Measure window (results for picked items, nothing added to the document)
        from . import measure
        measure.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Measure not added: %s\n" % error)
    try:
        # SolidWorks' Hidden Lines Visible display style (hidden edges grey and dashed)
        from . import hlv
        hlv.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Hidden Lines Visible not added: %s\n" % error)
    try:
        # SolidWorks' box and lasso selection: a left-drag on empty space in a part
        from . import boxselect
        boxselect.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: box selection not added: %s\n" % error)
    try:
        # SolidWorks' Stretch Entities PropertyManager (sketch)
        from . import stretch
        stretch.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Stretch Entities not added: %s\n" % error)
    try:
        # SolidWorks' Magnified Selection: the G magnifying glass
        from . import magnify
        magnify.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Magnified Selection not added: %s\n" % error)
    try:
        # SolidWorks 2026 Select Bodies by Size (Tools > Selection, and the Delete/Keep Body PM)
        from . import bodysize
        bodysize.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Select Bodies by Size not added: %s\n" % error)
    try:
        # SolidWorks' Conic sketch tool (start, end, top vertex, Rho)
        from . import conic
        conic.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Conic not added: %s\n" % error)
    try:
        # SolidWorks' Variable Pattern (instances that differ in their dimensions, from a table)
        from . import variablepattern
        variablepattern.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Variable Pattern not added: %s\n" % error)
    try:
        # SolidWorks' Chain Pattern (chainpattern-050): the feature always; its command and Insert menu row only with
        # Mod/FreeWorks/ChainPattern on (off by default)
        from . import chainpattern
        chainpattern.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Chain Pattern not added: %s\n" % error)
    try:
        # SolidWorks' Show Sections on the Loft and Sweep pages (showsections-050; Mod/FreeWorks/LoftSweepShowSections)
        from . import showsections
        showsections.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Show Sections not added: %s\n" % error)
    try:
        # SolidWorks' FilletXpert Change per picked fillet (xpertchange-050; Mod/FreeWorks/FilletXpertPerFace)
        from . import xpertchange
        xpertchange.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: FilletXpert Change per fillet not added: %s\n" % error)
    try:
        # SolidWorks' Ctrl+drag of a plane's edge makes an offset plane (ctrlplane-050; Mod/FreeWorks/CtrlDragPlane)
        from . import ctrlplane
        ctrlplane.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Ctrl+drag plane not added: %s\n" % error)
    try:
        # SolidWorks' drag handles on Move Face's faces: triad, offset arrow, ring (facetriad-050; Mod/FreeWorks/MoveFaceHandles)
        from . import facetriad
        facetriad.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Move Face handles not added: %s\n" % error)
    try:
        # SOLIDWORKS gauge tables (.xlsx) in Sheet Metal Gauges (smgaugexlsx-050; Mod/FreeWorks/GaugeTablesXlsx)
        from . import smgaugexlsx
        smgaugexlsx.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: gauge tables from the other CAD program not added: %s\n" % error)
    try:
        # SOLIDWORKS weldment profiles (.sldlfp) in Structural Member (sldlfp-050; Mod/FreeWorks/SolidWorksWeldmentProfiles)
        from . import sldlfp
        sldlfp.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: .sldlfp weldment profiles not added: %s\n" % error)
    try:
        # SolidWorks' Delete Hole: Delete key on a hole edge, Edit Feature (deletehole-050; Mod/FreeWorks/DeleteHoleSW)
        from . import deletehole
        deletehole.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Delete Hole (Delete key, Edit Feature) not added: %s\n" % error)
    try:
        # Name feature on creation on the shown tree (nameoncreation-050; Mod/FreeWorks/NameOnCreationShownTree)
        from . import nameoncreation
        nameoncreation.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Name feature on creation (shown tree) not added: %s\n" % error)
    try:
        # Hole Wizard End Condition: depth to the shoulder or to the drill tip (holetipdepth-050; Mod/FreeWorks/HoleDepthToTip)
        from . import holetipdepth
        holetipdepth.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Hole Wizard depth to tip not added: %s\n" % error)
    try:
        # Full Round fillet on round parts: a tube's rim, a disc's edge (fullroundrev-050; Mod/FreeWorks/FullRoundRevolved)
        from . import fullroundrev
        fullroundrev.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Full Round fillet on round parts not added: %s\n" % error)
    try:
        # Face Fillet between faces that do not meet, on round parts (gapfilletrev-050; Mod/FreeWorks/GapFilletRevolved)
        from . import gapfilletrev
        gapfilletrev.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Face Fillet across a gap on round parts not added: %s\n" % error)
    try:
        # Parting Line draft along a curved parting line that climbs (partingcurve-050; Mod/FreeWorks/PartingCurveDraft)
        from . import partingcurve
        partingcurve.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Parting Line draft on climbing curved lines not added: %s\n" % error)
    try:
        # Wrap, Analytical method, onto conical faces (conewrap-050; Mod/FreeWorks/WrapConeAnalytical)
        from . import conewrap
        conewrap.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Wrap onto cones not added: %s\n" % error)
    try:
        # Dome on curved (non-flat) faces (domecurved-050; Mod/FreeWorks/DomeCurvedFaces)
        from . import domecurved
        domecurved.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Dome on curved faces not added: %s\n" % error)
    try:
        # Each window's tree keeps its place; one click picks a row in a tiled window (wintreestate-050;
        # Mod/FreeWorks/PerWindowTreeState)
        from . import wintreestate
        wintreestate.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: per-window tree place not added: %s\n" % error)
    try:
        # Drag a feature into another part's window to copy it there (crossdrag-050;
        # Mod/FreeWorks/FeatureCopyAcrossWindows; needs treedrag from featurecopy050-r3)
        from . import crossdrag
        crossdrag.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: feature copy across part windows not added: %s\n" % error)
    try:
        # Drag a part's top row into an assembly window to insert it (partdrop-050; Mod/FreeWorks/PartDragIntoAssembly)
        from . import partdrop
        partdrop.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: part drag into an assembly not added: %s\n" % error)
    try:
        # FreeCAD 26.3's own drag relations vs drag to connect (native263-050; FreeCAD 26.3+ only;
        # Mod/Sketcher/Snap FwDragNativeGuard, FwNativeDragRelations)
        from .fwsketch import native263
        native263.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: 26.3 drag relations guard not added: %s\n" % error)
    try:
        # SolidWorks' Mounting Boss hardware type Head (mountinghead-050; Mod/FreeWorks/MountingBossHead)
        from . import mountinghead
        mountinghead.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Mounting Boss Head type not added: %s\n" % error)
    try:
        # SolidWorks' Trim Surface
        from . import trimsurface
        trimsurface.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Trim Surface not added: %s\n" % error)
    try:
        # SolidWorks' Boundary Surface
        from . import boundarysurface
        boundarysurface.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Boundary Surface not added: %s\n" % error)
    try:
        # SolidWorks' Flex (bending, twisting, tapering, stretching between two trim planes)
        from . import flex
        flex.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Flex not added: %s\n" % error)
    try:
        # SolidWorks' Replace Entity (sketch: the new entity takes the old one's relations and references)
        from . import replaceentity
        replaceentity.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Replace Entity not added: %s\n" % error)
    try:
        # SolidWorks' Path Length Dimension (driving or driven total length of a sketch chain)
        from . import pathlength
        pathlength.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Path Length Dimension not added: %s\n" % error)
    try:
        # a large change of a size through an equation or a configuration: no corner or line turned over
        from .fwsketch import bigstep
        bigstep.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: check after large size changes not added: %s\n" % error)
    try:
        # SolidWorks' Wrap (emboss, deboss or scribe a sketch onto a cylindrical or flat face)
        from . import wrap
        wrap.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Wrap not added: %s\n" % error)
    try:
        # SolidWorks' Boundary Boss/Base and Boundary Cut (profiles plus guide curves)
        from . import boundaryboss
        boundaryboss.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Boundary Boss/Cut not added: %s\n" % error)
    try:
        # SolidWorks' Cosmetic Thread (drawn over the part, which it does not change)
        from . import cosmeticthread
        cosmeticthread.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Cosmetic Thread not added: %s\n" % error)
    try:
        # SolidWorks' Spline Tools: Show Inflection Points and Show Minimum Radius
        from . import splinetools
        splinetools.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Spline Tools not added: %s\n" % error)
    try:
        # SolidWorks' 3D Sketch (Insert > 3D Sketch, the Sketch and Weldments tabs)
        from . import sketch3d
        sketch3d.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: 3D Sketch not added: %s\n" % error)
    try:
        # SolidWorks' drawing views: Standard 3 View, Model View, Projected View, Auxiliary View
        from . import drawings
        drawings.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: drawing views not added: %s\n" % error)
    try:
        # SolidWorks' drawing sheets: Sheet Format/Size, Sheet Properties, Insert > Sheet, sheet tabs
        from . import drawsheet
        drawsheet.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: drawing sheets not added: %s\n" % error)
    try:
        # SolidWorks' Section View and Detail View
        from . import drawviews
        drawviews.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: section and detail views not added: %s\n" % error)
    try:
        # SolidWorks' drawing annotations: Center Mark, Centerline, Model Items, Hole Callout
        from . import drawannot
        drawannot.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: drawing annotations not added: %s\n" % error)
    try:
        # SolidWorks' drawing tables: Bill of Materials, Hole Table, Revision Table, General Table
        from . import drawtables
        drawtables.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: drawing tables not added: %s\n" % error)
    try:
        # a drawing view made from a saved section view shows the model cut (secdrawview.py)
        from . import secdrawview
        secdrawview.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: section in drawing views not set: %s\n" % error)
    try:
        # SolidWorks' Replace Face (the part grows or shrinks to meet a surface)
        from . import replaceface
        replaceface.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Replace Face not added: %s\n" % error)
    try:
        # sketch dimension text as SolidWorks writes it: Σ before an equation-driven value, Ø (dimtext.py)
        from . import dimtext
        dimtext.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: sketch dimension text not set: %s\n" % error)
    try:
        # SolidWorks' Untrim Surface (a trimmed surface back to its natural edges)
        from . import untrimsurface
        untrimsurface.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Untrim Surface not added: %s\n" % error)
    try:
        # SolidWorks' Allow selection in wireframe and HLV modes: hidden edges light up and pick
        from . import hiddenpick
        hiddenpick.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: hidden edge picking not started: %s\n" % error)
    try:
        # the progress bar drew the status bar again at every step of every boolean: up to half of a rebuild's time
        from . import calmbar
        calmbar.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: progress bar not slowed down: %s\n" % error)
    try:
        # a part with hundreds of holes: FreeCAD's usual mesh took 7 of 9 seconds of each rebuild
        from . import quickpattern
        quickpattern.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: quicker rebuilds not started: %s\n" % error)
    try:
        # SolidWorks does not rebuild the features under the rollback bar
        from . import rollbackhold
        rollbackhold.start()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: rollback hold not started: %s\n" % error)
    try:
        # SolidWorks' Fillet on surfaces (Constant Size on surface edges, Face Fillet between surfaces)
        from . import surfacefillet
        surfacefillet.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Surface Fillet not added: %s\n" % error)
    try:
        # SolidWorks' Mid-Surface (halfway between facing faces of a thin solid)
        from . import midsurface
        midsurface.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Mid-Surface not added: %s\n" % error)
    try:
        # SolidWorks' Align Grid/Origin (the sketch's origin and grid move, the sketch stays put)
        from . import aligngrid
        aligngrid.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Align Grid/Origin not added: %s\n" % error)
    try:
        # SolidWorks' Heal Edges (short edges on imported faces merged)
        from . import healedges
        healedges.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Heal Edges not added: %s\n" % error)
    try:
        # SolidWorks' Detach Segment on Drag (Tools > Sketch Settings)
        from . import detachdrag
        detachdrag.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Detach Segment on Drag not added: %s\n" % error)
    try:
        # SolidWorks' Belt/Chain sketch entity
        from . import beltchain
        beltchain.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Belt/Chain not added: %s\n" % error)
    try:
        # SolidWorks' Undercut Analysis (Evaluate)
        from . import undercut
        undercut.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Undercut Analysis not added: %s\n" % error)
    try:
        # SolidWorks' Jog Line (Tools > Sketch Tools)
        from . import jogline
        jogline.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Jog Line not added: %s\n" % error)
    try:
        # SolidWorks' Close Sketch to Model (Tools > Sketch Tools)
        from . import closetomodel
        closetomodel.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Close Sketch to Model not added: %s\n" % error)
    try:
        # SolidWorks' Override Dims on Drag/Move (Tools > Sketch Settings)
        from . import overridedrag
        overridedrag.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Override Dims on Drag/Move not added: %s\n" % error)
    try:
        # SolidWorks' No Solve Move (Tools > Sketch Settings)
        from . import nosolvemove
        nosolvemove.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: No Solve Move not added: %s\n" % error)
    try:
        # SolidWorks' Thickness Analysis (Evaluate)
        from . import thickness
        thickness.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Thickness Analysis not added: %s\n" % error)
    try:
        # SolidWorks' Parting Line Analysis (Evaluate)
        from . import partingline
        partingline.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Parting Line Analysis not added: %s\n" % error)
    try:
        # SolidWorks' Compare Documents / Features / Geometry (Tools > Compare)
        from . import compare
        compare.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Compare not added: %s\n" % error)
    try:
        # SolidWorks' Find/Modify (Tools)
        from . import findmodify
        findmodify.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Find/Modify not added: %s\n" % error)
    try:
        # SolidWorks' Sketch Ink (Sketch tab)
        from . import sketchink
        sketchink.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Sketch Ink not added: %s\n" % error)
    try:
        # SolidWorks' Turn Camera (View > Modify)
        from . import turncamera
        turncamera.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Turn Camera not added: %s\n" % error)
    try:
        # SolidWorks' Design Study (Evaluate)
        from . import designstudy
        designstudy.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Design Study not added: %s\n" % error)
    try:
        # SolidWorks' Add Camera and Camera View (View > Lights and Cameras)
        from . import cameras
        cameras.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Cameras not added: %s\n" % error)
    try:
        # SolidWorks' Surface Curvature Combs (Evaluate)
        from . import curvaturecombs
        curvaturecombs.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Curvature Combs not added: %s\n" % error)
    try:
        # SolidWorks' 3D Texture (Features)
        from . import texture3d
        texture3d.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: 3D Texture not added: %s\n" % error)
    try:
        # SolidWorks' Grid System (Structure System)
        from . import gridsystem
        gridsystem.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Grid System not added: %s\n" % error)
    try:
        # SolidWorks' Cartoon display (View > Display)
        from . import cartoon
        cartoon.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Cartoon not added: %s\n" % error)
    try:
        # SolidWorks' View Settings toggles (Shadows In Shaded Mode, Perspective)
        from . import viewsettings
        viewsettings.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: View Settings not added: %s\n" % error)
    try:
        # SolidWorks' Gusset (Features)
        from . import gusset
        gusset.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Gusset not added: %s\n" % error)
    try:
        # SolidWorks' walk-throughs (View > Lights and Cameras)
        from . import walkthrough
        walkthrough.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Walk-through not added: %s\n" % error)
    try:
        # SolidWorks' display states (View > Display)
        from . import displaystates
        displaystates.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Display States not added: %s\n" % error)
    try:
        # SolidWorks' Model Break View (View > Display)
        from . import modelbreak
        modelbreak.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Model Break View not added: %s\n" % error)
    try:
        # SolidWorks' Markup (Evaluate)
        from . import markup
        markup.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Markup not added: %s\n" % error)
    try:
        # SolidWorks' feature tip on hovered model edges while sketching
        from . import edgetip
        edgetip.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: feature tip not added: %s\n" % error)
    try:
        # SolidWorks' recently used values under PropertyManager number fields
        from . import recentvalues
        recentvalues.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: recent values list not added: %s\n" % error)
    try:
        # SolidWorks' Feature Paint (Tools)
        from . import featurepaint
        featurepaint.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Feature Paint not added: %s\n" % error)
    try:
        # Tools > Sketch Entities, Sketch Tools and Spline Tools (the tools in SolidWorks' order)
        from . import sketchtoolsmenu
        sketchtoolsmenu.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Sketch Entities/Tools menus not added: %s\n" % error)
    try:
        _manipulator = Manipulator()
        Gui.addWorkbenchManipulator(_manipulator)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: no menu entry (%s)\n" % error)
    if not params.GetBool("Enabled", True):
        return
    if icons.install_freecad_overrides():
        App.Console.PrintLog("FreeCAD: icon overrides from %s\n" % icons.root())
    # Before the Start page can pick FreeCAD's dark theme for a new profile.
    try:
        from . import style
        theme_request()
        style.apply_settings()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: settings not applied at start: %s\n" % error)
    mw = Gui.getMainWindow()
    try:
        from . import macwindow         # macOS: a translucent window for the glass panes, asked for before it shows
        macwindow.prepare(mw)
        from . import macmenus          # macOS: menus as AppKit draws them (their pop-ups made translucent first)
        macmenus.install()
    except Exception as _fw_err:
        _fw_log("startup.py:glass", _fw_err)
    if paths.frameless() and mw is not None and not mw.isVisible():
        mw.setWindowFlag(Qt.FramelessWindowHint, True)
    try:
        if params.GetBool("CoverStart", True) and mw is not None and not mw.isVisible():
            _cover_start(mw)
    except Exception as _fw_err:
        _show_window()          # coverfix-1127-v2: a cover that failed half way never leaves the window see-through
        _fw_log("startup.py:cover", _fw_err)
    try:
        from . import docgen
        from .widgets import release_python_hooks
        application = QtCore.QCoreApplication.instance()
        application.aboutToQuit.connect(docgen.remove)
        application.aboutToQuit.connect(release_python_hooks)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: quit hook not set: %s\n" % error)
    try:
        from . import safeguards as _safeguards
        QtCore.QTimer.singleShot(30000, _safeguards.release)     # extapps/64: in case start-up never gets there
    except Exception as _fw_err:
        _fw_log("startup.py:release-fallback", _fw_err)
    _poll = QtCore.QTimer()
    _poll.setInterval(100)
    _poll.timeout.connect(_start_when_ready)
    _poll.start()

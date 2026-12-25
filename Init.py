# SPDX-License-Identifier: LGPL-2.1-or-later
# Nothing to register without the GUI; the style lives in InitGui.py.

# selfupdate: a downloaded update is put in place first, before any other part of the add-on is loaded
try:
    import fwupdate_boot as _fw_boot
    _fw_boot.restore_unfinished()     # updater053 r3: an update that stopped half way is undone first
    _fw_boot.recover_if_broken()      # updater053: an update whose GUI failed to start twice goes back first
    _fw_boot.apply_pending()
    del _fw_boot
except Exception as _fw_err:
    import FreeCAD as _fw_app
    _fw_app.Console.PrintLog("FreeCAD: update step: %s\n" % _fw_err)

# Read once before the native navigation indicator initializes an empty preference to CAD.
# This is process-local. Do not import the GUI or write the navigation preference here.
try:
    import FreeCAD as _fw_nav_app
    if not hasattr(_fw_nav_app, "_freeworks_navigation_before_gui"):
        _fw_nav_app._freeworks_navigation_before_gui = _fw_nav_app.ParamGet(
            "User parameter:BaseApp/Preferences/View").GetString("NavigationStyle", "")
    del _fw_nav_app
except Exception as _fw_err:
    import FreeCAD as _fw_app
    _fw_app.Console.PrintLog("FreeCAD: navigation preference unavailable: %s\n" % _fw_err)


# FreeCAD 26.3 reads the overlay's theme tokens before InitGui.py.
# Choose a built-in pack only if the profile has no selection.
def _fw_first_theme():
    import FreeCAD as app
    main = app.ParamGet("User parameter:BaseApp/Preferences/MainWindow")
    if not main.GetString("Theme", ""):
        prefs = app.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")
        light = prefs.GetString("Theme", "Dark") in ("Light", "Medium Light", "Medium")
        main.SetString("Theme", "FreeCAD Light" if light else "FreeCAD Dark")


try:
    _fw_first_theme()
except Exception as _fw_err:
    import FreeCAD as _fw_app
    _fw_app.Console.PrintLog("FreeCAD: style token theme: %s\n" % _fw_err)
finally:
    del _fw_first_theme


# --- FreeWorks: other CAD systems' files (swfiles) ---
# regtypes98: each type only when its reader / writer is there (as Save As lists them, saveas.py), so
# File > Import / Export has no entry that cannot work
import FreeCAD as _App


def _fw_register_cad_types():
    import FreeCAD as _App
    import importlib.util
    try:
        if importlib.util.find_spec("swfiles") is None:
            return
    except Exception:
        return
    # opened by swfiles itself, without the other CAD system
    _App.addImportType("Part (*.sldprt *.SLDPRT)", "importFreeWorksCAD")
    _App.addImportType("SOLIDWORKS Part Template (*.prtdot *.PRTDOT)", "importFreeWorksCAD")
    _App.addImportType("Assembly (*.sldasm *.SLDASM)", "importFreeWorksCAD")
    _App.addImportType("SOLIDWORKS Assembly Template (*.asmdot *.ASMDOT)", "importFreeWorksCAD")
    _App.addImportType("Drawing (*.slddrw *.SLDDRW)", "importFreeWorksCAD")
    _App.addImportType("SOLIDWORKS Drawing Template (*.drwdot *.DRWDOT)", "importFreeWorksCAD")
    from swfiles import native_grid_drawing, native_supporting
    from swfiles.native_d_profile_observer import install as install_d_profile_observer
    from swstyle import asmpersist

    native_grid_drawing.install()
    install_d_profile_observer()
    asmpersist.install_observer()
    if _App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetInt(
            "DrawingSectionArrowsUser", -1) >= 0:
        from swfiles.slddrw import fcbridge
        fcbridge._arrows(False)             # the last run ended before it put the section line arrows back
    for extension, label in native_supporting.FORMATS.items():
        _App.addImportType(f"{label} (*.{extension} *.{extension.upper()})", "importFreeWorksCAD")
        # types055: not an export type. Only a document opened from such a file can be saved as one (Save As lists it
        # then); FreeCAD's own Export box listed all of them for every part.
    _App.addImportType("Parasolid (*.x_t *.X_T *.x_b *.X_B)", "importFreeWorksCAD")
    try:
        from swfiles import cadconv
        cadmpeg = bool(cadconv.executable())
    except Exception:
        cadmpeg = False
    if cadmpeg:
        _App.addImportType("Inventor (*.ipt *.IPT *.iam *.IAM)", "importFreeWorksCAD")
        _App.addImportType("CATIA V5 Part (*.CATPart *.catpart)", "importFreeWorksCAD")
        _App.addImportType("Fusion 360 (*.f3d *.F3D)", "importFreeWorksCAD")
        _App.addImportType("Rhino (*.3dm *.3DM)", "importFreeWorksCAD")
        _App.addImportType("Creo View (*.pvz *.PVZ)", "importFreeWorksCAD")
        _App.addImportType("ACIS (*.sat *.SAT *.sab *.SAB)", "importFreeWorksCAD")
    try:
        from swfiles import native_export, swapp
        solidworks = bool(swapp.solidworks_installed())
    except Exception:
        solidworks = False
    try:
        for label, extension in (("Part", "sldprt"), ("Assembly", "sldasm"), ("Drawing", "slddrw"),
                                 ("SOLIDWORKS Part Template", "prtdot"),
                                 ("SOLIDWORKS Assembly Template", "asmdot"),
                                 ("SOLIDWORKS Drawing Template", "drwdot")):
            if native_export.available(extension) or (solidworks and extension in ("sldprt", "sldasm")):
                _App.addExportType(f"{label} (*.{extension})", "importFreeWorksCAD")
    except Exception as error:
        _App.Console.PrintLog(f"FreeWorks native save types: {error}\n")
    if cadmpeg:
        _App.addExportType("Rhino (*.3dm)", "importFreeWorksCAD")


try:
    _fw_register_cad_types()
except Exception as _fw_err:
    _App.Console.PrintLog("FreeCAD: CAD file types: %s\n" % _fw_err)
del _fw_register_cad_types
del _App

# a copy of a sketch's areas that an opened part was built from follows the sketch, in a saved .FCStd too
try:
    from swfiles import sketch_follow as _fw_follow
    del _fw_follow
except Exception as _fw_err:
    import FreeCAD as _fw_app
    _fw_app.Console.PrintLog("FreeCAD: copied sketches: %s\n" % _fw_err)

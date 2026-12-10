# SPDX-License-Identifier: LGPL-2.1-or-later
# Nothing to register without the GUI; the style lives in InitGui.py.

# selfupdate: a downloaded update is put in place first, before any other part of the add-on is loaded
try:
    import fwupdate_boot as _fw_boot
    _fw_boot.apply_pending()
    del _fw_boot
except Exception as _fw_err:
    import FreeCAD as _fw_app
    _fw_app.Console.PrintLog("FreeCAD: update step: %s\n" % _fw_err)

# fc263-tokens: FreeCAD 26.3 reads its style tokens (colours, icon folder) from the "Theme" setting's .yaml
# when its window code starts, which is after this file and before InitGui.py. A fresh profile has no Theme,
# so the "Classic" theme with no .yaml is used and the overlay style sheet logs 9 "Requested non-existent style
# parameter token" warnings at every start. Name FreeCAD's own pack that matches the add-on's theme instead.
try:
    import FreeCAD as _fw_app
    _fw_mw = _fw_app.ParamGet("User parameter:BaseApp/Preferences/MainWindow")
    if not _fw_mw.GetString("Theme", ""):
        _fw_theme = _fw_app.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetString("Theme", "Dark")
        _fw_mw.SetString("Theme", "FreeCAD Light" if _fw_theme in ("Light", "Medium Light", "Medium") else "FreeCAD Dark")
    del _fw_mw
except Exception as _fw_err:
    import FreeCAD as _fw_app
    _fw_app.Console.PrintLog("FreeCAD: style token theme: %s\n" % _fw_err)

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
    for extension, label in native_supporting.FORMATS.items():
        _App.addImportType(f"{label} (*.{extension} *.{extension.upper()})", "importFreeWorksCAD")
        _App.addExportType(f"{label} (*.{extension})", "importFreeWorksCAD")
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

# FreeWorks on macOS

FreeWorks is tested on Windows. This folder holds what is needed to try it on a Mac without touching an
existing FreeCAD profile.

`build_app.sh` builds `FreeWorks.app`, a launcher that starts stock FreeCAD 1.1 (in `/Applications`) with
this checkout as an extra module (`-M`) and a separate `user.cfg` (`-u`). The plain FreeCAD keeps its own
settings, recent files and interface. FreeCAD's user Mod folder, macros and cache are shared with it:
FreeCAD 1.1 on macOS has no switch for a separate user data folder.

`make_icon.py` draws the launcher's icon (a cube with the FreeCAD mark and a W). The icon is only a
suggestion: the cube recalls a commercial CAD program's mark, so the project may prefer its own.

macOS behaviour is set by preferences under `Mod/FreeWorks` (Tools > Edit parameters): `Frameless`,
`UnifiedTitleBar`, `MacMenus`, `Glass` (experimental, off), `TabsInTitleRow` (off), `Wordmark`,
`RightButtonTurn`, `ReverseWheelZoom`, `ProxyWhileMoving`, `CenterAtLaunch`.

Not working on macOS: the embedded 3D Slicer tab (Windows and X11 only).

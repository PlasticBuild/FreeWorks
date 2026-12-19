"""review053 switches (post-0.5.4): the reviewed SOLIDWORKS save guards, folded into the real modules.

Two settings under Mod/FreeWorks/SolidWorksFiles, read at each use, so a change applies to the next open or save:

  NativeReview053Drawings    (default ON)  SLDDRW native save: refuse a save that would silently lose an edit
                                           (dimension inventory read-back; detached or moved views, notes,
                                           dimensions, leaders, balloons and tables).
  NativeReview053Assemblies  (default OFF) SLDASM open/save: refuse an incomplete import, a referenced file that
                                           changed outside FreeCAD, a reference that now resolves elsewhere, a
                                           save that would overwrite a referenced file or race a new file, and a
                                           part configuration that cannot be verified. With this on, a component
                                           whose configuration cannot be verified is LEFT OUT AT OPEN (a warning
                                           names it) and the assembly is marked incomplete, so it cannot be saved
                                           natively until the file is fixed and reopened.

Environment overrides (tests, support): FW_REVIEW053_DRAWINGS=1/0, FW_REVIEW053_ASSEMBLIES=1/0, and FW_REVIEW053=1/0
for both at once (the per-kind variable wins). Off = the 0.5.4 (1103s) behaviour.

Each guarded change in the real modules is an `if review053.on("drawings")` or `if review053.on("assemblies")`
block next to the 1103s code, so later fixes to those modules apply with either setting.
"""
import os

SETTINGS = {"drawings": ("NativeReview053Drawings", True),
            "assemblies": ("NativeReview053Assemblies", False)}


def _env(name):
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return None
    return value.strip().lower() not in ("0", "false", "no", "off")


def on(kind):
    """True when the reviewed guards for kind ("drawings" or "assemblies") are on."""
    key, default = SETTINGS[kind]
    for name in ("FW_REVIEW053_" + kind.upper(), "FW_REVIEW053"):
        value = _env(name)
        if value is not None:
            return value
    try:
        from . import params
        return bool(params().GetBool(key, default))
    except Exception:
        return default


def state():
    return {kind: on(kind) for kind in SETTINGS}

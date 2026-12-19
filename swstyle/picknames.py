"""Raw pick paths and FreeCAD's mapped element names (pickname r3).

FreeCAD 1.1.4 and 26.3 give a raw (mode 0) pick as 'Pad.;#16:1;:U;XTR;:H4c2:7,E.Edge4': the path, then the
mapped name of the element, then its plain name. Code that keeps the path ('Pad.;#16:1;...,E.') and adds
another element ('Edge5') gets 'Pad.;#16:1;...,E.Edge5', which FreeCAD resolves by the mapped name: Edge4
again. plain_prefix() drops the mapped segment so the path names only objects ('Pad.').
Switch Mod/FreeWorks SketchPickResolved (shared with the sketch half of pickname)."""

import FreeCAD as App


def on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("SketchPickResolved", True)
    except Exception:
        return True


def plain_prefix(prefix):
    """'Body.Pad.;#16:1;:U;XTR;:H4c2:7,E.' -> 'Body.Pad.' (unchanged with no mapped segment or switch off).
    Works with or without the trailing dot, and keeps it as given."""
    if not prefix or ";" not in prefix or not on():
        return prefix
    dot = prefix.endswith(".")
    parts = [p for p in prefix.split(".") if p and not p.startswith(";")]
    out = ".".join(parts)
    return out + "." if dot and out else out

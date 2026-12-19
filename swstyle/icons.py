# SPDX-License-Identifier: LGPL-2.1-or-later
# MERGE-CHECK: frozen and live both changed this block; kept frozen (live text in swstylemerge050 README)
""
from functools import lru_cache
from pathlib import Path

from PySide import QtCore, QtGui

from . import iconpacks
from . import cmdinfo as _cmdinfo     # infoleak r1: Command.getInfo() leaks in FreeCAD

_pack = iconpacks.selection()
_ROOT, _DRAWN = iconpacks.roots(_pack)
_FAMILY_ROOT = iconpacks.roots(iconpacks.V3)[0] if _pack == iconpacks.RECOLORED else _ROOT
_installed_paths = set()
_cache = {}
_generation = 0


class _Signals(QtCore.QObject):
    changed = QtCore.Signal()


signals = _Signals()


def available():
    return _FAMILY_ROOT is not None


# v2extra-1127b: ChatGPT's V2 extra families (png/FWV2_<key>) take the place of FW_<key> for their commands, and of
# the two catalog pictures below; the FW_ and catalog families stay in the pack untouched
FWV2_ICONS = {"STANDARD_PRINT3D": "FWV2_Print3D", "SKETCH_MIDPOINT_LINE": "FWV2_MidpointLine"}
_fwv2_map = {}


def fwv2(name):
    """The FWV2_ family that replaces this family name, or the name itself."""
    if not name or _FAMILY_ROOT is None:
        return name
    if not _fwv2_map:
        try:
            for p in (_FAMILY_ROOT / "png").iterdir():
                if p.name.startswith("FWV2_") and p.is_dir():
                    _fwv2_map["FW_" + p.name[5:]] = p.name
            for old, new in FWV2_ICONS.items():
                if (_FAMILY_ROOT / "png" / new).is_dir():
                    _fwv2_map[old] = new
            for colour in ("Black", "Blue", "Green", "Orange", "Purple", "Red"):
                new = "FW_INK_" + colour.lower()      # ink-1127: the Ink Color swatches (exact fills, themed rim)
                if (_FAMILY_ROOT / "png" / new).is_dir():
                    _fwv2_map["FW_InkColor" + colour] = new
        except OSError:
            pass
        _fwv2_map.setdefault("", "")
    return _fwv2_map.get(name, name)


def stock():
    return _pack == iconpacks.STOCK


def native_style():
    return _pack in (iconpacks.RECOLORED, iconpacks.STOCK)


def pack():
    return _pack


def generation():
    return _generation


def root():
    return _ROOT


def pixmap_path(name, fallback=""):
    """The bundled file for a command Pixmap, or its stock fallback. In a dark theme, a copy
    made light for the dark panes (in FreeCAD's cache folder; remade when the pack's file changes).
    hidpi-1119: the largest file up to 64 px, never the 20 px one when a bigger one exists. FreeCAD
    never enlarges a Pixmap file, so a 20 px file drew at 20 screen px in a 28 px slot at 175 %."""
    path = None
    name = fwv2(name)
    if name and _FAMILY_ROOT is not None:
        for size in (64, 40, 32, 24, 20, 16):
            cand = _FAMILY_ROOT / "png" / name / ("%d.png" % size)
            if cand.is_file():
                path = cand
                break
    if path is None or not path.is_file():
        return fallback
    if _dark():
        own = dark_folder(name)            # darkpack-1127: the authored dark artwork, as it is
        if own is not None:
            for size in (64, 40, 32, 24, 20, 16):
                cand = own / ("%d.png" % size)
                if cand.is_file():
                    return str(cand)
        try:
            import FreeCAD as App
            import os
            folder = os.path.join(App.getUserCachePath(), "FreeWorksDarkIcons", _pack, name)
            out = os.path.join(folder, path.name)
            if not os.path.isfile(out) or os.path.getmtime(out) < os.path.getmtime(str(path)):
                os.makedirs(folder, exist_ok=True)
                img = adapt_for_dark(QtGui.QImage(str(path)))
                if not img.save(out):
                    return str(path)
            return out
        except Exception:
            return str(path)
    return str(path)


# startfast-1218: the pack's picture folders are read once per session (one directory read each, no stat per file):
# family() used to glob every family folder and stat every candidate (about 0.15 s of each start). The pack folders do
# not change while FreeCAD runs; a new pack or theme reads them again. Mod/FreeWorks IconFolderIndex (default on).
_LISTS = {}
_SIZED = {}


def _folder_index_on():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("IconFolderIndex", True)
    except Exception:
        return True


_INDEX = [None]


def _listing(folder):
    """{entry name: is a folder} of folder, read once; {} when it is not there."""
    key = str(folder)
    got = _LISTS.get(key)
    if got is None:
        got = {}
        try:
            import os
            with os.scandir(key) as it:
                for entry in it:
                    try:
                        got[entry.name] = entry.is_dir()
                    except OSError:
                        got[entry.name] = False
        except OSError:
            pass
        _LISTS[key] = got
    return got


def _is_dir(folder):
    if _INDEX[0] is None:
        _INDEX[0] = _folder_index_on()
    if not _INDEX[0]:
        return folder.is_dir()
    return bool(_listing(folder.parent).get(folder.name))


def _sized_pngs(folder):
    """[(size, path)] of the <size>.png files in folder (any order), as folder.glob("*.png") found them."""
    if _INDEX[0] is None:
        _INDEX[0] = _folder_index_on()
    out = []
    if _INDEX[0]:
        key = _SIZED.get(folder)
        if key is not None:
            return key
        base = str(folder)
        sep = "/" if "/" in base else "\\"
        for name, is_dir in _listing(folder).items():
            if not is_dir and name.endswith(".png"):
                try:
                    out.append((int(name[:-4]), base + sep + name))     # a plain path: str(Path) was most of the time
                except ValueError:
                    continue
        _SIZED[folder] = out
        return out
    for item in folder.glob("*.png"):
        try:
            out.append((int(item.stem), item))
        except ValueError:
            continue
    return out


def family(name, large=False):
    """Multi-size QIcon for one SolidWorks icon family (20, 32, 40, 64, ... px files).
    large (welcomefit-1120): a big picture (Welcome and New tiles, 48-100 px): in a dark theme every size is
    turned light, not only the button sizes up to DARK_MAX_PX, so the tile stays sharp at 150-175 %.
    A path to a picture file is loaded as it is (the 3D Slicer tab's slicer and tool icons)."""
    if name and name.lower().endswith((".svg", ".png")):
        own = _pack_for_drawn(name)       # v2audit-1127: an old drawn SVG the V2 pack now has, themed
        if own:
            return family(own, large)
        icon = _cache.get(name)
        if icon is None:
            icon = _cache[name] = QtGui.QIcon(str(_selected_drawing(Path(name))))
        return icon
    if not name:
        return QtGui.QIcon()
    shaded = _shaded_view(name)
    if shaded is not None:
        return shaded
    if native_style() and name != "FLYOUT_ADD_INS":
        native = _native_family(name)
        if native is not None:
            return native
    name = fwv2(name)
    if _FAMILY_ROOT is None:
        # drawnfb-1127 (Menus): no icon pack (a public install has none): the drawn set straight away. Before, this
        # returned an empty icon, so the drawn <FAMILY>.svg pictures were only ever reached with a pack installed,
        # and 26 CommandManager buttons, about 130 menu rows and every PM_/tab family painted nothing or initials.
        key = "nopack:" + name
        icon = _cache.get(key)
        if icon is None:
            icon = _cache[key] = _family_fallback(name)
        return icon
    dark = _dark()
    key = (name + ("|dark|large" if large else "|dark")) if dark else name
    icon = _cache.get(key)
    if icon is None and name == "PM_HELP" and _pack == iconpacks.CLASSIC:
        # V2's dedicated panel file is a faint question mark at 16 px
        # only. Its regular Help family has the circular outline and
        # authored dark artwork up to 128 px. Leave toolbar Help alone.
        source = family("STANDARD_HELP", large)
        if not source.isNull():
            try:
                from .chrome import trimmed
                icon = trimmed(source, fill=0.90)
            except ImportError:
                icon = source
            if authored(source):
                _authored.add(icon.cacheKey())
            _cache[key] = icon
    if icon is None:
        icon = QtGui.QIcon()
        folder = _FAMILY_ROOT / "png" / name
        own = dark_folder(name) if dark else None
        if own is not None:
            # darkpack-1127: the pack's own dark artwork (icons/dark/png/<family>) is used as drawn, every size;
            # before, Dark always lifted the Light files (adapt_for_dark), so the authored dark pictures (the
            # dark-housing Rebuild traffic light) were never shown
            for size, item in _sized_pngs(own):
                icon.addFile(str(item), QtCore.QSize(size, size))
            if not icon.isNull():
                _authored.add(icon.cacheKey())
                _cache[key] = icon
                return icon
        if _is_dir(folder):
            files = _sized_pngs(folder)
            for size, item in sorted(files):
                if dark and (large or size <= DARK_MAX_PX):
                    pix = dark_pixmap(str(item))
                    if pix is not None:
                        icon.addPixmap(pix)
                        continue
                if not dark or large or size <= DARK_MAX_PX:
                    icon.addFile(str(item), QtCore.QSize(size, size))
        if icon.isNull():
            icon = _family_fallback(name)
        _cache[key] = icon
    return icon


def _shaded_view(name, command=None):
    """viewicons-1218: the Recolored choice's standard views as SOLIDWORKS draws them (the face the view shows
    filled in); None for every other family, the other icon choices, or with ShadedViewIcons off. command: a
    catalog key; only the view commands themselves (Orthographic borrows the Front family and keeps its own)."""
    if _pack != iconpacks.RECOLORED or not name.startswith("VIEWORIENT_"):
        return None
    from . import viewicons
    if name not in viewicons.NAMES or not viewicons.on():
        return None
    if command is not None and command not in viewicons.KEYS:
        return None
    dark = _dark()
    key = ("shaded view", name, dark)
    icon = _cache.get(key)
    if icon is None:
        icon = viewicons.icon(name, dark)
        if icon is None:
            return None
        if dark:
            _authored.add(icon.cacheKey())     # drawn for the dark panes: not lifted again
        _cache[key] = icon
    return icon


def _shaded_native(command):
    """viewicons r2: the cube for one of FreeCAD's view commands (Std_ViewFront ...) or SWStyle_Standard*, else None."""
    if _pack != iconpacks.RECOLORED or not command.startswith(("Std_View", "SWStyle_Standard")):
        return None
    from . import viewicons
    name = viewicons.NATIVES.get(command)
    return _shaded_view(name) if name else None


# drawnfam-1119: a family the pack lacks falls back to a pack family of the same picture, then to FreeWorks'
# drawn set (resources/icons-drawn/<FAMILY>.svg, or the FW_<key> drawing of that command), so a PropertyManager
# header or button asking for it is never empty
PACK_ALIAS = {"REFGEO_MATE_REFERENCE": "REFGEO_MATE_REF", "CURVES_THROUGH_XYZ_POINTS": "FW_CurveThroughXYZPoints",
              "TABLES_BOM": "ASSEMBLIES_BOM", "SURFACES_EXTEND_SURFACE": "FW_ExtendSurface",
              "SURFACES_FILLED_SURFACE": "FW_FilledSurface", "SURFACES_FLATTEN": "FW_SurfaceFlatten",
              "FEATURES_REPLACE_FACE": "FW_ReplaceFace",
              "SKETCH_MIDPOINT_LINE": "SKETCH_MIDPT_LINE"}      # icons-exact-1122b: the pack names this picture MIDPT
DRAWN_ALIAS = {"SURFACES_CHAMFER": "FW_SurfaceChamfer", "SURFACES_EXTEND_SURFACE": "FW_ExtendSurface",
               "SURFACES_FILLED_SURFACE": "FW_FilledSurface", "SURFACES_FLATTEN": "FW_SurfaceFlatten",
               "FEATURES_REPLACE_FACE": "FW_ReplaceFace"}


def _family_fallback(name):
    other = PACK_ALIAS.get(name)
    if other and other != name:
        icon = family(other)
        if not icon.isNull():
            return icon
    path = _selected_drawing(iconpacks.RESOURCES / "icons-drawn" / ("%s.svg" % DRAWN_ALIAS.get(name, name)))
    return QtGui.QIcon(str(path)) if path.is_file() else QtGui.QIcon()


# ---------------------------------------------------------------- the dark themes
# SolidWorks' Background: Dark redraws its icons light (white outlines, the colours kept). The pack's
# pictures are drawn for a light pane: their near-black outlines and marks vanish on #494949. In a
# dark theme the dark, grey (unsaturated) pixels are turned light; coloured fills stay as they are.
DARK_MAX_PX = 64                  # larger sizes are not used on buttons; leaving them out keeps start-up quick
DARK_LUM = 110                    # pixels darker than this, and grey, are outlines and marks
DARK_SAT = 0.35
DARK_DEEP = 60                    # darker than this, whatever the colour: an outline too


def _dark():
    try:
        from . import style
        return style.dark()
    except Exception:
        return False


# darkpack-1127: the pack's authored dark set (icons/dark/png/<family>/<size>.png, icons/dark/fc/<FreeCAD name>)
_authored = set()


def dark_folder(name):
    """The family's folder in the pack's dark set, or None (then Dark lifts the Light files as before)."""
    if not name or _FAMILY_ROOT is None:
        return None
    folder = _FAMILY_ROOT / "dark" / "png" / name
    if name == "QS_QUADRANT" and _pack == iconpacks.CLASSIC:
        # The white fill on the dark Quick Snap tile obscures the point
        # at small sizes. V2 also has an outline with all four points.
        outline = folder.parent / "FW_TDX_Quadrants"
        if (outline / "20.png").is_file() and (outline / "64.png").is_file():
            return outline
    return folder if _is_dir(folder) else None


def dark_fc_text():
    """The dark set's FreeCAD-name folder, or "" when the pack has none."""
    if _ROOT is None:
        return ""
    folder = _ROOT / "dark" / "fc"
    return folder.as_posix() if folder.is_dir() else ""


def authored(icon):
    """True for an icon family() took from the dark set: it is drawn for the dark panes already, so
    style.readable_pixmap must not lift it again (that turned the near-black housings light)."""
    try:
        return icon is not None and icon.cacheKey() in _authored
    except Exception:
        return False


def adapt_for_dark(image):
    """A copy of the QImage with its dark grey ink made light (alpha and colours kept)."""
    try:
        import numpy as np
    except Exception:
        return image
    img = image.convertToFormat(QtGui.QImage.Format_ARGB32)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    if w == 0 or h == 0:
        return img
    a = np.frombuffer(img.constBits(), np.uint8, count=img.sizeInBytes()).reshape(h, bpl // 4, 4)[:, :w, :].copy()
    b, g, r, alpha = (a[:, :, i].astype(np.int32) for i in range(4))
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    lum = (r * 30 + g * 59 + b * 11) // 100
    sat = (mx - mn) / np.maximum(mx, 1)
    ink = (alpha > 0) & (lum < DARK_LUM) & (sat < DARK_SAT)
    light = np.clip(235 - lum * 6 // 10, 0, 255)
    # very dark coloured outlines (navy, dark red) keep their hue, lifted three quarters to white
    deep = (alpha > 0) & (lum < DARK_DEEP) & ~ink
    for i, c in enumerate((b, g, r)):
        lifted = c + (255 - c) * 3 // 4
        a[:, :, i] = np.where(ink, light, np.where(deep, lifted, a[:, :, i]))
    out = QtGui.QImage(a.tobytes(), w, h, w * 4, QtGui.QImage.Format_ARGB32)
    return out.copy()


def dark_pixmap(path):
    try:
        img = QtGui.QImage(path)
        if img.isNull():
            return None
        return QtGui.QPixmap.fromImage(adapt_for_dark(img))
    except Exception:
        return None


def _selected_drawing(path):
    if path.parent.name == "icons-drawn":
        own = _DRAWN / path.name
        if own.is_file():
            return own
    return path


# v2last-1127: the add-on's own drawing folders and the V2 family prefix that replaces each
_V2_FOLDERS = {"slicer": "FW_SLICER_", "ink": "FW_INK_", "extapps": "FW_EXTAPP_"}


def _pack_for_drawn(path):
    """v2audit-1127: the pack family that replaces resources/icons-drawn/<NAME>.svg, or "".
    v2last-1127: also resources/simicons/<key>.svg (FW_<key>; MOTION_ and FW_ names as they are) and
    resources/slicer|ink|extapps/<name>.svg (FW_SLICER_/FW_INK_/FW_EXTAPP_<name>)."""
    try:
        p = __import__("pathlib").Path(path)
        if _FAMILY_ROOT is None or p.suffix.lower() != ".svg":
            return ""
        folder = p.parent.name
        if folder == "icons-drawn":
            fam = p.stem
        elif folder == "simicons":
            fam = p.stem if p.stem.startswith(("FW_", "MOTION_")) else "FW_" + p.stem
        elif folder in _V2_FOLDERS and p.parent.parent.name == "resources":
            fam = _V2_FOLDERS[folder] + "".join(ch if ch.isalnum() else "_" for ch in p.stem)
        else:
            return ""
        return fam if (_FAMILY_ROOT / "png" / fwv2(fam)).is_dir() else ""
    except Exception:
        return ""


def v2_file(path):
    """v2last-1127: a file for a FreeCAD command Pixmap: the V2 family's PNG for this theme when the pack replaces
    this drawing, else the drawing itself."""
    fam = _pack_for_drawn(path)
    fallback = str(_selected_drawing(Path(path)))
    return pixmap_path(fam, fallback) if fam else fallback


# v2audit-1127: commands whose V2 picture is a pack family of another name
DRAWN_V2 = {"EditComponent": "ASSEMBLIES_EDIT_COMPONENT", "ExplodedView": "ASSEMBLIES_EXPLODED_VIEW",
            "ExplodeLineSketch": "ASSEMBLIES_EXPLODE_LINE_SKETCH", "AsmHoleSeries": "FEATURES_HOLE_SERIES"}


def drawn(key):
    """FreeWorks' own SolidWorks-style picture for a command the pack has none for:
    resources/icons-drawn/FW_<key>.svg (drawnicons-1119; a set of its own, so it can be swapped later).
    v2audit-1127: the V2 pack's FW_<key> family first when it has one (both themes)."""
    own = DRAWN_V2.get(key, "FW_%s" % key)
    if _FAMILY_ROOT is not None and (_FAMILY_ROOT / "png" / fwv2(own)).is_dir():
        return family(own)
    name = "drawn:" + str(key)
    icon = _cache.get(name)
    if icon is None:
        path = _selected_drawing(iconpacks.RESOURCES / "icons-drawn" / ("FW_%s.svg" % key))
        icon = _cache[name] = QtGui.QIcon(str(path)) if path.is_file() else QtGui.QIcon()
    return icon


_painted = {}


def paints(icon):
    """True when the icon draws something (a QIcon from a missing file is not null but empty)."""
    if icon is None or icon.isNull():
        return False
    key = icon.cacheKey()
    if key not in _painted:
        if len(_painted) > 4000:
            _painted.clear()
        img = icon.pixmap(24, 24).toImage()
        _painted[key] = any(img.pixelColor(x, y).alpha() > 0
                            for y in range(0, img.height(), 2) for x in range(0, img.width(), 2))
    return _painted[key]


def initials(label):
    """Neutral stand-in picture: a rounded grey tile with up to two initials of the command's name."""
    words = [w for w in label.replace("/", " ").replace("-", " ").split() if w[:1].isalnum()]
    text = "".join(w[0] for w in words[:2]).upper() or "?"
    key = "initials:" + text
    icon = _cache.get(key)
    if icon is None:
        icon = QtGui.QIcon()
        for size in (16, 20, 24, 32, 40, 64):
            pix = QtGui.QPixmap(size, size)
            pix.fill(QtCore.Qt.transparent)
            p = QtGui.QPainter(pix)
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            p.setPen(QtGui.QPen(QtGui.QColor("#5a6470"), max(1.0, size / 20.0)))
            p.setBrush(QtGui.QColor("#d9dee4"))
            r = QtCore.QRectF(0.5, 0.5, size - 1, size - 1).adjusted(size * .08, size * .08, -size * .08, -size * .08)
            p.drawRoundedRect(r, size * .15, size * .15)
            font = p.font()
            font.setBold(True)
            font.setPixelSize(max(6, int(size * (.42 if len(text) > 1 else .55))))
            p.setFont(font)
            p.setPen(QtGui.QColor("#2b3540"))
            p.drawText(r, QtCore.Qt.AlignCenter, text)
            p.end()
            icon.addPixmap(pix)
        _cache[key] = icon
    return icon


def has(name):
    return not family(name).isNull()


def command_icon(cmd, native_action=None):
    if cmd.icon == "FLYOUT_ADD_INS":
        return family(cmd.icon)
    shaded = _shaded_view(cmd.icon or "", getattr(cmd, "key", ""))
    if shaded is not None:
        return shaded
    if native_style():
        for name in cmd.natives:
            icon = _native_command_icon(name)
            if icon is not None:
                return icon
        if (native_action is not None and not native_action.objectName().startswith(("SWStyle_", "FreeWorks_"))
                and paints(native_action.icon())):
            return native_action.icon()
    icon = family(cmd.icon) if cmd.icon else QtGui.QIcon()
    if icon.isNull() and native_action is not None:
        icon = native_action.icon()
    return icon


def install_freecad_overrides():
    """Put the private FreeCAD-name overrides first on the 'icons' search path.

    FreeCAD's BitmapFactory tries 'icons:<name>' (no extension) and then
    'icons:<name>.svg' before its built-in resources, so files in this folder
    replace command, tree and view icons by name. It must run before the icons
    are first loaded, i.e. from InitGui.
    """
    _schedule_command_icons()
    if not _dark_names.get("follows"):
        from . import style
        style.signals.theme_changed.connect(_theme_icons)
        _dark_names["follows"] = True
    remove_freecad_overrides()
    if stock() or _cmd_icons.get("classic"):
        return False
    if _ROOT is None:
        return False
    folder = _ROOT / "fc"
    if not folder.is_dir():
        return False
    text = folder.as_posix()
    first = [text]
    if _dark():
        dark = "" if native_style() else dark_names_folder()
        if dark:
            build_dark_names(pack_only=True)        # the pack's own names now, FreeCAD's in the background
            first = [dark, text]
            _later_dark_names()
        own = dark_fc_text()                # darkpack-1127: the authored dark FreeCAD names come first
        if own:
            first = [own] + first
    paths = list(QtCore.QDir.searchPaths("icons"))
    _installed_paths.update(first)
    QtCore.QDir.setSearchPaths("icons", first + [item for item in paths if item not in _installed_paths])
    return True


# ---------------------------------------------------------------- icons FreeCAD loads by name, in dark
# FreeCAD's BitmapFactory looks for "icons:<name>" before its built-in pictures, so a folder first on
# that search path replaces the tree, view and command icons FreeCAD itself loads. In a dark theme
# that folder holds light-ink copies (adapt_for_dark) of the pack's fc/ icons and of FreeCAD's own
# built-in icons (:/icons), as 64 px PNG files named like the icon. The pack's are made at start;
# FreeCAD's in small batches once the window is idle (and again after a workbench brings new ones).
DARK_NAMES_PX = 64
_dark_names = {"queue": None, "timer": None}


def _dark_dir_text():
    try:
        import FreeCAD as App
        import os
        return os.path.join(App.getUserCachePath(), "FreeWorksDarkIcons", _pack, "_names").replace("\\", "/")
    except Exception:
        return ""


# look audit VC-1 (11-26): FreeCAD loads its 3D view cursors by name too (cursor-pan, cursor-zoom ...).
# A light copy of one is a PNG that FreeCAD's cursor loader reads as an empty picture, so in a dark
# theme the Ctrl/Shift + middle-drag pan and zoom cursors were invisible. Cursors keep FreeCAD's own
# drawing (a white arrow with a black rim reads on any background): no copies, old ones removed.
def _dark_skip(name):
    return name.lower().startswith("cursor-")


def _drop_dark_cursors(folder):
    import os
    if _dark_names.get("cursors_dropped") == folder:
        return
    _dark_names["cursors_dropped"] = folder
    try:
        for f in os.listdir(folder):
            if _dark_skip(f):
                os.remove(os.path.join(folder, f))
    except OSError:
        pass


def dark_names_folder():
    import os
    text = _dark_dir_text()
    if not text:
        return ""
    try:
        os.makedirs(text, exist_ok=True)
    except OSError:
        return ""
    _drop_dark_cursors(text)
    return text


def _write_dark(name, image, folder):
    import os
    if image.isNull() or _dark_skip(name):
        return False
    out = os.path.join(folder, name)
    return adapt_for_dark(image).save(out, "PNG")


def _stamp(folder):
    """The FreeCAD version and the pack's newest fc/ file: when either changes the copies are remade."""
    import os
    try:
        import FreeCAD as App
        version = ".".join(App.Version()[:4])
    except Exception:
        version = "?"
    newest = 0
    pack = _ROOT / "fc" if _ROOT is not None else None
    if pack is not None and pack.is_dir():
        newest = max([int(f.stat().st_mtime) for f in pack.iterdir()] or [0])
    return "%s|%d" % (version, newest)


def build_dark_names(pack_only=False):
    """Writes the light copies; returns how many were written (the pack's names always, FreeCAD's
    built-in ones unless pack_only). Copies already there and current are kept."""
    import os
    folder = dark_names_folder()
    if not folder:
        return 0
    stamp_file = os.path.join(folder, ".stamp")
    stamp = _stamp(folder)
    try:
        old = open(stamp_file).read()
    except OSError:
        old = ""
    fresh = old != stamp
    written = 0
    pack = _ROOT / "fc" if _ROOT is not None else None
    if pack is not None and pack.is_dir():
        for f in sorted(pack.iterdir()):
            name = f.name[:-4] if f.name.lower().endswith((".svg", ".png")) else f.name
            if not name or name.startswith("."):
                continue
            if not fresh and os.path.isfile(os.path.join(folder, name)):
                continue
            image = QtGui.QIcon(str(f)).pixmap(DARK_NAMES_PX, DARK_NAMES_PX).toImage()
            written += bool(_write_dark(name, image, folder))
    if fresh:
        try:
            with open(stamp_file, "w") as fh:
                fh.write(stamp)
        except OSError:
            pass
        _dark_names["fresh"] = True
    if not pack_only:
        written += _queue_builtin(folder, run_all=True)
    return written


def _builtin_names():
    """(name, resource path) of FreeCAD's built-in icons, the top folder first (as the search path)."""
    seen = {}
    it = QtCore.QDirIterator(":/icons", QtCore.QDirIterator.Subdirectories)
    paths = []
    while it.hasNext():
        paths.append(it.next())
    paths.sort(key=lambda p: (p.count("/"), p))
    for p in paths:
        base = p.rsplit("/", 1)[-1]
        if not base.lower().endswith((".svg", ".png")):
            continue
        name = base[:-4]
        if name not in seen:
            seen[name] = p
    return list(seen.items())


def _queue_builtin(folder, run_all=False):
    """Queue missing dark icons for an idle timer, or generate them immediately when requested."""
    import os
    pack = _ROOT / "fc" if _ROOT is not None else None
    have_pack = set()
    if pack is not None and pack.is_dir():
        have_pack = {f.name[:-4] if f.name.lower().endswith((".svg", ".png")) else f.name for f in pack.iterdir()}
    todo = [(n, p) for n, p in _builtin_names()
            if n not in have_pack and not _dark_skip(n) and not os.path.isfile(os.path.join(folder, n))]
    if run_all:
        n = 0
        for name, path in todo:
            n += bool(_write_dark(name, QtGui.QIcon(path).pixmap(DARK_NAMES_PX, DARK_NAMES_PX).toImage(), folder))
        return n
    _dark_names["queue"] = todo
    return len(todo)


def _tick():
    from time import monotonic

    from . import docgen

    if docgen.interacting():
        return
    queue = _dark_names.get("queue") or []
    deadline = monotonic() + .006
    folder = dark_names_folder()
    while queue and monotonic() < deadline:
        name, path = queue.pop()
        try:
            _write_dark(name, QtGui.QIcon(path).pixmap(DARK_NAMES_PX, DARK_NAMES_PX).toImage(), folder)
        except Exception:
            continue
    if not queue and _dark_names.get("timer") is not None:
        _dark_names["timer"].stop()


def _later_dark_names():
    """FreeCAD's own icons, in batches once the window is up; again when a workbench is activated
    (its icons are registered then)."""
    def start(*_args):
        if native_style() or _cmd_icons.get("classic") or not _dark():
            return
        from . import docgen

        if docgen.interacting():
            QtCore.QTimer.singleShot(400, start)
            return
        folder = dark_names_folder()
        if not folder or not _queue_builtin(folder):
            return
        timer = _dark_names.get("timer")
        if timer is None:
            timer = _dark_names["timer"] = QtCore.QTimer()
            timer.setInterval(30)
            timer.timeout.connect(_tick)
        timer.start()
    QtCore.QTimer.singleShot(4000, start)
    try:
        import FreeCADGui as Gui
        mw = Gui.getMainWindow()
        if mw is not None and not _dark_names.get("hooked"):
            mw.workbenchActivated.connect(lambda *_a: QtCore.QTimer.singleShot(1500, start))
            _dark_names["hooked"] = True
    except Exception:
        pass


# icons-exact-1122b: our own commands (FreeWorks_*, SWStyle_*) are registered with a stock FreeCAD icon in places
# (Insert Spline Point and other spline tools in drawsketchmore.py / sketch3d.py); once every command is there the picture
# the catalog gives (pack, else FW_<key>, else our drawn one) is put on their actions, as drawings.drawn_command_icons does for Draw*.
_cmd_icons = {"timer": False, "hooked": False, "ticks": 0}
NATIVE_OWNER = {"Sketcher_BSplineInsertKnot": "InsertSplinePoint"}


def _registered_commands():
    try:
        import FreeCADGui as Gui
        return frozenset(Gui.listCommands())
    except Exception:
        return None


def _command_pictures(registered=None):
    """{command name: QIcon}: the pack's picture for a catalog command, else its FW_<key>, else our drawn one. Our own
    commands (FreeWorks_*, SWStyle_*) always; FreeCAD's own natives only for a command with no pack picture (first catalog entry wins)."""
    from . import catalog
    # Icons already live in _cache. Reuse the name map only while the
    # catalog, theme, pack and loaded commands are unchanged. Workbenches
    # can register their commands long after the start-up window opens.
    try:
        if registered is None:
            registered = _registered_commands()
        stamp = ((_generation, _pack, _dark(), tuple(NATIVE_OWNER.items()), registered)
                 if registered is not None else None)
    except Exception:
        stamp = None
    key = ("catalog command pictures",)
    entry = _cache.get(key)
    if stamp is not None and entry and entry[0] is catalog.ALL and entry[1] == stamp:
        return entry[2].copy()
    out = {}
    owners = {}
    for cmd in catalog.ALL:
        for x in cmd.natives:
            owners.setdefault(x, []).append(cmd.key)
    for cmd in catalog.ALL:
        try:
            pic = family(cmd.icon) if cmd.icon else QtGui.QIcon()
            if not paints(pic):
                pic = family("FW_" + cmd.key)
            if not paints(pic):
                pic = drawn(cmd.key)
            if not paints(pic):
                continue
            names = [x for x in cmd.natives if x.startswith(("FreeWorks_", "SWStyle_"))]
            names += ["FreeWorks_" + cmd.key, "FreeWorks_Draw" + cmd.key, "FreeWorks_Sketch3D" + cmd.key]
            if cmd.key == "AddonManager":
                names.extend(("SWStyle_AddIns", "Std_AddonMgr"))
            # icons-exact-1122f: FreeCAD's own command (menus) shows this command's picture, pack first. A native that several
            # catalog commands list (Sketcher_BSplineInsertKnot) goes to the owner named in NATIVE_OWNER, else it is left alone.
            for x in cmd.natives:
                if native_style() or x in names or x.startswith(("FreeWorks_", "SWStyle_")):
                    continue
                boss = NATIVE_OWNER.get(x)
                if (boss == cmd.key) or (boss is None and len(owners.get(x, ())) == 1):
                    names.append(x)
            for name in names:
                out.setdefault(name, pic)
            for name in cmd.natives:            # viewicons r2: FreeCAD's own view commands get the cubes too
                shaded = _shaded_native(name)
                if shaded is not None:
                    out.setdefault(name, shaded)
        except Exception:
            stamp = None  # A transient failure must not poison later retries.
            continue
    if stamp is not None:
        _cache[key] = (catalog.ALL, stamp, out.copy())
    return out


MENU_TITLES = ("Spline Tools", "Sketch Tools", "Sketch Entities")


def _label_pictures():
    """{catalog label: QIcon} for the commands that have a picture, pack first."""
    from . import catalog
    # Catalog artwork belongs to the same generation as the family cache.
    # Revisit the live menu actions each time, keeping no menu references.
    key = ("catalog label pictures",)
    stamp = (_generation, _pack, _dark())
    entry = _cache.get(key)
    if entry and entry[0] is catalog.ALL and entry[1] == stamp:
        return entry[2].copy()
    out = {}
    for cmd in catalog.ALL:
        try:
            pic = family(cmd.icon) if cmd.icon else QtGui.QIcon()
            if not paints(pic):
                pic = family("FW_" + cmd.key)
            if not paints(pic):
                pic = drawn(cmd.key)
            if paints(pic):
                out.setdefault(cmd.label.replace("&", "").rstrip("."), pic)
        except Exception:
            stamp = None
            continue
    if stamp is not None:
        _cache[key] = (catalog.ALL, stamp, out.copy())
    return out


def _menu_icons_once(bar=None, pending=None):
    """icons-exact-1122h: Tools > Spline Tools / Sketch Tools / Sketch Entities keep FreeCAD's picture on their entries. Walks the menu
    bar's own menus (reachable from the window, no findChildren, no signal hooks, nothing kept) a single time and gives each entry named
    like a catalog command that command's picture. Set FREEWORKS_NO_MENUICONS=1 to skip it. Returns the number of entries changed."""
    import os
    if native_style() or os.environ.get("FREEWORKS_NO_MENUICONS") or _cmd_icons.get("menus_busy"):
        return 0
    _cmd_icons["menus_busy"] = True
    n = 0
    try:
        if bar is None:
            import FreeCADGui as Gui
            mw = Gui.getMainWindow()
            bar = mw.menuBar() if mw is not None else None
            if bar is None:
                return 0
        labels = None
        stack = [(a.menu(), False) for a in bar.actions() if a.menu() is not None]
        seen = 0
        while stack and seen < 400:
            menu, inside = stack.pop()
            seen += 1
            for a in list(menu.actions()):
                sub = a.menu()
                text = a.text().split("\t")[0].replace("&", "").rstrip(".").strip()
                if sub is not None:
                    stack.append((sub, inside or text in MENU_TITLES))
                elif inside:
                    if labels is None:
                        labels = _label_pictures()
                    pic = labels.get(text)
                    if pic is not None:
                        _keep_action(a.objectName(), a)
                        _assign_icon(a, pic, pending)
                        n += 1
    except Exception:
        pass
    finally:
        _cmd_icons["menus_busy"] = False
    return n


def apply_command_icons(pending=None):
    """icons-exact-1122d: puts those pictures on the commands' actions, and on every action of that object name in the window
    (menus hold the command's own action, a copy keeps its object name). Retried a few times while the workbenches load."""
    n = 0
    try:
        import FreeCADGui as Gui
        registered = _registered_commands()
        pics = _command_pictures(registered)
    except Exception:
        return 0
    action_type = getattr(QtGui, "QAction", None)
    if action_type is None:
        from PySide import QtWidgets
        action_type = QtWidgets.QAction
    by_name = {}
    try:
        mw = Gui.getMainWindow()
        for a in (mw.findChildren(action_type) if mw is not None else ()):
            by_name.setdefault(a.objectName(), []).append(a)
    except Exception:
        pass
    for name, pic in pics.items():
        try:
            # Most catalog aliases have no registered FreeCAD command.
            # A menu copy can still exist by object name, even during unload.
            acts = list(by_name.get(name, ()))
            if (registered is None or name in registered) and (not by_name or name in by_name):
                try:            # iconleak r1: a command with no action under the window has none to give (getAction leaks)
                    c = Gui.Command.get(name)
                    if c is not None:
                        for a in (c.getAction() or ()):
                            if a not in acts:
                                acts.append(a)
                except Exception:
                    pass
            for a in acts:
                if not _keep_action(name, a):
                    continue
                _assign_icon(a, pic, pending)
                n += 1
        except Exception:
            continue
    return n


def _cmd_tick():
    # icons-refresh-1126: was a second _tick, which replaced the dark-names one above, so the 30 ms dark-names timer ran
    # this (a full apply every 30 ms, for ever, in Dark) and the dark FreeCAD icons were never written.
    _cmd_icons["ticks"] += 1
    if not _cmd_icons.get("classic"):
        _prune_actions()
        apply_command_icons()
    if _cmd_icons["ticks"] < 12:
        QtCore.QTimer.singleShot(5000, _cmd_tick)


# icons-refresh-1126: FreeCAD's own picture of each action we give ours, kept the first time it is seen (before ours goes
# on), so the classic FreeCAD interface gets them back; and the pictures put on again after a live Light/Dark switch.
_originals = {"by_ptr": {}}


try:
    from shiboken6 import isValid as _action_alive
except ImportError:
    try:
        from shiboken2 import isValid as _action_alive
    except ImportError:
        def _action_alive(action):
            try:
                action.objectName()
                return True
            except (AttributeError, RuntimeError):
                return False


def _prune_actions():
    """Qt deletes workbench actions even when the original-icon map still owns their wrappers."""
    kept = _originals["by_ptr"]
    for key in [k for k, (_, action, _) in kept.items() if not _action_alive(action)]:
        kept.pop(key, None)


def _pointer(action):
    try:
        import shiboken6
        return shiboken6.getCppPointer(action)[0]
    except Exception:
        try:
            import shiboken2
            return shiboken2.getCppPointer(action)[0]
        except Exception:
            return id(action)


def _keep_action(name, action):
    # A preceding action's changed signal can delete another one in this batch.
    if not _action_alive(action):
        return False
    key = _pointer(action)
    kept = _originals["by_ptr"]
    if key not in kept or kept[key][1] is not action:
        kept[key] = (name, action, action.icon())
    return True


def _actions_for(names):
    """The actions apply_command_icons() gives a picture to: the command's own and every action of that object name."""
    import FreeCADGui as Gui
    action_type = getattr(QtGui, "QAction", None)
    if action_type is None:
        from PySide import QtWidgets
        action_type = QtWidgets.QAction
    by_name = {}
    try:
        mw = Gui.getMainWindow()
        for a in (mw.findChildren(action_type) if mw is not None else ()):
            by_name.setdefault(a.objectName(), []).append(a)
    except Exception:
        pass
    out = []
    for name in names:
        acts = list(by_name.get(name, ()))
        try:
            c = Gui.Command.get(name)
            if c is not None:
                for a in (c.getAction() or ()):
                    if a not in acts:
                        acts.append(a)
        except Exception:
            pass
        out.extend((name, a) for a in acts)
    return out


def _apply_later():
    """2.5 s after each workbench switch. speed053c: skipped when nothing it reads changed since the last pass (same
    look, pack and theme, same commands, same actions in the window, each still showing the picture the pass left).
    A sketch opened and closed switches the workbench twice; each full pass cost 35-100 ms, which showed as a hitch
    while typing in the next page."""
    if _cmd_icons.get("classic"):
        return
    quiet = _quiet_refresh_on()
    if quiet and _cmd_icons.get("stamp") is not None and _refresh_stamp() == _cmd_icons["stamp"]:
        _cmd_icons["skipped"] = _cmd_icons.get("skipped", 0) + 1
        return
    refresh_command_icons()
    _cmd_icons["stamp"] = _refresh_stamp() if quiet else None


QUIET_REFRESH = "QuietPollers"


def _quiet_refresh_on():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(QUIET_REFRESH, True)
    except Exception:
        return True


def _let_go(found):
    try:
        from . import letgo
        letgo.let_go(found)
    except Exception:
        pass


def _refresh_stamp():
    """What refresh_command_icons() works from, or None when it cannot be read (then the pass runs)."""
    try:
        import FreeCADGui as Gui
        mw = Gui.getMainWindow()
        if mw is None:
            return None
        action_type = getattr(QtGui, "QAction", None)
        if action_type is None:
            from PySide import QtWidgets
            action_type = QtWidgets.QAction
        # r2 (review I1, I2): each action by C++ address AND object name, with the picture it shows now, so FreeCAD
        # changing the icon of an action that already exists (construction mode, the Arc/Circle dropdown keeping the
        # last sub-command's picture) also counts as a change and gets the full pass that puts ours back
        found = mw.findChildren(action_type)
        actions = frozenset((_pointer(a), a.objectName(), a.icon().cacheKey()) for a in found)
        _let_go(found)       # letgo-1218: only read here; don't leave a wrapper per action behind
        return (_generation, _pack, _dark(), native_style(), stock(), _registered_commands(), actions)
    except Exception:
        return None


def _assign_icon(action, icon, pending=None):
    if not _action_alive(action):
        return
    if pending is not None:
        pending[action] = icon
    elif action.icon().cacheKey() != icon.cacheKey():
        action.setIcon(icon)


def refresh_command_icons():
    """Refresh the current actions after a theme, pack or workbench change."""
    if not _cmd_icons["timer"] or _cmd_icons.get("classic"):
        return 0
    # A native command can have named artwork, a menu label picture and
    # a catalog override. Only expose the final picture to Qt and observers.
    pending = {}
    if native_style():
        _restore_actions(pending)
    if not stock():
        _apply_named_icons(pending)
        _menu_icons_once(pending=pending)
    count = apply_command_icons(pending)
    for action, icon in pending.items():
        try:
            _assign_icon(action, icon)
        except RuntimeError:
            continue  # another action's changed handler removed it
    return count


def classic_icons():
    """The classic FreeCAD interface (Feature-based interface off): FreeCAD's own pictures back on the actions we changed,
    and our name overrides off the search path. Menu entries renamed by the Tools menu pass keep ours until a restart."""
    _cmd_icons["classic"] = True
    n = _named_to_stock()
    remove_freecad_overrides()
    for key, (name, action, icon) in list(_originals["by_ptr"].items()):
        try:
            stock = _stock_icon(name)
            action.setIcon(stock if stock is not None else icon)
            n += 1
        except Exception:
            _originals["by_ptr"].pop(key, None)       # an action Qt has deleted
    return n


def _override_names():
    """The FreeCAD icon names our 'icons' search-path folders replace."""
    names = set()
    folders = [_ROOT / "fc", _ROOT / "dark" / "fc"] if _ROOT is not None else []
    dark = _dark_dir_text()
    if dark:
        from pathlib import Path
        folders.append(Path(dark))
    for folder in folders:
        try:
            names.update(p.stem for p in folder.iterdir())
        except Exception:
            pass
    return names


def _named_to_stock():
    """Actions that got our picture through the search path (view, display and standard commands): FreeCAD's resource
    picture back on them; ours is kept to put back when the Feature-based interface comes on again."""
    n = 0
    try:
        import FreeCADGui as Gui
        action_type = getattr(QtGui, "QAction", None)
        if action_type is None:
            from PySide import QtWidgets
            action_type = QtWidgets.QAction
        replaced = _override_names()
        kept = _originals.setdefault("named", {})
        mw = Gui.getMainWindow()
        for a in (mw.findChildren(action_type) if mw is not None else ()):
            name = a.objectName()
            if not name or name.startswith(("FreeWorks_", "SWStyle_")):
                continue
            try:
                c = Gui.Command.get(name)
                pixmap = _cmdinfo.info(c, name).get("pixmap", "") if c is not None else ""
            except Exception:
                continue
            if not pixmap or pixmap not in replaced or not _action_alive(a):
                continue
            stock = _stock_icon(name)
            if stock is None:
                continue
            kept[_pointer(a)] = (a, a.icon())
            a.setIcon(stock)
            n += 1
    except Exception:
        pass
    return n


def _named_back():
    for key, (action, icon) in list(_originals.get("named", {}).items()):
        try:
            action.setIcon(icon)
        except Exception:
            pass
    _originals["named"] = {}


def _stock_icon(name):
    """FreeCAD's built-in picture of one of its own commands (its resource, not the search path our override held when the
    action was first drawn), or None for our own commands and anything not found."""
    return _native_command_icon(name, stock_only=True)


def _native_command_icon(name, *, stock_only=False):
    if not name or name.startswith(("FreeWorks_", "SWStyle_")):
        return None
    try:
        import FreeCADGui as Gui
        c = Gui.Command.get(name)
        pixmap = _cmdinfo.info(c, name).get("pixmap", "") if c is not None else ""
        return native_resource(pixmap, stock_only=stock_only, use_v3=False)
    except Exception:
        pass
    return None


@lru_cache(maxsize=1)
def _recolored_palettes():
    import json

    source = iconpacks.RESOURCES / "icon-packs" / iconpacks.RECOLORED / "icons" / "COMMAND-MAP.json"
    try:
        matches = json.loads(source.read_text(encoding="utf-8"))["matched"]
    except (OSError, ValueError, KeyError):
        return {}
    palettes = {}
    for name, entry in matches.items():
        palettes.setdefault(entry["palette"], name)
    return palettes


@lru_cache(maxsize=1)
def _family_commands(_catalog_size):
    from . import catalog

    by_family = {}
    for command in catalog.ALL:
        by_family.setdefault(command.icon, []).extend(command.natives)
    return by_family


def _native_family(family):
    from . import catalog

    key = ("native family", family)
    if key in _cache:
        return _cache[key]
    for name in _family_commands(len(catalog.ALL)).get(family, ()):
        icon = _native_command_icon(name)
        if icon is not None:
            _cache[key] = icon
            return icon
    if _pack == iconpacks.RECOLORED:
        icon = native_resource(_recolored_palettes().get(family))
        if icon is not None:
            _cache[key] = icon
            return icon
    return None


_OBJECT_ICONS = {
    "Sketcher::SketchObject": "Sketcher_Sketch",
    "PartDesign::Plane": "PartDesign_Plane",
    "PartDesign::Line": "PartDesign_Line",
}


def object_icon(obj):
    """Selected artwork for a native object's named view-provider icon."""
    kind = getattr(obj, "TypeId", "")
    if kind.startswith(("PartDesign::", "Sketcher::", "Part::", "TechDraw::")):
        return native_resource(_OBJECT_ICONS.get(kind, kind.replace("::", "_")))
    return None


def _resource_paths(name, stem, filenames, dark, stock_only, use_v3):
    """Keep lookup order, but build fallback paths only when needed."""
    if _ROOT is not None and not stock_only and not stock():
        if dark:
            folder = _ROOT / "dark" / "fc"
            for file in filenames:
                yield str(folder / file)
            cache = "" if native_style() else _dark_dir_text()
            if cache:
                yield f"{cache}/{stem}"
        folder = _ROOT / "fc"
        for file in filenames:
            yield str(folder / file)
    builtin = name.rsplit("/", 1)[0] + "/" if "/" in name else ""
    for file in filenames:
        yield ":/icons/" + builtin + file
    if native_style() and not stock_only and use_v3 and _FAMILY_ROOT is not None:
        if dark:
            folder = _FAMILY_ROOT / "dark" / "fc"
            for file in filenames:
                yield str(folder / file)
        folder = _FAMILY_ROOT / "fc"
        for file in filenames:
            yield str(folder / file)


def native_resource(name, *, stock_only=False, use_v3=True):
    """Resolve the theme-selected file directly, bypassing FreeCAD's icon-name cache."""
    if not name:
        return None
    dark = _dark()
    key = ("native", name, stock_only, use_v3, dark)
    if key in _cache:
        return _cache[key]
    if name.startswith(":/icons/"):
        name = name.removeprefix(":/icons/")
    leaf = name.rsplit("/", 1)[-1]
    stem = leaf.rsplit(".", 1)[0] if leaf.lower().endswith((".png", ".svg")) else leaf
    filenames = (stem + ".svg", stem + ".png", stem)
    for path in _resource_paths(name, stem, filenames, dark, stock_only, use_v3):
        if QtCore.QFile.exists(path):
            icon = QtGui.QIcon(path)
            if paints(icon):
                if native_style() or (not stock_only and dark and not path.startswith(":/")):
                    _authored.add(icon.cacheKey())
                _cache[key] = icon
                return icon
    return None


def _apply_named_icons(pending=None):
    import FreeCADGui as Gui
    from PySide import QtWidgets

    window = Gui.getMainWindow()
    if window is None:
        return
    commands = set(Gui.listCommands())
    action_type = getattr(QtGui, "QAction", None) or QtWidgets.QAction
    replaced = _override_names()
    images = {}
    for action in window.findChildren(action_type):
        try:
            name = action.objectName()
            if name not in commands or name.startswith(("FreeWorks_", "SWStyle_")):
                continue
            if name not in images and _shaded_native(name) is not None:
                images[name] = _shaded_native(name)
            if name not in images:
                command = Gui.Command.get(name)
                pixmap = _cmdinfo.info(command, name).get("pixmap", "") if command else ""
                leaf = Path(pixmap).stem
                images[name] = native_resource(pixmap) if leaf in replaced else None
            image = images[name]
            if image is not None:
                _keep_action(name, action)
                _assign_icon(action, image, pending)
        except RuntimeError:
            continue


def _restore_actions(pending=None):
    for key, (name, action, original) in list(_originals["by_ptr"].items()):
        if not _action_alive(action):
            _originals["by_ptr"].pop(key, None)
            continue
        try:
            icon = _stock_icon(name)
            _assign_icon(action, original if icon is None else icon, pending)
        except RuntimeError:
            _originals["by_ptr"].pop(key, None)


def _theme_icons(*_args):
    global _generation
    _generation += 1
    _cache.clear()
    _painted.clear()
    _authored.clear()
    QtGui.QPixmapCache.clear()
    install_freecad_overrides()
    refresh_command_icons()


def switch_pack(pack):
    global _pack, _ROOT, _DRAWN, _FAMILY_ROOT
    if pack == _pack:
        return
    remove_freecad_overrides()
    _pack = pack
    _ROOT, _DRAWN = iconpacks.roots(pack)
    _FAMILY_ROOT = iconpacks.roots(iconpacks.V3)[0] if pack == iconpacks.RECOLORED else _ROOT
    _fwv2_map.clear()
    _LISTS.clear()
    _SIZED.clear()
    _dark_names["queue"] = None
    if _dark_names.get("timer") is not None:
        _dark_names["timer"].stop()
    _theme_icons()
    signals.changed.emit()


def freeworks_icons():
    """Feature-based interface on again: the overrides and our pictures back."""
    if not _cmd_icons.get("classic"):
        return 0
    _cmd_icons["classic"] = False
    install_freecad_overrides()
    _named_back()
    return refresh_command_icons()


def _menu_pass():
    if _cmd_icons.get("classic"):
        return
    _menu_icons_once()


def _schedule_command_icons():
    if _cmd_icons["timer"]:
        return
    _cmd_icons["timer"] = True
    QtCore.QTimer.singleShot(6000, _cmd_tick)
    QtCore.QTimer.singleShot(15000, _menu_pass)
    QtCore.QTimer.singleShot(40000, _menu_pass)
    try:
        import FreeCADGui as Gui
        mw = Gui.getMainWindow()
        if mw is not None and not _cmd_icons["hooked"]:
            mw.workbenchActivated.connect(_after_switch)
            _cmd_icons["hooked"] = True
    except Exception:
        pass


_switches = [0]     # speed053p: workbench switches seen; a pass from an older switch is left to the newer one's


def _after_switch(*_args):
    _switches[0] += 1
    seq = _switches[0]
    import time
    if seq == 1:
        _switches.append(time.monotonic())
    if time.monotonic() - _switches[1] < 8.0 and _start_when_quiet():     # FreeCAD's start-up switches (two on 26.3)
        _QuietStart(lambda: _apply_after_switch(seq))
        return
    QtCore.QTimer.singleShot(2500, lambda: _apply_after_switch(seq))


def _start_when_quiet():
    """startfast-1218: Mod/FreeWorks StartIconsWhenQuiet (default on). The first workbench switch is FreeCAD starting
    up; its pass waited a fixed 2.5 s, about 1.2 s after start-up's own work was over (the window then froze for the
    pass and only went quiet then). It now runs once the event loop has been quiet for 0.3 s (at least 0.5 s and at
    most 2.5 s after the switch). Later switches keep the 2.5 s wait (speed053p)."""
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("StartIconsWhenQuiet", True)
    except Exception:
        return False


class _QuietStart:
    """Calls then() once the event loop has had no turn slower than 40 ms for QUIET s (MIN..MAX s after it starts)."""
    STEP_MS, QUIET, MIN, MAX = 50, 0.3, 0.5, 2.5
    _live = []

    def __init__(self, then):
        import time
        self.then = then
        self.t0 = self.last = time.monotonic()
        self.quiet_from = None
        self.timer = QtCore.QTimer()
        self.timer.setInterval(self.STEP_MS)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        _QuietStart._live.append(self)

    def _stop(self):
        try:
            self.timer.stop()
            self.timer.timeout.disconnect(self._tick)
        except Exception:
            pass
        try:
            _QuietStart._live.remove(self)
        except ValueError:
            pass

    def _tick(self):
        import sys
        import time
        now = time.monotonic()
        late = now - self.last - self.STEP_MS / 1000.0
        self.last = now
        try:
            teardown = sys.modules.get(__package__ + ".teardown") if __package__ else None
            if teardown is not None and (teardown.closing() or teardown.quit_starting()):
                self._stop()
                return
        except Exception:
            pass
        if late > 0.04:
            self.quiet_from = None
        elif self.quiet_from is None:
            self.quiet_from = now
        waited = now - self.t0
        if waited >= self.MAX or (waited >= self.MIN and self.quiet_from is not None and now - self.quiet_from >= self.QUIET):
            self._stop()
            self.then()


def _apply_after_switch(seq):
    """speed053p: the pass 2.5 s after a workbench switch, unless another switch came since (its own pass follows
    2.5 s after it and reads the same state then). Opening a sketch and clicking Extrude within 2.5 s switched
    twice, and the first switch's pass (35-50 ms) landed between the Extrude page's dressing and its first paint."""
    if seq != _switches[0] and pm_open_quick():
        _cmd_icons["superseded"] = _cmd_icons.get("superseded", 0) + 1
        return
    _apply_later()


def pm_open_quick():
    """Mod/FreeWorks PMOpenQuick (default on, live): the speed053p changes (off = 1103g behaviour)."""
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("PMOpenQuick", True)
    except Exception:
        return True


def remove_freecad_overrides():
    if _installed_paths:
        current = [item for item in QtCore.QDir.searchPaths("icons") if item not in _installed_paths]
        QtCore.QDir.setSearchPaths("icons", current)
        _installed_paths.clear()

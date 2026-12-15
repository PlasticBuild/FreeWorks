# SPDX-License-Identifier: LGPL-2.1-or-later
"""Stable preference values and bundled paths for the icon choices."""

from . import paths


RECOLORED = "recolored"
V3 = "v3"
CLASSIC = "classic"
STOCK = "stock"
DEFAULT = RECOLORED
KEY = "IconPack"
CHOICES = (("Recolored FreeCAD", RECOLORED), ("Stock FreeCAD", STOCK),
           ("Icons V3 — fourth pass", V3), ("Icons V2 — classic", CLASSIC))
IDS = tuple(key for _, key in CHOICES)
_LEGACY_KEY = "Colors_Icon_color"
_LEGACY = {
    "Default": CLASSIC,
    "Classic": CLASSIC,
    "V2": CLASSIC,
    "FreeWorks V2": CLASSIC,
    "FreeWorks V2 Classic": CLASSIC,
    "FreeWorks V2 (Classic)": CLASSIC,
    "FreeWorks V2 — classic": CLASSIC,
    "Icons V2 — classic": CLASSIC,
    "FreeWorks Refined": V3,
    "FreeWorks V3 — fourth pass": V3,
    "Icons V3 — fourth pass": V3,
    "Color-Matched FreeCAD": RECOLORED,
    "Recolored FreeCAD": RECOLORED,
    "FreeCAD stock icons (next start)": STOCK,
    "FreeCAD stock icons": STOCK,
    "Stock FreeCAD": STOCK,
}
RESOURCES = paths.ADDON_DIR / "swstyle" / "resources"


def selection():
    params = paths.params()
    saved = params.GetString(KEY, "")
    if saved in IDS:
        return saved
    if saved == "refined":
        return V3
    legacy = params.GetGroup("Options").GetString(_LEGACY_KEY, "")
    return _LEGACY.get(legacy, DEFAULT)


def select(pack):
    if pack not in IDS:
        raise ValueError(f"Unknown icon pack {pack}")
    paths.params().SetString(KEY, pack)
    from . import icons
    icons.switch_pack(pack)


def roots(pack):
    """Return the selected native resources and their add-on SVG fallback."""
    classic_drawn = RESOURCES / "icons-drawn"
    classic = RESOURCES / "icons"
    classic = classic if (classic / "png").is_dir() else paths.icon_root()
    if pack == CLASSIC:
        return classic, classic_drawn
    v3 = RESOURCES / "icon-packs" / V3
    v3_icons = v3 / "icons"
    fallback = v3 / "icons-drawn" if v3_icons.is_dir() else classic_drawn
    if pack == RECOLORED:
        recolored = RESOURCES / "icon-packs" / RECOLORED / "icons"
        return (recolored if recolored.is_dir() else None), fallback
    return (v3_icons if v3_icons.is_dir() else classic), fallback

# SPDX-License-Identifier: LGPL-2.1-or-later
"""Surface textures of the common engineering materials, as SolidWorks shows a material's appearance.

FreeCAD's bundled material cards carry no texture, so a material applied in Edit Material showed only a flat
colour. The images in resources/materials/<slug>/ (colour map and OpenGL normal map, 512 px, all CC0: see
resources/materials/LICENSE.md) are matched here to the common names (material.COMMON), to FreeCAD's library
cards and to a few keywords of custom names. appeartex draws the colour map under the user's Body/Part images
(appeartex.material_settings), and appearance.paint gives the textured tip a look that keeps the material's
brightness (under_texture). The normal map is only exposed (normal_map) for the relief shader.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import collections
import os

import FreeCAD as App

FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "materials")

# One texture of a material: the image set, the real-world size in mm of one repeat of the image, and how the
# colour map is drawn. strength None: the image's own colour (woods: the photo is the colour, the look's diffuse
# goes white under it). A number: a grey relief taken from the image, that much deep (0..1), multiplied over the
# look's colour (metals, plastics, rubber, CFRP: the card's colour stays the colour, the image adds the grain).
# relief: where that grey comes from, "color" (the colour map's light and dark) or "normal" (the normal map lit
# from the upper left: the moulded grain of a textured plastic is only in its normal map, its colour map is
# blotches that read as dirt).
# depth: how deep the relief shader (relief.py) reads the normal map, 1 = as made.
Texture = collections.namedtuple("Texture", "slug tile strength relief depth", defaults=("color", 1.0))

# Brushed metals: fine, faint lines that show in the sheen more than in the colour (a coarse, contrasted brushing
# read as wood grain, rings on a sphere)
_ALUMINIUM = Texture("aluminium-brushed", 50.0, 0.12, "color", 0.3)
_STAINLESS = Texture("stainless-brushed", 60.0, 0.15, "color", 0.35)
_STEEL = Texture("steel-machined", 200.0, 0.35)             # machined, lightly worn: faint scratches
_CAST = Texture("cast-iron", 100.0, 0.5)                    # as-cast sand grain
_COPPER = Texture("copper", 200.0, 0.35)
_BRASS = Texture("brass", 150.0, 0.3)
_TITANIUM = Texture("titanium", 150.0, 0.35)
_CFRP = Texture("cfrp-twill", 50.0, 0.85)                   # 5 twill repeats per image: a 10 mm 2x2 repeat
_TEXTURED = Texture("plastic-textured", 40.0, 0.35, "normal")    # moulded fine matte grain (VDI-like), ABS/PC
_FINE = Texture("plastic-fine", 60.0, 0.12)                 # matte, barely marked: PA, POM, PEEK, PTFE
_WAXY = Texture("plastic-waxy", 60.0, 0.12)                 # PP / PE: a faint waxy mottle
_RUBBER = Texture("rubber", 40.0, 0.5, "normal")            # fine matte grain, dark
_OAK = Texture("oak", 300.0, None)
_PINE = Texture("pine", 300.0, None)
_WALNUT = Texture("walnut", 300.0, None)
_MAPLE = Texture("maple", 300.0, None)                      # light, close-grained hardwood: maple, beech, balsa
_PLYWOOD = Texture("plywood", 300.0, None)
_PLYWOOD_EDGE = Texture("plywood-edge", 40.0, None)
_PARTICLE = Texture("particleboard", 150.0, None)
_WATER = Texture("water", 120.0, 0.08)                      # the add-on's own ripple (water/make.py): the relief
                                                            # shader draws its glints over the see-through faces

# Common names (material.COMMON and names a custom material often has) -> texture
TEXTURES = {
    "1060 Alloy": _ALUMINIUM, "6061 Alloy": _ALUMINIUM, "6063-T6": _ALUMINIUM, "7075-T6": _ALUMINIUM,
    "Aluminium": _ALUMINIUM, "Aluminum": _ALUMINIUM,
    "AISI 304": _STAINLESS, "AISI 316": _STAINLESS, "Stainless Steel": _STAINLESS,
    "Plain Carbon Steel": _STEEL, "AISI 1020": _STEEL, "Alloy Steel": _STEEL, "Mild Steel": _STEEL,
    "Gray Cast Iron": _CAST, "Malleable Cast Iron": _CAST, "Cast Alloy Steel": _CAST, "Cast Iron": _CAST,
    "Copper": _COPPER, "Brass": _BRASS, "Ti-6Al-4V": _TITANIUM, "Titanium": _TITANIUM,
    "Water": _WATER,
    "Carbon Fibre (CFRP)": _CFRP, "CFRP": _CFRP, "Carbon Fibre": _CFRP, "Carbon Fiber": _CFRP,
    "ABS": _TEXTURED, "ABS PC": _TEXTURED, "PC": _TEXTURED, "PVC Rigid": _TEXTURED, "Textured Plastic": _TEXTURED,
    "Nylon 6/10": _FINE, "POM (Acetal)": _FINE, "PEEK": _FINE, "PTFE": _FINE, "PBT General Purpose": _FINE,
    "PP Copolymer": _WAXY, "PE High Density": _WAXY,
    "Rubber": _RUBBER, "Natural Rubber": _RUBBER, "Silicone Rubber": _RUBBER, "EPDM": _RUBBER, "NBR": _RUBBER,
    "TPU": _RUBBER,
    "Oak": _OAK, "Pine": _PINE, "Walnut": _WALNUT, "Maple": _MAPLE, "Beech": _MAPLE, "Balsa": _MAPLE,
    "Plywood": _PLYWOOD, "Plywood Edge": _PLYWOOD_EDGE, "Particle Board": _PARTICLE,
}

# FreeCAD library card names (Standard and Machining libraries) -> texture. The glossy and clear plastics (PET,
# PLA, PMMA / acrylic), MDF, glass and the fluids have none: their look alone shows them.
CARD_TEXTURES = {
    "Aluminum-Generic": _ALUMINIUM, "Aluminum-6061-T6": _ALUMINIUM, "Aluminum-7075-T6": _ALUMINIUM,
    "AlMg3F24": _ALUMINIUM, "AlMgSi1F31": _ALUMINIUM, "AlZn4-5Mg1F35": _ALUMINIUM,
    "AluminumWroughtAlloy": _ALUMINIUM, "AluminumCastAlloy": _CAST,
    "Steel-Generic": _STEEL, "CalculiX-Steel": _STEEL, "MildSteel": _STEEL, "LowAlloySteel": _STEEL,
    "ToolSteel": _STEEL, "AusteniticStainlessSteel": _STAINLESS,
    "Iron-Generic": _CAST, "GrayCastIron": _CAST, "MalleableCastIron": _CAST,
    "Copper-Generic": _COPPER, "Brass": _BRASS, "Ti-6Al-4V": _TITANIUM,
    "ABS-Generic": _TEXTURED, "PC-Molded": _TEXTURED, "PVC-Generic": _TEXTURED,
    "PA6-Generic": _FINE, "POM-Copolymer-Generic": _FINE, "POM-Homopolymer-Generic": _FINE,
    "PEEK-Generic": _FINE, "PTFE-Generic": _FINE, "PP-Generic": _WAXY,
    "Wood-Generic": _OAK, "HardWood": _OAK, "SoftWood": _PINE, "BalsaWood": _MAPLE, "ParticleBoard": _PARTICLE,
}

# Card name prefixes of the Standard steels: their names are standard codes (Steel-X5CrNi18-10, Steel-EN-GJL-250)
CARD_PREFIXES = [
    ("Steel-EN-GJ", _CAST),         # cast irons (GJL grey, GJS ductile, GJMB/GJMW malleable)
    ("Steel-G", _CAST),             # cast steels (G20Mn5...)
    ("Steel-X", _STAINLESS),        # high-alloy (stainless) steels
    ("Steel-", _STEEL),
]

# Words in a custom material's name, lower case, checked in this order after the exact names
KEYWORDS = [
    ("cfrp", _CFRP), ("carbon fib", _CFRP), ("stainless", _STAINLESS), ("cast iron", _CAST),
    ("alumin", _ALUMINIUM), ("titan", _TITANIUM), ("brass", _BRASS), ("copper", _COPPER),
    ("rubber", _RUBBER), ("silicone", _RUBBER), ("elastomer", _RUBBER), ("epdm", _RUBBER), ("tpu", _RUBBER),
    ("plywood", _PLYWOOD), ("oak", _OAK), ("pine", _PINE), ("walnut", _WALNUT), ("maple", _MAPLE),
    ("beech", _MAPLE),
]

# The look under a wood photo: white, so the photo shows its own colour, and a grey ambient (the card's orange
# ambient would tint the shaded side)
WOOD_WHITE, WOOD_AMBIENT = 1.0, 0.35


def _by_name(name):
    """The texture of one material or card name, or None."""
    if not name:
        return None
    if name in TEXTURES:
        return TEXTURES[name]
    if name in CARD_TEXTURES:
        return CARD_TEXTURES[name]
    for prefix, tex in CARD_PREFIXES:
        if name.startswith(prefix):
            return tex
    low = name.lower()
    for word, tex in KEYWORDS:
        if word in low:
            return tex
    return None


def _names(material):
    """The names to try for a material given as a name, a FreeCAD material (Materials.Material) or a body:
    a body's own material name (Edit Material's common name) before its library card's, since several common
    names share one card (Oak, Pine and Balsa are all Wood-Generic)."""
    if material is None:
        return []
    if isinstance(material, str):
        return [material]
    if getattr(material, "TypeId", "") == "PartDesign::Body":
        out = []
        try:
            from . import material as matmod
            out.append(matmod.name_of(material))
        except Exception as _fw_err:
            _fw_log("mattex.py:name", _fw_err)
        card = getattr(material, "ShapeMaterial", None)
        try:
            from . import material as matmod
            if card is not None and getattr(card, "UUID", "") != matmod.DEFAULT_UUID:
                out.append(card.Name)
        except Exception as _fw_err:
            _fw_log("mattex.py:card", _fw_err)
        return [n for n in out if n]
    name = getattr(material, "Name", "")
    return [name] if name else []


def lookup(material):
    """The Texture of a material (a name, a FreeCAD material or a body), or None."""
    for name in _names(material):
        tex = _by_name(name)
        if tex is not None:
            return tex
    return None


def _file(slug, name):
    path = os.path.join(FOLDER, slug, name)
    return path if os.path.exists(path) else None


def color_map(material):
    """Path of the material's colour (albedo) map, or None."""
    tex = lookup(material)
    return _file(tex.slug, "color.jpg") if tex else None


def normal_map(material):
    """Path of the material's OpenGL normal map (green up), or None: for the relief shader, which lays it out with
    the same texture coordinates and tile size as the colour map (tile_size)."""
    tex = lookup(material)
    return _file(tex.slug, "normal.jpg") if tex else None


def tile_size(material):
    """Real-world size in mm of one repeat of the material's images, or None."""
    tex = lookup(material)
    return tex.tile if tex else None


# --------------------------------------------------------------------------- the image drawn
_details = {}       # (slug, strength) -> (png path, mean grey 0..1)


def _cache_folder():
    folder = os.path.join(App.getUserCachePath() if hasattr(App, "getUserCachePath") else App.getUserAppDataDir(),
                          "FreeWorks", "textures")
    os.makedirs(folder, exist_ok=True)
    return folder


LIGHT = (0.35, 0.45, 0.82)      # the light a normal map is shaded with for its grey relief (upper left, in front)


def _pixels(path):
    """The image as a float array (h, w, 3) of r, g, b 0..1 (rows top first), read with Qt; None if unreadable."""
    import numpy as np
    from PySide import QtGui
    image = QtGui.QImage(path)
    if image.isNull():
        return None
    image = image.convertToFormat(QtGui.QImage.Format_RGB32)
    w, h, stride = image.width(), image.height(), image.bytesPerLine()
    raw = np.frombuffer(bytes(image.constBits())[:stride * h], np.uint8).reshape(h, stride // 4, 4)[:, :w]
    # Format_RGB32 is 0xffRRGGBB: bytes B, G, R, A in memory
    return raw[..., 2::-1].astype(np.float32) / 255.0


def _grey_array(path):
    """The image as a float array of luminance 0..1 (rows top first)."""
    rgb = _pixels(path)
    return None if rgb is None else 0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]


def _shaded(path):
    """A normal map lit by LIGHT: n . l per pixel (OpenGL normal map: r, g, b = x, y, z mapped to 0..1)."""
    import numpy as np
    rgb = _pixels(path)
    if rgb is None:
        return None
    light = np.array(LIGHT, np.float32)
    light /= np.linalg.norm(light)
    return ((rgb * 2.0 - 1.0) * light).sum(axis=-1)


def detail(slug, strength, relief="color"):
    """(png path, mean) of the grey relief of a set: the colour map's luminance (relief "color") or its lit
    normal map ("normal"), stretched between the 1st and 99th percentile to t, then 1 - strength * (1 - t), so
    the brightest grain leaves the colour as it is and the darkest takes strength off it. The mean lets the
    look be brightened back (under_texture). Made once, kept in the texture cache."""
    key = (slug, round(float(strength), 3), relief)
    hit = _details.get(key)
    if hit and os.path.exists(hit[0]):
        return hit
    src = _file(slug, "normal.jpg" if relief == "normal" else "color.jpg")
    if src is None:
        return None, 1.0
    import numpy as np
    from PySide import QtGui
    path = os.path.join(_cache_folder(), "mattex_%s_%s_%03d.png" % (slug, relief, int(round(key[1] * 100))))
    if os.path.exists(path) and os.path.getmtime(path) >= os.path.getmtime(src):
        grey = _grey_array(path)
        if grey is not None:
            _details[key] = (path, float(grey.mean()))
            return _details[key]
    lum = _shaded(src) if relief == "normal" else _grey_array(src)
    if lum is None:
        return None, 1.0
    lo, hi = np.percentile(lum, 1.0), np.percentile(lum, 99.0)
    t = np.clip((lum - lo) / max(hi - lo, 1e-3), 0.0, 1.0)
    value = 1.0 - key[1] * (1.0 - t)
    data = np.ascontiguousarray(np.round(value * 255.0).astype(np.uint8))
    h, w = data.shape
    QtGui.QImage(data.tobytes(), w, h, w, QtGui.QImage.Format_Grayscale8).copy().save(path, "PNG")
    _details[key] = (path, float(value.mean()))
    return _details[key]


def settings(body):
    """appeartex image settings of the body's material texture, or None (no texture for its material). Plane
    projection along the isometric direction (appeartex.ISO): every face of a box gets the image, none of them
    the streaks of a projection along an axis; the texture transform scales one repeat to the tile size."""
    tex = lookup(body)
    if tex is None:
        return None
    from . import appeartex
    if tex.strength is None:
        image = _file(tex.slug, "color.jpg")
    else:
        image = detail(tex.slug, tex.strength, tex.relief)[0]
    if not image:
        return None
    s = dict(appeartex.DEFAULTS, image=image, mapping="Projection", direction=appeartex.ISO, width="1",
             height="1")
    s["tile"] = "%g" % tex.tile
    s["library"] = tex.slug
    return s


def drawn(body):
    """The Texture appeartex draws on the body from this library now, or None (a card texture of its own, the
    user's image on the body, a Body/Part appearance, "Use material color" off, or no texture)."""
    try:
        from . import appeartex
        if appeartex._on(appeartex.settings(body)):
            return None
        s = appeartex.material_settings(body)
        if not s or not s.get("library"):
            return None
        return lookup(body)
    except Exception as _fw_err:
        _fw_log("mattex.py:drawn", _fw_err)
        return None


def under_texture(body, look):
    """The look of the textured faces (a copy of the material look): a wood photo over white, so it keeps its own
    colour; a grey relief over the material's colour brightened by 1 / its mean, so the part keeps the
    material's brightness (the texture only darkens: MODULATE). The look unchanged when nothing is drawn."""
    tex = drawn(body)
    if tex is None or look is None:
        return look
    m = App.Material()
    for attr in ("DiffuseColor", "AmbientColor", "SpecularColor", "EmissiveColor", "Shininess", "Transparency"):
        setattr(m, attr, getattr(look, attr))
    if tex.strength is None:
        m.DiffuseColor = (WOOD_WHITE,) * 3
        m.AmbientColor = (WOOD_AMBIENT,) * 3
        # a soft neutral sheen: the wood cards' coloured specular put orange hot spots on round parts
        m.SpecularColor = (WOOD_SHEEN,) * 3
        m.Shininess = min(look.Shininess, 0.15)
        return m
    _path, mean = detail(tex.slug, tex.strength, tex.relief)
    diffuse = tuple(look.DiffuseColor[:3])
    lift = 1.0 / max(mean, 0.05)
    lift = min(lift, 1.0 / max(max(diffuse), 1e-3))      # never past white
    if lift > 1.0:
        m.DiffuseColor = tuple(c * lift for c in diffuse)
        m.AmbientColor = tuple(min(1.0, c * lift) for c in look.AmbientColor[:3])
    tone = METAL_TONES.get(tex.slug)
    if tone is not None:
        # the cards' copper and brass, lifted, came out a saturated red and gold: the tones of the metals
        m.DiffuseColor, m.SpecularColor = tone
        m.AmbientColor = tuple(c * 0.4 for c in tone[0])
    return m


WOOD_SHEEN = 0.12
# slug -> (diffuse, specular): polished copper is salmon, brass a pale gold (SolidWorks' appearances read so)
METAL_TONES = {"copper": ((0.80, 0.50, 0.38), (0.85, 0.62, 0.52)),
               "brass": ((0.78, 0.65, 0.36), (0.85, 0.75, 0.50))}

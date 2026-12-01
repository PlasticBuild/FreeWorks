# SPDX-License-Identifier: LGPL-2.1-or-later
""










_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import os
import tempfile

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import icons

NAME = "Material"
NOT_SPECIFIED = "Material <not specified>"
DEFAULT_DENSITY = 1000.0   # kg/m^3


FOLDERS = [
    ("Steel", ("Standard/Metal/Steel",)),
    ("Iron", ("Standard/Metal/Iron",)),
    ("Aluminium Alloys", ("Standard/Metal/Aluminum",)),
    ("Copper Alloys", ("Standard/Metal/Copper",)),
    ("Titanium Alloys", ("Standard/Metal/Titanium",)),
    ("Other Alloys", ("Standard/Metal/Alloys",)),
    ("Plastics", ("Standard/Thermoplast",)),
    ("Woods", ("Standard/Wood",)),
    ("Other Non-metals", ("Standard/Glass", "Standard/Carbon", "Standard/Aggregate", "Standard")),
    ("Fluids", ("Fluid",)),
]

COMMON = [
    ("Steel", "Plain Carbon Steel", 7800), ("Steel", "AISI 1020", 7900), ("Steel", "AISI 304", 8000),
    ("Steel", "Alloy Steel", 7700),
    ("Iron", "Gray Cast Iron", 7200), ("Iron", "Malleable Cast Iron", 7300),
    ("Aluminium Alloys", "1060 Alloy", 2700), ("Aluminium Alloys", "6061 Alloy", 2700),
    ("Aluminium Alloys", "6063-T6", 2700), ("Aluminium Alloys", "7075-T6", 2810),
    ("Steel", "Cast Alloy Steel", 7300),
    ("Copper Alloys", "Brass", 8500), ("Copper Alloys", "Copper", 8900),
    ("Other Alloys", "Nickel", 8900),   # extapps119: 8900 kg/m^3, the published density (it read 8800)
    ("Titanium Alloys", "Ti-6Al-4V", 4430),
    ("Plastics", "ABS", 1020), ("Plastics", "ABS PC", 1070), ("Plastics", "Acrylic (Medium-high impact)", 1200),
    ("Plastics", "Nylon 6/10", 1400), ("Plastics", "PE High Density", 952), ("Plastics", "PP Copolymer", 890),
    ("Plastics", "PLA", 1240), ("Plastics", "PETG", 1270), ("Plastics", "PBT General Purpose", 1300),
    ("Plastics", "PC", 1200), ("Plastics", "POM (Acetal)", 1410), ("Plastics", "PEEK", 1300),
    ("Plastics", "PTFE", 2200), ("Plastics", "PVC Rigid", 1400), ("Plastics", "TPU", 1200),
    ("Other Non-metals", "Rubber", 1000), ("Other Non-metals", "Silicone Rubber", 1150),
    ("Other Non-metals", "Carbon Fibre (CFRP)", 1550),
    ("Woods", "Balsa", 160), ("Woods", "Pine", 500), ("Woods", "Oak", 700),
    ("Woods", "Walnut", 640), ("Woods", "Maple", 705), ("Woods", "Beech", 720), ("Woods", "Plywood", 600),
    ("Woods", "MDF", 750), ("Woods", "Particle Board", 650),
    ("Fluids", "Air", 1.204), ("Fluids", "Water", 998),
]

# The FreeCAD library card each common name stands for. The body's ShapeMaterial gets that card, so the part shows
# the card's appearance and nothing keeps reading a material applied before (the Material row keeps the common
# name and its density, which Mass Properties uses). Names, not UUIDs, so a maintainer can read the choice.
CARDS = {
    "Plain Carbon Steel": "Steel-Generic", "AISI 1020": "Steel-C22E", "AISI 304": "Steel-X5CrNi18-10",
    "Alloy Steel": "Steel-34CrNiMo6", "Cast Alloy Steel": "Steel-G20Mn5",
    "Gray Cast Iron": "Steel-EN-GJL-250", "Malleable Cast Iron": "Steel-EN-GJMB-350-10",
    "1060 Alloy": "Aluminum-Generic", "6061 Alloy": "Aluminum-6061-T6", "6063-T6": "Aluminum-Generic",
    "7075-T6": "Aluminum-7075-T6",
    "Brass": "Brass", "Copper": "Copper-Generic", "Ti-6Al-4V": "Ti-6Al-4V",
    "ABS": "ABS-Generic", "ABS PC": "PC-Molded", "Acrylic (Medium-high impact)": "PMMA-Generic",
    "Nylon 6/10": "PA6-Generic", "PP Copolymer": "PP-Generic", "PLA": "PLA-Generic", "PETG": "PET-Generic",
    "Balsa": "Wood-Generic", "Pine": "Wood-Generic", "Oak": "Wood-Generic",
    "PC": "PC-Molded", "POM (Acetal)": "POM-Copolymer-Generic", "PEEK": "PEEK-Generic", "PTFE": "PTFE-Generic",
    "PVC Rigid": "PVC-Generic",
    "Walnut": "Wood-Generic", "Maple": "Wood-Generic", "Beech": "Wood-Generic", "Plywood": "Wood-Generic",
    "MDF": "MDF", "Particle Board": "ParticleBoard",     # the Machining library's cards
    "Air": "Air", "Water": "Water",                      # the Fluid cards (no appearance: LOOKS gives theirs)
}

# The look of a common name whose card has no appearance (the bundled plastics, titanium) or that has no card:
# (r, g, b, transparency) and an appearance.PRESETS name for the light.
LOOKS = {
    "Nickel": ((0.72, 0.72, 0.70, 0.0), "Metal - satin"),
    "Ti-6Al-4V": ((0.62, 0.62, 0.64, 0.0), "Metal - satin"),
    "ABS": ((0.92, 0.92, 0.90, 0.0), "Plastic - medium gloss"),
    "ABS PC": ((0.90, 0.90, 0.90, 0.0), "Plastic - medium gloss"),
    "Acrylic (Medium-high impact)": ((0.85, 0.90, 0.95, 0.4), "Plastic - high gloss"),
    "Nylon 6/10": ((0.93, 0.92, 0.86, 0.0), "Plastic - matte"),
    "PE High Density": ((0.95, 0.95, 0.93, 0.0), "Plastic - matte"),
    "PP Copolymer": ((0.93, 0.93, 0.90, 0.0), "Plastic - matte"),
    "PLA": ((0.92, 0.92, 0.92, 0.0), "Plastic - medium gloss"),
    "PETG": ((0.88, 0.92, 0.95, 0.3), "Plastic - high gloss"),
    "PBT General Purpose": ((0.92, 0.92, 0.90, 0.0), "Plastic - medium gloss"),
    "Rubber": ((0.10, 0.10, 0.10, 0.0), "Rubber"),
    # the names added with the surface textures (mattex), and FreeCAD's Thermoplast cards, which have no
    # appearance: picked from the library they looked like FreeCAD's default grey
    "PC": ((0.90, 0.90, 0.90, 0.0), "Plastic - medium gloss"),
    "POM (Acetal)": ((0.94, 0.93, 0.89, 0.0), "Plastic - matte"),
    "PEEK": ((0.76, 0.68, 0.58, 0.0), "Plastic - matte"),
    "PTFE": ((0.97, 0.97, 0.96, 0.0), "Plastic - matte"),
    "PVC Rigid": ((0.55, 0.56, 0.58, 0.0), "Plastic - matte"),
    "TPU": ((0.16, 0.16, 0.17, 0.0), "Rubber"),
    "Silicone Rubber": ((0.78, 0.20, 0.16, 0.0), "Rubber"),
    "Natural Rubber": ((0.12, 0.11, 0.10, 0.0), "Rubber"),
    "EPDM": ((0.09, 0.09, 0.09, 0.0), "Rubber"),
    "NBR": ((0.08, 0.08, 0.08, 0.0), "Rubber"),
    "Carbon Fibre (CFRP)": ((0.16, 0.16, 0.17, 0.0), "Plastic - medium gloss"),
    "ABS-Generic": ((0.92, 0.92, 0.90, 0.0), "Plastic - medium gloss"),
    "PC-Molded": ((0.90, 0.90, 0.90, 0.0), "Plastic - medium gloss"),
    "PA6-Generic": ((0.93, 0.92, 0.86, 0.0), "Plastic - matte"),
    "PP-Generic": ((0.93, 0.93, 0.90, 0.0), "Plastic - matte"),
    "PET-Generic": ((0.88, 0.92, 0.95, 0.3), "Plastic - high gloss"),
    "PLA-Generic": ((0.92, 0.92, 0.92, 0.0), "Plastic - medium gloss"),
    "PMMA-Generic": ((0.85, 0.90, 0.95, 0.4), "Plastic - high gloss"),
    "Acrylic-Glass-Generic": ((0.85, 0.90, 0.95, 0.4), "Plastic - high gloss"),
    "POM-Copolymer-Generic": ((0.94, 0.93, 0.89, 0.0), "Plastic - matte"),
    "POM-Homopolymer-Generic": ((0.94, 0.93, 0.89, 0.0), "Plastic - matte"),
    "PTFE-Generic": ((0.97, 0.97, 0.96, 0.0), "Plastic - matte"),
    "PVC-Generic": ((0.55, 0.56, 0.58, 0.0), "Plastic - matte"),
    # fluids: a fluid domain must not hide the parts in it. Air almost invisible with a faint cool tint,
    # water a clear blue with a little highlight
    "Air": ((0.82, 0.90, 1.00, 0.9), "Plastic - matte"),
    "Argon": ((0.82, 0.90, 1.00, 0.9), "Plastic - matte"),
    "Nitrogen": ((0.82, 0.90, 1.00, 0.9), "Plastic - matte"),
    "Carbon Dioxide": ((0.82, 0.90, 1.00, 0.9), "Plastic - matte"),
    "Water": ((0.25, 0.52, 0.85, 0.6), "Plastic - high gloss"),
}


def row(doc):
    if doc is None:
        return None
    for obj in doc.Objects:
        if getattr(getattr(obj, "Proxy", None), "Type", None) == "SWStyle::Material":
            return obj
    return None


def known_density(name):
    ""
    for _folder, n, value in COMMON:
        if n.lower() == (name or "").lower():
            return float(value)
    return None


def library_density(mat):
    """kg/m^3 from a FreeCAD material's physical properties, or None (appearance-only materials)."""
    try:
        text = mat.PhysicalProperties.get("Density")
        return float(App.Units.Quantity(text).getValueAs("kg/m^3").Value) if text else None
    except Exception:
        return None


def current(doc):
    ""



    obj = row(doc)
    if obj is not None and obj.MaterialName:
        return float(obj.Density), obj.MaterialName
    for body in (doc.Objects if doc is not None else []):
        if body.TypeId != "PartDesign::Body":
            continue
        mat = getattr(body, "ShapeMaterial", None)
        name = getattr(mat, "Name", "") if mat is not None else ""
        if not name or name.lower() == "default":
            continue
        value = library_density(mat) or known_density(name.replace("-Generic", ""))
        if value:
            return value, name
    return None, None


def part_density(doc):
    """kg/m^3 typed for a part with no material (Document Properties > Material Properties > Density), or None."""
    obj = row(doc) if doc is not None else None
    if obj is not None and not obj.MaterialName and float(getattr(obj, "Density", 0.0) or 0.0) > 0:
        return float(obj.Density)
    return None


def set_density(doc, value):
    """Document Properties > Material Properties > Density (kg/m^3), in one Undo step: the part's density with no
    material; with a material, that material's density in this part."""
    value = float(value)
    obj = row(doc)
    if obj is not None and abs(float(obj.Density or 0.0) - value) < 1e-12:
        return
    doc.openTransaction("Density")
    try:
        obj = obj or make(doc)
        obj.Density = value
    finally:
        doc.commitTransaction()
    doc.recompute()


def density(doc):
    value, _ = current(doc)
    return value or part_density(doc) or DEFAULT_DENSITY


def _library():
    """FreeCAD's materials as (folder, name, density, uuid), sorted by folder and name."""
    out = []
    try:
        import Materials
        materials = Materials.MaterialManager().Materials
    except Exception:
        return out
    for uuid, mat in materials.items():
        folder = None
        for title, dirs in FOLDERS:
            if mat.Directory in dirs:
                folder = title
                break
        text = mat.PhysicalProperties.get("Density") if folder else None
        if not text or (folder == "Fluids" and mat.Name == "None"):     # FreeCAD's "None" fluid is no material
            continue
        try:
            value = App.Units.Quantity(text).getValueAs("kg/m^3").Value
        except Exception:
            continue
        out.append((folder, mat.Name, float(value), uuid))
    return sorted(out, key=lambda m: (m[0], m[1].lower()))


def assign(doc, name, value, uuid=""):
    """Sets the Material row (no transaction of its own): the tree row then reads the name and
    Mass Properties uses the density."""
    obj = row(doc) or make(doc)
    obj.MaterialName = name
    obj.Density = float(value) if name else 0.0
    obj.MaterialUUID = uuid if name else ""
    _to_bodies(doc, obj)
    _into_configuration(doc, name)
    return obj


def apply(doc, name, value, uuid=""):
    """Gives the part a material ("" clears it), in one Undo step (the caller's, when it has one open: a
    second openTransaction would commit it and split the step)."""
    own = not doc.HasPendingTransaction
    if own:
        doc.openTransaction("Edit Material")
    try:
        assign(doc, name, value, uuid)
    finally:
        if own:
            doc.commitTransaction()
    doc.recompute()


def _into_configuration(doc, name):
    ""


    try:
        from . import configmanager as cm, configs, configtable as ct
        t = cm.table(doc)
        if t is not None and configs.column_of(t, ct.MATERIAL) is not None:
            if (configs.cell_value(t, ct.MATERIAL, t.active()) or "").strip() != (name or ""):
                configs.set_cell(t, ct.MATERIAL, name or "", [t.active()])
    except Exception as _fw_err:
        _fw_log("material.py:configuration", _fw_err)


DEFAULT_UUID = "7f9fd73b-50c9-41d8-b7b2-575a030c1eeb"     # FreeCAD's own "Default" material (a new body's)


_by_name = {}       # library card name -> uuid, read once per session


def _get(uuid):
    try:
        import Materials
        return Materials.MaterialManager().getMaterial(uuid)
    except Exception:
        return None


def card(name, uuid=""):
    """FreeCAD's library material for a material: its own uuid, else the card a common name stands for (CARDS),
    else a card of that name or "<name>-Generic"; None when there is none (a custom material)."""
    if uuid:
        mat = _get(uuid)
        if mat is not None:
            return mat
    if not name:
        return None
    if not _by_name:
        try:
            import Materials
            for u, m in Materials.MaterialManager().Materials.items():
                # the System library first: a user's copy of a card does not stand in for FreeCAD's own
                if m.Name not in _by_name or m.LibraryName == "System":
                    _by_name[m.Name] = u
        except Exception as _fw_err:
            _fw_log("material.py:cards", _fw_err)
    for n in (CARDS.get(name), name, name + "-Generic"):
        if n and n in _by_name:
            mat = _get(_by_name[n])
            if mat is not None:
                return mat
    return None


def part_data(doc):
    """The Material row's MaterialData (Edit Material's hatch, custom values, appearance switch), {} without."""
    obj = row(doc)
    try:
        import json
        data = json.loads(getattr(obj, "MaterialData", "") or "{}") if obj is not None else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def look_on(doc):
    """Edit Material > Appearance > "Use material color": the material gives the part its look (on unless the
    user turned it off; older files kept a "use_color" key that only wrote a Part appearance and is ignored)."""
    return bool(part_data(doc).get("appearance", True))


def name_of(body):
    """The material a body is made of: its own (Edit Material on one body), else the part's."""
    own = getattr(body, "FwBodyMaterial", "") or ""
    if own:
        return own
    obj = row(body.Document)
    return obj.MaterialName if obj is not None else ""


def fallback_look(body):
    """(r, g, b, t, light...) of a body whose material card has no appearance: LOOKS for a common name, the
    colour picked in Edit Material for a custom one; None otherwise."""
    name = name_of(body)
    if not name:
        return None
    from . import appearance
    if name in LOOKS:
        rgbt, preset = LOOKS[name]
        light = dict(appearance.PRESETS).get(preset)
        return tuple(rgbt) + (tuple(light) if light else ())
    obj = row(body.Document)
    if obj is not None and obj.MaterialName == name:
        colour = part_data(body.Document).get("color")
        if isinstance(colour, (list, tuple)) and len(colour) >= 3:
            return tuple(float(c) for c in colour[:3]) + (0.0,)
    return None


def _give(body, mat):
    """Puts a library material on a body (FreeCAD gives it to the body's features too) and has the body
    repainted: its look follows the material, the user's appearances stay on top (appearance.paint)."""
    if mat is None or "ShapeMaterial" not in body.PropertiesList:
        return
    try:
        if getattr(body.ShapeMaterial, "UUID", None) != mat.UUID:
            body.ShapeMaterial = mat
    except Exception as _fw_err:
        _fw_log("material.py:181", _fw_err)
    if App.GuiUp:
        try:
            from . import appearance
            appearance.later(body)
        except Exception as _fw_err:
            _fw_log("material.py:repaint", _fw_err)


def give_body_card(body, name, uuid=""):
    """The library material of one body's own material ("" = back to the part's), no transaction of its own."""
    if name:
        mat = card(name, uuid)
    else:
        obj = row(body.Document)
        mat = card(obj.MaterialName, obj.MaterialUUID) if obj is not None and obj.MaterialName else None
    _give(body, mat or _get(DEFAULT_UUID))


def _to_bodies(doc, obj):
    # no material (<not specified>), or one with no library card (a custom material): the bodies go back to
    # FreeCAD's Default material, so nothing reads the old one; a body with its own material keeps it
    mat = card(obj.MaterialName, obj.MaterialUUID) if obj.MaterialName else None
    mat = mat or _get(DEFAULT_UUID)
    for body in doc.Objects:
        if body.TypeId != "PartDesign::Body" or "ShapeMaterial" not in body.PropertiesList:
            continue
        if getattr(body, "FwBodyMaterial", ""):
            continue
        _give(body, mat)


class MaterialRow:
    Type = "SWStyle::Material"

    def __init__(self, obj):
        obj.Proxy = self
        self.setup(obj)

    def setup(self, obj):
        props = obj.PropertiesList
        if "MaterialName" not in props:
            obj.addProperty("App::PropertyString", "MaterialName", "Material", "The part's material, empty when not specified")
        if "Density" not in props:
            obj.addProperty("App::PropertyFloat", "Density", "Material", "Density in kg/m^3")
        if "MaterialUUID" not in props:
            obj.addProperty("App::PropertyString", "MaterialUUID", "Material", "FreeCAD library material, if any")
        self.label(obj)

    def onDocumentRestored(self, obj):
        self.setup(obj)

    def onChanged(self, obj, prop):
        if prop == "MaterialName":
            self.label(obj)

    def label(self, obj):
        text = obj.MaterialName if "MaterialName" in obj.PropertiesList and obj.MaterialName else NOT_SPECIFIED
        if obj.Label != text:
            obj.Label = text

    def execute(self, obj):
        pass

    def dumps(self):
        return None

    def loads(self, state):
        return None


_icon_path = None


def _icon():
    global _icon_path
    if _icon_path and os.path.exists(_icon_path):
        return _icon_path
    icon = icons.family("TREE_MATERIAL_FOLDER")
    # tree-1119: 64 px, never 16 (a 16 px file is drawn half size on a 150-200 % Windows screen)
    pixmap = icon.pixmap(64, 64) if not icon.isNull() else None
    if pixmap is None or pixmap.isNull():
        pixmap = QtGui.QPixmap(64, 64)
        pixmap.fill(QtCore.Qt.transparent)
        painter = QtGui.QPainter(pixmap)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.scale(4.0, 4.0)        # drawn on a 16 px grid
        painter.setPen(QtGui.QPen(QtGui.QColor("#5a6b7d"), 1))
        painter.setBrush(QtGui.QBrush(QtGui.QColor("#c9d3dd")))
        painter.drawRect(QtCore.QRectF(2.5, 4.5, 11, 9))
        painter.setBrush(QtGui.QBrush(QtGui.QColor("#e8b04a")))
        painter.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(2.5, 4.5), QtCore.QPointF(5.5, 2.5),
                                             QtCore.QPointF(13.5, 2.5), QtCore.QPointF(13.5, 4.5)]))
        painter.end()
    _icon_path = os.path.join(tempfile.gettempdir(), "swstyle-material-%d.png" % os.getpid())     # pkg321: per session
    pixmap.save(_icon_path)
    return _icon_path


class MaterialView:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object
        # An empty display mode, so the tree shows the row in black, not greyed out as hidden.
        from pivy import coin
        vobj.addDisplayMode(coin.SoGroup(), "Default")

    def getDisplayModes(self, vobj):
        return ["Default"]

    def getDefaultDisplayMode(self):
        return "Default"

    def getIcon(self):
        return _icon()

    def setupContextMenu(self, vobj, menu):
        action = menu.addAction("Edit Material...")
        action.triggered.connect(lambda: edit(vobj.Object.Document))
        try:
            from . import materialdlg
            for name in materialdlg.favorites()[:10]:
                fav = menu.addAction(name)
                fav.triggered.connect(lambda checked=False, n=name: materialdlg.apply_favorite(vobj.Object.Document, n))
            if materialdlg.favorites():
                menu.addSeparator()
        except Exception as _fw_err:
            _fw_log("material.py:279", _fw_err)
        if vobj.Object.MaterialName:
            clear = menu.addAction("Remove Material")
            clear.triggered.connect(lambda: apply(vobj.Object.Document, "", 0))
        return True

    def doubleClicked(self, vobj):
        edit(vobj.Object.Document)
        return True

    def onDelete(self, vobj, subelements):
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def make(doc):
    obj = doc.addObject("App::FeaturePython", NAME)
    MaterialRow(obj)
    if App.GuiUp:
        MaterialView(obj.ViewObject)
        obj.ViewObject.Visibility = True
    return obj


class MaterialDialog(QtWidgets.QDialog):
    ""


    def __init__(self, doc, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.doc = doc
        self.setWindowTitle("Material")
        self.resize(620, 460)
        layout = QtWidgets.QVBoxLayout(self)
        self.search = QtWidgets.QLineEdit(self)
        self.search.setPlaceholderText("Search")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        middle = QtWidgets.QHBoxLayout()
        self.tree = QtWidgets.QTreeWidget(self)
        self.tree.setHeaderHidden(True)
        middle.addWidget(self.tree, 3)
        side = QtWidgets.QFormLayout()
        self.name = QtWidgets.QLabel("-")
        self.folder = QtWidgets.QLabel("-")
        self.density = QtWidgets.QLabel("-")
        side.addRow("Name:", self.name)
        side.addRow("Category:", self.folder)
        side.addRow("Mass density:", self.density)
        box = QtWidgets.QGroupBox("Properties", self)
        box.setLayout(side)
        middle.addWidget(box, 2)
        layout.addLayout(middle, 1)
        buttons = QtWidgets.QDialogButtonBox(self)
        self.apply_button = buttons.addButton("Apply", QtWidgets.QDialogButtonBox.ApplyRole)
        buttons.addButton(QtWidgets.QDialogButtonBox.Close)
        layout.addWidget(buttons)
        self.apply_button.clicked.connect(self._apply)
        buttons.rejected.connect(self.close)
        self.tree.currentItemChanged.connect(self._show)
        self.tree.itemDoubleClicked.connect(lambda item, column: self._apply())
        self.search.textChanged.connect(self._filter)
        self._fill()

    def _fill(self):
        folders = {}
        for title, _ in FOLDERS:
            folders[title] = QtWidgets.QTreeWidgetItem(self.tree, [title])
        entries = [(f, n, d, "") for f, n, d in COMMON] + _library()
        now = current(self.doc)[1]
        for folder, name, value, uuid in entries:
            item = QtWidgets.QTreeWidgetItem(folders[folder], [name])
            item.setData(0, QtCore.Qt.UserRole, (folder, name, value, uuid))
            if name == now:
                self.tree.setCurrentItem(item)
        for item in folders.values():
            if item.childCount() == 0:
                item.setHidden(True)

    def _picked(self):
        item = self.tree.currentItem()
        return item.data(0, QtCore.Qt.UserRole) if item is not None else None

    def _show(self, *args):
        data = self._picked()
        self.apply_button.setEnabled(data is not None)
        if data is None:
            for label in (self.name, self.folder, self.density):
                label.setText("-")
            return
        folder, name, value, _ = data
        self.name.setText(name)
        self.folder.setText(folder)
        self.density.setText("%g kg/m^3" % value)

    def _filter(self, text):
        text = text.strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            folder = self.tree.topLevelItem(i)
            shown = 0
            for j in range(folder.childCount()):
                child = folder.child(j)
                hide = bool(text) and text not in child.text(0).lower()
                child.setHidden(hide)
                shown += not hide
            folder.setHidden(shown == 0)
            folder.setExpanded(bool(text) and shown > 0)

    def _apply(self):
        data = self._picked()
        if data is None:
            return
        folder, name, value, uuid = data
        apply(self.doc, name, value, uuid)


_dialog = None


def edit(doc=None):
    global _dialog
    doc = doc or App.ActiveDocument
    if doc is None:
        return None
    if _dialog is not None:
        try:
            _dialog.close()
        except RuntimeError as _fw_err:
            _fw_log("material.py:412", _fw_err)
    try:
        from . import materialdlg
        _dialog = materialdlg.edit(doc)
        return _dialog
    except Exception as error:
        App.Console.PrintLog("FreeCAD: material dialog: %s\n" % error)
    _dialog = MaterialDialog(doc)
    _dialog.show()
    return _dialog


class _Observer:
    def slotCreatedDocument(self, doc):
        name = doc.Name  # the document may be closed before the timer fires
        QtCore.QTimer.singleShot(0, lambda: _new_document(name))

    def slotCreatedObject(self, obj):
        if obj.TypeId != "PartDesign::Body":
            return
        doc = obj.Document
        try:
            if doc.Restoring or doc.Importing:
                return
        except AttributeError as _fw_err:
            _fw_log("material.py:437", _fw_err)
        name = doc.Name
        QtCore.QTimer.singleShot(0, lambda: _first_body(name))


def _busy(doc, again):
    """True while the document recomputes; the timer can fire inside it, and FreeCAD refuses a
    recompute there ("Recursive calling of recompute"), so try again a little later."""
    if getattr(doc, "Recomputing", False):
        QtCore.QTimer.singleShot(50, again)
        return True
    return False


def _new_document(doc_name):
    ""
    try:
        doc = App.getDocument(doc_name)
    except Exception:
        return
    if _busy(doc, lambda: _new_document(doc_name)):
        return
    if doc.FileName or doc.Objects or row(doc) is not None:
        return
    make(doc)
    doc.recompute()
    try:   # an empty new part closes without a save prompt
        Gui.getDocument(doc_name).Modified = False
    except Exception as _fw_err:
        _fw_log("material.py:466", _fw_err)


def _first_body(doc_name):
    try:
        doc = App.getDocument(doc_name)
    except Exception:
        return
    if _busy(doc, lambda: _first_body(doc_name)):
        return
    obj = row(doc)
    if obj is None:
        make(doc)
        doc.recompute()
    else:
        _to_bodies(doc, obj)


_observer = None


def install():
    global _observer
    if _observer is None:
        _observer = _Observer()
        App.addDocumentObserver(_observer)

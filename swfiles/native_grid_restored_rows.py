# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recognize default FreeWorks display rows restored from a clean FCStd save."""
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from .native_ujoint_bundle import _model_properties


# Normalized Persistence.xml from the 1.1.4 GUI save. Each digest binds the
# complete property schema, FreeWorksClass/FreeWorksView and all default data.
_ROWS = {
    "SolidBodies": ("swstyle.multibody", "SolidBodiesFolder", "SolidBodiesFolderView",
                    "55511ea60e79bf77333f9c8422812936a548b7cdd5f2459187c6f6882bde2c72"),
    "SolidBody": ("swstyle.multibody", "SolidBodyRow", "SolidBodyRowView",
                  "f463670d0df013289abf49ef0fb6e5d3e0d5fc5a42d27eace8a6843040a969a5"),
    "Material": ("swstyle.material", "MaterialRow", "MaterialView",
                 "215278de44edc350f06a935d8fbbb1badad4705a357483f155da66adcd55e066"),
}
_NULL = {"value": "bnVsbA==", "encoded": "yes", "json": "yes"}


def _canonical_row(xml, module, classname, ignored):
    def restore_null(root):
        item = root.find(".//Property[@name='Proxy']/Python")
        if item is not None and item.attrib == {"value": "bnVsbA==", "encoded": "yes",
                                                "module": module, "class": classname}:
            # The GUI reattaches this stateless proxy. The file and headless
            # FreeCAD retain its JSON null alongside both explicit class tags.
            item.attrib.clear()
            item.attrib.update(_NULL)
    return _model_properties(xml, ignored, normalize_properties=restore_null)


def restored_display_rows(doc, body):
    for name, (module, classname, view_class, digest) in _ROWS.items():
        row = doc.getObject(name)
        if (row is None or row.TypeId != "App::FeaturePython" or row.InList or row.OutList
                or getattr(row, "FreeWorksClass", "") != f"{module}:{classname}|null"
                or getattr(row, "FreeWorksView", "") != f"{module}:{view_class}|null"):
            continue
        vp = getattr(row.ViewObject, "Proxy", None)
        # Stock 1.1.4 also exposes the default view proxy as integer 1, both
        # before and after the GUI has restored the stateless document proxy.
        pending_view = type(vp) is int and vp == 1
        if vp is not None and not pending_view and (type(vp).__module__, type(vp).__name__) != (module, view_class):
            continue
        ignored = ()
        if name == "SolidBody":
            if (getattr(row, "Body", None) != body.Name or getattr(row, "SolidName", None) != body.Tip.Label
                    or row.Label != body.Tip.Label + "\u200b"):
                continue
            ignored = ("Body", "SolidName", "Label")
        with ZipFile(BytesIO(row.dumpContent())) as archive:
            if archive.namelist() != ["Persistence.xml"]:
                continue
            xml = _canonical_row(archive.read("Persistence.xml"), module, classname, ignored)
        if sha256(xml).hexdigest() == digest:
            yield name

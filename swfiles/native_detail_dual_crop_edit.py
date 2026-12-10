# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep a B-radius edit from discarding simultaneous changes in the live drawing."""

from hashlib import sha256
from io import BytesIO
from struct import pack
from zipfile import ZipFile


LOCK = "FreeWorksNativeDetailBCropDesignSHA"
DERIVED = {
    "AddSubShape", "AttacherEngine", "FullyConstrained", "InternalShape", "PreviewShape", "Shape",
}


def design_signature(doc):
    """Fingerprint persistent TechDraw and model properties outside the authorized property."""
    digest = sha256()

    def add(value):
        raw = value.encode("utf-8") if isinstance(value, str) else value
        digest.update(pack("<I", len(raw)))
        digest.update(raw)

    for obj in sorted(doc.Objects, key=lambda item: item.Name):
        add(obj.Name)
        add(obj.TypeId)
        for category, owner in (("model", obj), ("view", getattr(obj, "ViewObject", None))):
            if owner is None:
                continue
            add(category)
            for field in sorted(owner.PropertiesList):
                if field.startswith("_") or field in DERIVED or owner.getTypeIdOfProperty(field) == "Part::PropertyPartShape":
                    continue
                if category == "model" and obj.Name == "DetailViewB" and field == "Radius":
                    continue
                if "Transient" in owner.getPropertyStatus(field):
                    continue
                add(field)
                # FreeCAD's byte representation is a ZIP with per-call timestamps.
                with ZipFile(BytesIO(owner.dumpPropertyContent(field))) as content:
                    members = sorted(content.infolist(), key=lambda item: item.filename)
                    add(pack("<I", len(members)))
                    for member in members:
                        add(member.filename)
                        add(content.read(member))
    return digest.hexdigest()

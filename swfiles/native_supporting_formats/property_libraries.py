"""Expose native material and color entries as editable FreeCAD document properties."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

import FreeCAD as App

from . import materials, swatches, xml_fields


_SOURCE = "NativePropertyLibrarySource"
_DIGEST = "NativePropertyLibrarySHA256"
_AUTHORED = "NativePropertyLibraryAuthored"


def property_value(obj,type_id,name,value,description,*,readonly=False):
    obj.addProperty(type_id,name,"Native library",description)
    setattr(obj,name,value)
    if readonly:
        obj.setEditorMode(name,1)


def _entry(doc,group,index,label,*,authored=False):
    entry = doc.addObject("App::FeaturePython",f"Entry{index:03}")
    entry.Label = label if authored else _label(index,label)
    if not authored:
        entry.setEditorMode("Label",1)
    group.addObject(entry)
    return entry


def _label(index,name):
    return f"{index:02d} {name}" if name else f"Color {index}"


def _color(rgb):
    return tuple(int(rgb[i:i+2],16)/255 for i in (0,2,4))


def _hex(color):
    return "".join(f"{round(value*255):02x}" for value in tuple(color)[:3])


def _optical(color):
    return json.dumps(color.optical,ensure_ascii=False,sort_keys=True) if color.optical is not None else ""


def _material_properties(obj,item,*,authored=False):
    property_value(obj,"App::PropertyStringList","Classification",list(item.classification),
                   "Material classification",readonly=not authored)
    property_value(obj,"App::PropertyFloat","DensityKgM3",item.density,"Mass density in kilograms per cubic meter")
    if item.modulus is not None:
        property_value(obj,"App::PropertyFloat","YoungsModulusPa",item.modulus,
                       "Young's modulus in pascals",readonly=not authored)
    if item.poisson_ratio is not None:
        property_value(obj,"App::PropertyFloat","PoissonsRatio",item.poisson_ratio,"Poisson's ratio",readonly=not authored)


def open_document(path,extension):
    source = Path(path).resolve()
    codec = materials if extension == "sldmat" else swatches
    raw = xml_fields.read_bytes(source,codec.LIMIT)
    data = codec.read(raw)
    kind = "MaterialDatabase" if extension == "sldmat" else "ColorPalette"
    doc = App.newDocument(kind)
    try:
        doc.Label = source.stem
        group = doc.addObject("App::DocumentObjectGroup","NativeLibrary")
        group.Label = "Materials" if extension == "sldmat" else "Color swatches"
        if extension == "sldmat":
            for index,item in enumerate(data,1):
                _material_properties(_entry(doc,group,index,item.name),item)
        else:
            property_value(group,"App::PropertyString","PaletteName",data.name or "","Original palette name",readonly=True)
            property_value(group,"App::PropertyString","PaletteVersion",data.version,"Original palette version",readonly=True)
            for index,item in enumerate(data.colors,1):
                obj = _entry(doc,group,index,item.name)
                property_value(obj,"App::PropertyColor","RGB",_color(item.rgb),"Editable red, green and blue swatch")
                if item.optical is not None:
                    property_value(obj,"App::PropertyString","Optical",_optical(item),"Original optical properties",readonly=True)
        doc.Meta = {**doc.Meta,_SOURCE:str(source),_DIGEST:sha256(raw).hexdigest()}
        doc.recompute()
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def new_document(extension, entries=None):
    if extension == "sldmat":
        kind = "MaterialDatabase"
        label = "Material database"
        entries = tuple(entries) if entries is not None else (
            materials.Material("New material", ("Custom materials",), 1000.0, None, None),
        )
        materials.encode(entries)
    elif extension == "sldclr":
        kind = "ColorPalette"
        label = "Color palette"
        entries = tuple(entries) if entries is not None else (swatches.Color("New color", "909090", None),)
        swatches.encode(swatches.Palette(label, "2009.01", entries))
    else:
        raise ValueError("Unsupported new library format")

    doc = App.newDocument(kind)
    try:
        doc.Label = label
        group = doc.addObject("App::DocumentObjectGroup", "NativeLibrary")
        group.Label = "Materials" if extension == "sldmat" else "Colors"
        for index, item in enumerate(entries, 1):
            row = _entry(doc, group, index, item.name or "", authored=True)
            if extension == "sldmat":
                _material_properties(row, item, authored=True)
            else:
                property_value(row, "App::PropertyColor", "RGB", _color(item.rgb), "Red, green and blue swatch")
        doc.Meta = {**doc.Meta, _AUTHORED: extension}
        doc.recompute()
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def encode_document(doc, extension):
    group = doc.getObject("NativeLibrary")
    if group is None or group.TypeId != "App::DocumentObjectGroup":
        raise ValueError("Expected an authored native library document")
    entries = group.Group
    if not entries or set(doc.Objects) != {group, *entries} or any(
        row.TypeId != "App::FeaturePython" or row.ExpressionEngine for row in entries
    ):
        raise ValueError("Expected one group of editable library rows without expressions")
    if extension == "sldmat":
        return materials.encode(
            materials.Material(row.Label, tuple(row.Classification), row.DensityKgM3,
                               getattr(row, "YoungsModulusPa", None), getattr(row, "PoissonsRatio", None))
            for row in entries
        )
    colors = []
    for row in entries:
        rgb = tuple(row.RGB)
        if len(rgb) == 4 and rgb[3] != 1:
            raise ValueError("Native swatches store RGB")
        colors.append(swatches.Color(row.Label or None, _hex(rgb), None))
    return swatches.encode(swatches.Palette(doc.Label, "2009.01", tuple(colors)))


def _entries(doc,source_entries):
    group = doc.getObject("NativeLibrary")
    if group is None or group.TypeId != "App::DocumentObjectGroup":
        raise ValueError("Expected the original native library document")
    entries = tuple(group.Group)
    if len(entries) != len(source_entries) or set(doc.Objects) != {group,*entries}:
        raise ValueError("Native library Save As requires the original entry list")
    for index,(entry,item) in enumerate(zip(entries,source_entries,strict=True),1):
        if (entry.TypeId != "App::FeaturePython" or entry.Name != f"Entry{index:03}" or
                entry.Label != _label(index,item.name) or entry.ExpressionEngine):
            raise ValueError("Native library Save As preserves entry identity, order and names")
    return group,entries


def _new_material_data(doc,original):
    _,entries = _entries(doc,original)
    result = []
    for obj,item in zip(entries,original,strict=True):
        if (list(obj.Classification) != list(item.classification) or
                getattr(obj,"YoungsModulusPa",None) != item.modulus or getattr(obj,"PoissonsRatio",None) != item.poisson_ratio):
            raise ValueError("Material Save As supports editing Mass density only")
        result.append(replace(item,density=obj.DensityKgM3))
    return tuple(result)


def _new_swatch_data(doc,original):
    group,entries = _entries(doc,original.colors)
    if group.PaletteName != (original.name or "") or group.PaletteVersion != original.version:
        raise ValueError("Native swatch Save As preserves the palette name and version")
    colors = []
    for obj,item in zip(entries,original.colors,strict=True):
        if getattr(obj,"Optical","") != _optical(item):
            raise ValueError("Native swatch Save As supports editing RGB only")
        value = tuple(obj.RGB)
        if len(value) == 4 and value[3] != 1:
            raise ValueError("Native swatches store RGB and retain the original optical properties")
        colors.append(replace(item,rgb=_hex(value)))
    return replace(original,colors=tuple(colors))


def export_document(doc,target,extension):
    if doc.Meta.get(_AUTHORED) == extension:
        updated = encode_document(doc, extension)
    else:
        source = Path(doc.Meta[_SOURCE])
        if source.suffix.casefold() != "."+extension or target.resolve() == source.resolve():
            raise ValueError("Save the native library as a new file with the same format")
        codec,revised = ((materials,_new_material_data) if extension == "sldmat" else (swatches,_new_swatch_data))
        raw = xml_fields.read_bytes(source,codec.LIMIT)
        if sha256(raw).hexdigest() != doc.Meta.get(_DIGEST):
            raise ValueError("The original native library changed since it opened")
        updated = codec.update(raw,revised(doc,codec.read(raw)))
    created = False
    try:
        with target.open("xb") as stream:
            created = True
            stream.write(updated)
    except OSError:
        if created:
            target.unlink(missing_ok=True)
        raise

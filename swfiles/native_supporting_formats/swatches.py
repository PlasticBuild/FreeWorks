"""Read a native color swatch and replace only the measured RGB attributes."""

from codecs import BOM_UTF16_LE
from dataclasses import dataclass
import re
from xml.etree import ElementTree

from . import xml_fields


LIMIT = 256*1024
_NAMESPACE = "http://www.solidworks.com/sldcolorswatch "
_SWATCH, _COLOR, _OPTICAL = (_NAMESPACE+tag for tag in ("ColorSwatch","Color","Optical"))
_RGB = re.compile(r"[0-9a-fA-F]{6}")


@dataclass(frozen=True)
class Color:
    name: str | None
    rgb: str
    optical: dict | None


@dataclass(frozen=True)
class Palette:
    name: str | None
    version: str
    colors: tuple[Color,...]


def _parse(raw):
    stack, entries, offsets = [],[],[]
    root = {}

    def start(tag,attrs,offset):
        stack.append(tag)
        if len(stack) == 1:
            if tag != _SWATCH:
                raise ValueError("Expected a SOLIDWORKS ColorSwatch document")
            root.update(attrs)
        elif stack == [_SWATCH,_COLOR]:
            rgb = attrs.get("RGB","")
            if not _RGB.fullmatch(rgb) or len(entries) >= 40:
                raise ValueError("Expected at most 40 swatches with six-digit RGB values")
            entries.append([attrs.get("ColorName"),rgb.lower(),None])
            offsets.append(offset)
        elif stack == [_SWATCH,_COLOR,_OPTICAL]:
            if entries[-1][2] is not None:
                raise ValueError("A color can contain only one Optical record")
            entries[-1][2] = attrs.copy()

    xml_fields.parse(raw,start,lambda _tag: stack.pop())
    palette = Palette(root.get("DisplayName"),root.get("version","1.0"),tuple(Color(*item) for item in entries))
    if not palette.colors:
        raise ValueError("Expected at least one color in the palette")
    return palette,offsets


def read(raw):
    return _parse(raw)[0]


def encode(palette):
    """Create a stock-style palette from the displayed RGB colors."""
    if not palette.name or not palette.name.strip() or not 1 <= len(palette.colors) <= 40:
        raise ValueError("Provide a palette name and one to forty swatches")
    root = ElementTree.Element("ColorSwatch", xmlns=_NAMESPACE.rstrip(),
                               DisplayName=palette.name, version=palette.version)
    for item in palette.colors:
        if item.optical is not None or not _RGB.fullmatch(item.rgb):
            raise ValueError("New palettes support plain six-digit RGB colors")
        attrs = {"RGB": item.rgb.lower()}
        if item.name is not None:
            attrs["ColorName"] = item.name
        ElementTree.SubElement(root, "Color", attrs)
    ElementTree.indent(root, space="    ")
    body = ElementTree.tostring(root, encoding="unicode").replace(" />", "/>")
    data = BOM_UTF16_LE + ('<?xml version="1.0"?>\n' + body + "\n").encode("utf-16-le")
    expected = Palette(palette.name, palette.version,
                       tuple(Color(item.name, item.rgb.lower(), None) for item in palette.colors))
    if len(data) > LIMIT or read(data) != expected:
        raise ValueError("The new palette failed exact readback")
    return data


def update(raw,expected):
    original,offsets = _parse(raw)
    if len(expected.colors) != len(original.colors):
        raise ValueError("Native swatch Save As supports editing original RGB values only")
    changes = []
    for color,revised,offset in zip(original.colors,expected.colors,offsets,strict=True):
        if not _RGB.fullmatch(revised.rgb):
            raise ValueError("Expected a six-digit RGB value")
        if revised.rgb != color.rgb:
            changes.append((*xml_fields.attribute_span(raw,offset,"RGB"),revised.rgb))
    result = xml_fields.replace(raw,changes)
    if read(result) != expected:
        raise ValueError("The color save would change data outside the original RGB values")
    return result

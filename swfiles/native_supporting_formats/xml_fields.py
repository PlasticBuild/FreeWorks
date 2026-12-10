"""Locate a bounded XML attribute and preserve surrounding source bytes."""

from codecs import BOM_UTF16_BE, BOM_UTF16_LE
import re
from xml.parsers import expat


_START_TAG = re.compile(r"<[^\s/>]+")
_ATTRIBUTE = re.compile(r"\s+([^\s=/>]+)\s*=\s*(['\"])(.*?)\2", re.S)


def read_bytes(path, limit):
    with path.open("rb") as stream:
        raw = stream.read(limit+1)
    if not raw or len(raw) > limit:
        raise ValueError("The native XML document is empty or exceeds its supported size")
    return raw


def encoding(raw):
    if raw.startswith((BOM_UTF16_LE,b"<\0")):
        return "utf-16-le"
    if raw.startswith((BOM_UTF16_BE,b"\0<")):
        return "utf-16-be"
    return "utf-8"


def parse(raw, start, end):
    raw.decode(encoding(raw))
    parser = expat.ParserCreate(namespace_separator=" ")

    def reject_dtd(*_args):
        raise ValueError("Native XML cannot contain a document type declaration")

    parser.StartElementHandler = lambda name,attrs: start(name,attrs,parser.CurrentByteIndex)
    parser.EndElementHandler = end
    parser.StartDoctypeDeclHandler = reject_dtd
    try:
        parser.Parse(raw,True)
    except expat.ExpatError as error:
        raise ValueError(f"Invalid native XML: {error}") from error


def attribute_span(raw, offset, name):
    codec = encoding(raw)
    text = raw[offset:offset+16384].decode(codec,errors="ignore")
    tag = _START_TAG.match(text)
    if tag is not None:
        attr = _ATTRIBUTE.match(text,tag.end())
        while attr is not None:
            if attr[1] == name:
                a,b = attr.span(3)
                return tuple(offset+len(text[:i].encode(codec)) for i in (a,b))
            attr = _ATTRIBUTE.match(text,attr.end())
    raise ValueError(f"Could not locate the original {name} attribute bytes")


def replace(raw, changes):
    result = bytearray(raw)
    codec = encoding(raw)
    for start,stop,value in sorted(changes,reverse=True):
        result[start:stop] = value.encode(codec)
    return bytes(result)

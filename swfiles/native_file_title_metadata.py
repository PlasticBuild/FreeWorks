# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rewrite only the native file-name and title properties of the 2024 obround part."""
from pathlib import PureWindowsPath
from xml.parsers import expat
from xml.sax.saxutils import escape


STREAM = "docProps/ISolidWorksInformation.xml"
_NS = "http://schemas.openxmlformats.org/officeDocument/2006/"
_ROOT = _NS + "SolidworksInformation-properties|Properties"
_LPSTR = _NS + "docPropsVTypes|lpstr"
_SECTION = {"name": "UserDefinedProperties", "fmtid": "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"}
_IDS = {"SW-File Name": "3", "SW-File Title": "17"}


def _require(condition, error):
    if not condition:
        raise ValueError(error)


def property_spans(data, ids, *, absent=(), dictionary_aliases=None):
    """Return the byte span and decoded text of each uniquely named property and PID."""
    parser = expat.ParserCreate(namespace_separator="|")
    stack = []
    properties = {}
    spans = {}
    dictionary = {}
    sections = []
    text = []

    def start(tag, attributes):
        stack.append((tag, attributes))
        tags = tuple(row[0] for row in stack)
        if len(tags) == 1:
            _require(tag == _ROOT, "Unexpected SOLIDWORKS information property root")
        if tags == (_ROOT, "propertySection") and attributes == _SECTION:
            sections.append(parser.CurrentByteIndex)
        if len(tags) < 3 or stack[1] != ("propertySection", _SECTION):
            return
        if len(tags) == 3 and tags[2] in ("property", "propertyNameDictionaryElement"):
            _require(attributes.get("name") not in absent, "Unexpected native property for this file version")
        if tags[2] == "propertyNameDictionaryElement" and len(tags) == 3:
            name = attributes.get("name")
            if dictionary_aliases is not None and attributes.get("pid") in ids.values() and name not in ids:
                _require(dictionary_aliases.get(name) == attributes["pid"], "Another dictionary entry uses a native title ID")
            if name in ids:
                _require(name not in dictionary and attributes.get("pid") == ids[name], "Ambiguous title dictionary")
                dictionary[name] = attributes["pid"]
            return
        if tags[2] != "property":
            return
        owner = stack[2][1]
        name = owner.get("name")
        if name not in ids:
            _require(owner.get("pid") not in ids.values(), "Another property uses a native title ID")
            return
        if len(tags) == 3:
            _require(name not in properties and owner.get("pid") == ids[name], "Ambiguous native title property")
            properties[name] = owner["pid"]
        else:
            _require(len(tags) == 4 and tag == _LPSTR and not attributes and name not in spans,
                     "The native title needs one plain string value")
            p = parser.CurrentByteIndex
            spans[name] = [data.index(b">", p) + 1]
            text.clear()

    def chars(value):
        if len(stack) == 4 and stack[-1][0] == _LPSTR and stack[1] == ("propertySection", _SECTION):
            if stack[2][0] == "property" and stack[2][1].get("name") in ids:
                text.append(value)

    def end(tag):
        if len(stack) == 4 and stack[-1][0] == _LPSTR and stack[1] == ("propertySection", _SECTION):
            owner, attributes = stack[2]
            name = attributes.get("name")
            if owner == "property" and name in ids:
                spans[name] += [parser.CurrentByteIndex, "".join(text)]
        stack.pop()

    def disallow_doctype(*args):
        raise ValueError("Unexpected document type in native file properties")

    parser.StartDoctypeDeclHandler = disallow_doctype
    parser.StartElementHandler, parser.CharacterDataHandler, parser.EndElementHandler = start, chars, end
    try:
        parser.Parse(data, True)
    except expat.ExpatError as exc:
        raise ValueError("Invalid SOLIDWORKS information property XML") from exc
    _require(len(sections) == 1 and properties == dictionary == ids and set(spans) == set(ids),
             "Incomplete native file-title properties")
    return spans


def _fields(data):
    spans = property_spans(data, _IDS)
    labels = {s[2] for s in spans.values()}
    _require(len(labels) == 1 and all(labels), "The native file-title and filename properties disagree")
    return labels.pop(), [(s[0], s[1]) for s in spans.values()]


def rewrite_file_identity(data, target_leaf, *, expected_title=None):
    """Keep all other bytes, including BOM, folder, document and custom properties."""
    path = PureWindowsPath(target_leaf)
    _require(path.name == target_leaf and path.suffix.lower() == ".sldprt" and path.stem not in ("", ".", ".."),
             "Use the target SOLIDWORKS part filename")
    title = path.stem
    _require(all(ord(ch) >= 32 for ch in title), "Invalid character in target part filename")
    before, ranges = _fields(data)
    _require(expected_title is None or expected_title == before, "Unexpected saved source title")
    if title == before:
        return data
    value = escape(title).encode("utf-8")
    result = data
    for start, end in sorted(ranges, reverse=True):
        result = result[:start] + value + result[end:]
    _require(_fields(result)[0] == title, "Updated native title did not survive re-parsing")
    return result


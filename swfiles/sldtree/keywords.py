# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the neutral feature history stored in SolidWorks Keywords XML."""

from collections.abc import Mapping
import codecs
import re
import xml.etree.ElementTree as ET


MAX_XML_DEPTH = 64
MAX_XML_NODES = 100_000

_KEYWORDS_PATH = re.compile(
    r"(?:^|/)(swxmlcontents|contents)/keywords(.*)$", re.IGNORECASE
)
_NON_FEATURES = frozenset({"application", "configuration", "dimension"})
_RESERVED_ATTRIBUTES = frozenset({"id", "Name", "Type", "Suppressed"})
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


class _XMLLimit(ValueError):
    """An XML safety limit was exceeded."""


class _LimitedTreeBuilder(ET.TreeBuilder):
    """Tree builder which rejects DTDs and oversized documents."""

    def __init__(self) -> None:
        super().__init__()
        self._depth = 0
        self._nodes = 0

    def start(self, tag: str, attrs: dict[str, str]) -> ET.Element:
        self._nodes += 1
        if self._nodes > MAX_XML_NODES:
            raise _XMLLimit(f"XML node cap exceeded ({MAX_XML_NODES})")
        self._depth += 1
        if self._depth > MAX_XML_DEPTH:
            raise _XMLLimit(f"XML depth cap exceeded ({MAX_XML_DEPTH})")
        return super().start(tag, attrs)

    def end(self, tag: str) -> ET.Element:
        element = super().end(tag)
        self._depth -= 1
        return element

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise _XMLLimit("DTD and entity declarations are not allowed")


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _kind_name(element: ET.Element) -> str:
    return _local_name(element.tag).casefold()


def _is_feature(element: ET.Element) -> bool:
    return _kind_name(element) not in _NON_FEATURES


def _source_id(element: ET.Element) -> int | None:
    value = element.get("id")
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _decode_xml(data: bytes) -> str:
    # Some native streams prefix the XML byte stream with a one-byte marker.
    if data.startswith(b"\x86"):
        data = data[1:]
    if data.startswith(codecs.BOM_UTF8):
        return data.decode("utf-8-sig")
    if data.startswith(codecs.BOM_UTF16_LE):
        return data[len(codecs.BOM_UTF16_LE):].decode("utf-16-le")
    return data.decode("utf-8")


def _parse_xml(data: bytes) -> ET.Element:
    parser = ET.XMLParser(target=_LimitedTreeBuilder())
    parser.feed(_decode_xml(data))
    return parser.close()


def _candidate_names(streams: Mapping[str, bytes]) -> list[str]:
    candidates = []
    for position, name in enumerate(streams):
        normalized = name.replace("\\", "/")
        match = _KEYWORDS_PATH.search(normalized)
        if match is None:
            continue
        exact = match.group(2) == ""
        native = match.group(1).casefold() == "swxmlcontents"
        if exact:
            rank = 0 if native else 1
        else:
            rank = 2 if native else 3
        candidates.append((rank, name.casefold(), position, name))
    candidates.sort(key=lambda item: item[:3])
    return [item[3] for item in candidates]


def _dimension_data(element: ET.Element) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    parameters = {}
    properties = {}
    for child in element:
        if _kind_name(child) != "dimension":
            continue
        name = child.get("Name", "")
        parameters[name] = (child.text or "").strip()
        properties[name] = {
            key: value for key, value in child.attrib.items() if key != "Name"
        }
    return parameters, properties


def _raw_feature(
    element: ET.Element, ordinal: int, parent_id: int | None
) -> dict:
    tag = _local_name(element.tag)
    parameters, dimension_properties = _dimension_data(element)
    child_ids = []
    for child in element:
        if _is_feature(child):
            source_id = _source_id(child)
            if source_id is not None:
                child_ids.append(source_id)
    return {
        "source_id": _source_id(element),
        "ordinal": ordinal,
        "xml_tag": tag,
        "name": element.get("Name", ""),
        "kind": element.get("Type") or tag,
        "suppressed": element.get("Suppressed", "").strip().casefold() in _TRUE_VALUES,
        "parameters": parameters,
        "dimension_properties": dimension_properties,
        "properties": {
            key: value
            for key, value in element.attrib.items()
            if key not in _RESERVED_ATTRIBUTES
        },
        "child_ids": child_ids,
        "parent_id": parent_id,
        "text": (element.text or "").strip() if len(element) == 0 else None,
    }


def _features(root: ET.Element) -> list[dict]:
    result = []

    def visit(parent: ET.Element, parent_id: int | None) -> None:
        for element in parent:
            if not _is_feature(element):
                continue
            source_id = _source_id(element)
            result.append(_raw_feature(element, len(result), parent_id))
            visit(element, source_id)

    visit(root, None)
    return result


def read_history(streams: Mapping[str, bytes], errors: list[dict]) -> list[dict]:
    """Return raw features from the first usable native Keywords stream.

    The active ``swXmlContents/KeyWords`` stream is preferred, followed by
    ``Contents/Keywords`` and configuration-specific variants. A malformed
    candidate is reported through *errors* and does not prevent fallback.
    """

    for name in _candidate_names(streams):
        try:
            root = _parse_xml(streams[name])
        except (ET.ParseError, UnicodeError, ValueError, LookupError) as exc:
            errors.append({"where": name, "error": str(exc) or type(exc).__name__})
            continue
        features = _features(root)
        if features:
            return features
    return []


__all__ = ["read_history"]

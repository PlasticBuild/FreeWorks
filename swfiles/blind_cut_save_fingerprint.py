from __future__ import annotations

import xml.etree.ElementTree as ET

SUPPRESSED_PROPERTY_NAME = "Suppressed"
SUPPRESSED_PROPERTY_TYPE = "App::PropertyBool"


def _bool_to_xml_literal(value: bool, arg_name: str) -> str:
    if type(value) is not bool:
        raise ValueError(f"{arg_name} must be an exact bool, got {type(value).__name__}")
    return "true" if value else "false"


def normalize_saved_suppression(
    root: ET.Element,
    *,
    source_suppressed: bool,
    live_suppressed: bool,
) -> None:
    """Normalize a single Pocket's Suppressed Bool value from live state to source state."""
    if not isinstance(root, ET.Element):
        raise ValueError(f"root must be an xml.etree.ElementTree.Element, got {type(root).__name__}")

    source_literal = _bool_to_xml_literal(source_suppressed, "source_suppressed")
    live_literal = _bool_to_xml_literal(live_suppressed, "live_suppressed")

    matching_named = [
        elem for elem in root.iter() if elem.attrib.get("name") == SUPPRESSED_PROPERTY_NAME
    ]
    if not matching_named:
        raise ValueError(f"Missing Property element with name={SUPPRESSED_PROPERTY_NAME!r}")

    non_property = [elem.tag for elem in matching_named if elem.tag != "Property"]
    if non_property:
        raise ValueError(
            f"Unsupported element tag(s) for name={SUPPRESSED_PROPERTY_NAME!r}: {non_property!r}"
        )

    if len(matching_named) != 1:
        raise ValueError(
            f"Expected exactly one Property element with name={SUPPRESSED_PROPERTY_NAME!r}, "
            f"found {len(matching_named)}"
        )

    prop = matching_named[0]
    prop_type = prop.attrib.get("type")
    if prop_type != SUPPRESSED_PROPERTY_TYPE:
        raise ValueError(
            f"Expected Property type={SUPPRESSED_PROPERTY_TYPE!r}, got {prop_type!r}"
        )

    children = list(prop)
    if len(children) != 1:
        raise ValueError(
            f"Expected exactly one child under Property name={SUPPRESSED_PROPERTY_NAME!r}, "
            f"found {len(children)}"
        )

    bool_elem = children[0]
    if bool_elem.tag != "Bool":
        raise ValueError(f"Expected leaf child tag 'Bool', got {bool_elem.tag!r}")
    if len(bool_elem) != 0:
        raise ValueError("Bool element must be a leaf with no nested child elements")
    if bool_elem.text and bool_elem.text.strip():
        raise ValueError("Bool element must not contain non-whitespace text")

    if set(bool_elem.attrib.keys()) != {"value"}:
        raise ValueError(
            f"Bool element must have only a 'value' attribute, got {sorted(bool_elem.attrib)!r}"
        )

    actual_value = bool_elem.attrib["value"]
    if actual_value not in ("true", "false"):
        raise ValueError(
            f"Bool value must be literal 'true' or 'false', got {actual_value!r}"
        )
    if actual_value != live_literal:
        raise ValueError(
            f"Live Suppressed value mismatch: expected {live_literal!r}, found {actual_value!r}"
        )

    bool_elem.attrib["value"] = source_literal



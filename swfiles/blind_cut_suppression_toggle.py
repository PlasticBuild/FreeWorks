"""
Offline SOLIDWORKS 2024 SP5 blind Pocket suppression-toggle serializer
for Default CnfgObjs and Keywords XML streams (FreeWorks 0.5.0, r2).

Pure Python standard-library implementation.
- Default CnfgObjs (moPartConfigObject_c):
  * Recognizes 12-byte baseline (no override) as implicitly ACTIVE.
  * Recognizes (state=1, state_cache=0) and (state=1, state_cache=1) as
    SUPPRESSED; state at byte 28 is authoritative, cache at byte 66 is
    independent (occurs after native Pad depth edit while cut stays suppressed).
  * Same-state no-op preserves existing record bytes verbatim (including (1, 1)).
  * Reactivating (1, 0) or (1, 1) emits (0, 1) while preserving record structure.
  * Rejects (0, 0) and any state outside {0, 1} or cache outside {0, 1}.
- Keywords XML stream:
  * Preserves the witnessed single-byte 0x86 framing prefix when followed by
    b'<?xml ' (or valid BOM + XML), validates the XML payload, rewrites only
    the matched <Extrusion id="..."> start tag, and preserves every byte
    outside that start tag verbatim.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
import struct
from typing import Dict, List, Optional, Tuple
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

__all__ = [
    "PocketSuppressionState",
    "CnfgObjRecord",
    "CnfgObjsDocument",
    "SuppressionToggleError",
    "CnfgObjsFormatError",
    "KeywordsXmlFormatError",
    "KEYWORDS_FRAMING_PREFIX",
    "strip_keywords_framing_prefix",
    "parse_cnfgobjs",
    "serialize_cnfgobjs",
    "toggle_cnfgobjs_pocket",
    "toggle_keywords_extrusion",
    "toggle_blind_pocket_metadata",
]


class PocketSuppressionState(str, Enum):
    ACTIVE = "active"
    SUPPRESSED = "suppressed"


class SuppressionToggleError(ValueError):
    """Base error for strict validation failures during suppression toggling."""


class CnfgObjsFormatError(SuppressionToggleError):
    """Raised when a CnfgObjs stream has an unknown, corrupt, or contradictory layout."""


class KeywordsXmlFormatError(SuppressionToggleError):
    """Raised when a Keywords XML stream violates structural or state expectations."""


# Verified binary constants for Default CnfgObjs
EMPTY_CNFGOBJS_TRAILER = b"\x00\x00\x00\x00\xff\xfe\xff\x00\xff\xfe\xff\x00"
RECORD_TRAILER = b"\xff\xfe\xff\x00\xff\xfe\xff\x00"
CLASS_TAG_PREFIX = b"\xff\xff\x01\x00\x14\x00"
CLASS_NAME_ASCII = b"moPartConfigObject_c"
FIRST_RECORD_HEADER = CLASS_TAG_PREFIX + CLASS_NAME_ASCII  # 26 bytes
NO_PARAM_RECORD_PAYLOAD_LEN = 88

# Valid (state, state_cache) pairs:
# (0, 1): explicit Active override
# (1, 0): standard Suppressed override
# (1, 1): Suppressed override after native Pad depth edit (state=1 authoritative)
# (0, 0): explicitly rejected unless new native evidence warrants it
VALID_STATE_CACHE_PAIRS = frozenset({(0, 1), (1, 0), (1, 1)})

# Witnessed single-byte non-XML framing prefix on native expanded Keywords streams
KEYWORDS_FRAMING_PREFIX = b"\x86"


@dataclass(frozen=True)
class CnfgObjRecord:
    """Represents a single verified no-parameter moPartConfigObject_c record."""

    feature_id: int
    state: int
    state_cache: int
    param_count: int = 0
    raw_payload: Optional[bytes] = None

    def validate_state_consistency(self) -> None:
        if self.feature_id <= 0:
            raise CnfgObjsFormatError(f"Invalid feature_id {self.feature_id}; must be > 0.")
        if self.param_count != 0:
            raise CnfgObjsFormatError(
                f"Unsupported moPartConfigObject_c param_count={self.param_count}; "
                "only 0-parameter records are verified."
            )
        if (self.state, self.state_cache) not in VALID_STATE_CACHE_PAIRS:
            raise CnfgObjsFormatError(
                f"Unsupported or contradictory moPartConfigObject_c "
                f"(state, state_cache)=({self.state}, {self.state_cache}) "
                f"for feature_id={self.feature_id}; expected one of {sorted(VALID_STATE_CACHE_PAIRS)}."
            )

    @property
    def suppression_state(self) -> PocketSuppressionState:
        self.validate_state_consistency()
        # Byte 28 (state) is authoritative: 1 -> SUPPRESSED, 0 -> ACTIVE
        return (
            PocketSuppressionState.SUPPRESSED
            if self.state == 1
            else PocketSuppressionState.ACTIVE
        )

    def to_payload_bytes(self) -> bytes:
        self.validate_state_consistency()
        if self.raw_payload is not None:
            if len(self.raw_payload) != NO_PARAM_RECORD_PAYLOAD_LEN:
                raise CnfgObjsFormatError(
                    f"Corrupt raw_payload length {len(self.raw_payload)}; "
                    f"expected {NO_PARAM_RECORD_PAYLOAD_LEN}."
                )
            buf = bytearray(self.raw_payload)
            struct.pack_into("<I", buf, 26, self.state)
            struct.pack_into("<I", buf, 30, self.feature_id)
            struct.pack_into("<I", buf, 64, self.state_cache)
            return bytes(buf)

        buf = bytearray(NO_PARAM_RECORD_PAYLOAD_LEN)
        buf[0:26] = FIRST_RECORD_HEADER
        struct.pack_into("<I", buf, 26, self.state)
        struct.pack_into("<I", buf, 30, self.feature_id)
        struct.pack_into("<I", buf, 34, 0)  # reserved zero
        struct.pack_into("<H", buf, 38, 0)  # param_count = 0
        # [40:64] 24 zero bytes
        struct.pack_into("<I", buf, 64, self.state_cache)
        # [68:80] 12 zero bytes (10 + 2)
        buf[80:88] = RECORD_TRAILER
        return bytes(buf)


@dataclass(frozen=True)
class CnfgObjsDocument:
    """Parsed Default CnfgObjs stream."""

    records: Tuple[CnfgObjRecord, ...]
    is_baseline_empty: bool


def _parse_single_no_param_record(payload: bytes) -> CnfgObjRecord:
    if len(payload) != NO_PARAM_RECORD_PAYLOAD_LEN:
        raise CnfgObjsFormatError(
            f"Unsupported record length {len(payload)}; expected {NO_PARAM_RECORD_PAYLOAD_LEN} bytes."
        )
    if payload[0:26] != FIRST_RECORD_HEADER:
        raise CnfgObjsFormatError(
            f"Unrecognized CArchive class header {payload[0:26]!r}; expected {FIRST_RECORD_HEADER!r}."
        )
    state, feature_id, reserved_zero, param_count = struct.unpack_from("<IIIH", payload, 26)
    if reserved_zero != 0:
        raise CnfgObjsFormatError(
            f"Non-zero reserved field {reserved_zero:#x} in moPartConfigObject_c."
        )
    if param_count != 0:
        raise CnfgObjsFormatError(
            f"Unsupported param_count={param_count}; only 0-parameter override records are supported."
        )
    if payload[40:64] != b"\x00" * 24:
        raise CnfgObjsFormatError("Non-zero padding in bytes [42:66] of moPartConfigObject_c.")
    (state_cache,) = struct.unpack_from("<I", payload, 64)
    if payload[68:80] != b"\x00" * 12:
        raise CnfgObjsFormatError("Non-zero trailing padding in bytes [70:82] of moPartConfigObject_c.")
    if payload[80:88] != RECORD_TRAILER:
        raise CnfgObjsFormatError(
            f"Invalid record trailer {payload[80:88]!r}; expected {RECORD_TRAILER!r}."
        )
    rec = CnfgObjRecord(
        feature_id=feature_id,
        state=state,
        state_cache=state_cache,
        param_count=param_count,
        raw_payload=bytes(payload),
    )
    rec.validate_state_consistency()
    return rec


def parse_cnfgobjs(data: bytes) -> CnfgObjsDocument:
    """
    Parse and strictly validate a Default CnfgObjs binary stream.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise CnfgObjsFormatError("CnfgObjs input must be bytes-like.")
    raw = bytes(data)

    if raw == EMPTY_CNFGOBJS_TRAILER:
        return CnfgObjsDocument(records=(), is_baseline_empty=True)

    if len(raw) < 2:
        raise CnfgObjsFormatError(f"Truncated CnfgObjs stream ({len(raw)} bytes).")

    (count,) = struct.unpack_from("<H", raw, 0)
    if count == 0:
        raise CnfgObjsFormatError(
            "Invalid CnfgObjs stream: count=0 does not match canonical 12-byte baseline."
        )

    expected_len = 2 + count * NO_PARAM_RECORD_PAYLOAD_LEN
    if len(raw) != expected_len:
        raise CnfgObjsFormatError(
            f"Corrupt CnfgObjs length {len(raw)} for count={count}; expected {expected_len} bytes."
        )

    records: List[CnfgObjRecord] = []
    seen_ids: set[int] = set()
    for idx in range(count):
        offset = 2 + idx * NO_PARAM_RECORD_PAYLOAD_LEN
        chunk = raw[offset : offset + NO_PARAM_RECORD_PAYLOAD_LEN]
        rec = _parse_single_no_param_record(chunk)
        if rec.feature_id in seen_ids:
            raise CnfgObjsFormatError(
                f"Duplicate feature_id={rec.feature_id} in CnfgObjs stream."
            )
        seen_ids.add(rec.feature_id)
        records.append(rec)

    return CnfgObjsDocument(records=tuple(records), is_baseline_empty=False)


def serialize_cnfgobjs(doc: CnfgObjsDocument) -> bytes:
    """Serialize a validated CnfgObjsDocument back to exact native bytes."""
    if not doc.records:
        if not doc.is_baseline_empty:
            raise CnfgObjsFormatError("Cannot serialize empty record list unless marked baseline.")
        return EMPTY_CNFGOBJS_TRAILER

    seen_ids: set[int] = set()
    chunks = [struct.pack("<H", len(doc.records))]
    for rec in doc.records:
        rec.validate_state_consistency()
        if rec.feature_id in seen_ids:
            raise CnfgObjsFormatError(f"Duplicate feature_id={rec.feature_id} on serialize.")
        seen_ids.add(rec.feature_id)
        chunks.append(rec.to_payload_bytes())
    return b"".join(chunks)


def toggle_cnfgobjs_pocket(
    data: bytes,
    cut_id: int,
    target_state: PocketSuppressionState,
    *,
    expected_current_state: Optional[PocketSuppressionState] = None,
) -> bytes:
    """
    Transition a target blind Pocket feature in Default CnfgObjs.

    Rules:
    - Baseline empty stream (no override) is implicitly active:
      * Toggling to SUPPRESSED inserts a 90-byte (state=1, state_cache=0) override.
      * Toggling to ACTIVE when already baseline empty is a byte-for-byte no-op.
    - Existing override record:
      * If current state already equals target_state (e.g. (1, 0) or (1, 1) when
        target_state is SUPPRESSED, or (0, 1) when target_state is ACTIVE),
        preserves the existing record byte-for-byte (retaining (1, 1) untouched).
      * Transitioning ACTIVE (0, 1) -> SUPPRESSED writes (1, 0).
      * Transitioning SUPPRESSED ((1, 0) or (1, 1)) -> ACTIVE writes (0, 1) and
        retains the explicit override record.
    - Unrelated records in multi-record streams are preserved byte-for-byte.
    """
    if cut_id <= 0:
        raise CnfgObjsFormatError(f"Invalid cut_id={cut_id}; must be > 0.")

    doc = parse_cnfgobjs(data)
    matching_indices = [i for i, r in enumerate(doc.records) if r.feature_id == cut_id]
    if len(matching_indices) > 1:
        raise CnfgObjsFormatError(f"Multiple CnfgObjs records found for cut_id={cut_id}.")

    if not matching_indices:
        if expected_current_state == PocketSuppressionState.SUPPRESSED:
            raise CnfgObjsFormatError(
                f"Contradictory state: expected cut_id={cut_id} to be suppressed, "
                "but no override record exists in CnfgObjs."
            )
        if target_state == PocketSuppressionState.ACTIVE:
            return serialize_cnfgobjs(doc)

        new_rec = CnfgObjRecord(
            feature_id=cut_id,
            state=1,
            state_cache=0,
            param_count=0,
            raw_payload=None,
        )
        updated = CnfgObjsDocument(
            records=doc.records + (new_rec,),
            is_baseline_empty=False,
        )
        return serialize_cnfgobjs(updated)

    idx = matching_indices[0]
    existing = doc.records[idx]
    current_state = existing.suppression_state

    if expected_current_state is not None and current_state != expected_current_state:
        raise CnfgObjsFormatError(
            f"Contradictory CnfgObjs state for cut_id={cut_id}: found {current_state.value}, "
            f"expected {expected_current_state.value}."
        )

    # Same-state no-op preserves existing bytes verbatim (crucial for (1, 1)).
    if current_state == target_state:
        return serialize_cnfgobjs(doc)

    target_tuple = (1, 0) if target_state == PocketSuppressionState.SUPPRESSED else (0, 1)
    updated_rec = CnfgObjRecord(
        feature_id=existing.feature_id,
        state=target_tuple[0],
        state_cache=target_tuple[1],
        param_count=0,
        raw_payload=existing.raw_payload,
    )
    new_records = list(doc.records)
    new_records[idx] = updated_rec
    return serialize_cnfgobjs(CnfgObjsDocument(records=tuple(new_records), is_baseline_empty=False))


# --- Keywords XML <Extrusion> Stanza Transition ---

_EXTRUSION_OPEN_TAG_RE = re.compile(
    r"<Extrusion(?P<attrs>(?:\s+[^<>\"']*(?:\"[^\"]*\"|'[^']*'))*\s*)(?P<selfclose>/?)>",
    re.DOTALL,
)


def _has_valid_xml_start(payload: bytes) -> bool:
    """Return True if payload starts directly with an XML declaration, root tag, or BOM."""
    if payload.startswith((b"\xff\xfe", b"\xfe\xff", b"\xef\xbb\xbf")):
        return True
    stripped = payload.lstrip(b" \t\r\n")
    return stripped.startswith(b"<")


def strip_keywords_framing_prefix(raw_bytes: bytes) -> Tuple[bytes, bytes]:
    """
    Separate the witnessed 0x86 framing byte from the XML payload if present.

    Accepts:
    - b'\\x86' followed immediately by a valid XML payload start (e.g. b'<?xml ', BOM, or '<')
    - Unprefixed well-formed XML / BOM payloads (prefix returned as b'')

    Rejects any other non-XML leading framing byte or bare 0x86 without XML payload.
    """
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        raise KeywordsXmlFormatError("Keywords stream must be bytes-like.")
    raw = bytes(raw_bytes)
    if not raw:
        raise KeywordsXmlFormatError("Keywords stream is empty.")

    if raw.startswith(KEYWORDS_FRAMING_PREFIX):
        xml_part = raw[1:]
        if not xml_part or not _has_valid_xml_start(xml_part):
            raise KeywordsXmlFormatError(
                "Keywords stream starts with 0x86 framing byte, but remaining payload does not start with XML."
            )
        return KEYWORDS_FRAMING_PREFIX, xml_part

    if not _has_valid_xml_start(raw):
        raise KeywordsXmlFormatError(
            f"Unsupported non-XML leading byte {raw[:1]!r} in Keywords stream; "
            "only witnessed 0x86 framing prefix or direct XML/BOM is accepted."
        )
    return b"", raw


def _detect_xml_encoding(xml_payload: bytes) -> str:
    """Detect XML encoding from BOM or XML declaration without mutating content."""
    if xml_payload.startswith(b"\xff\xfe"):
        return "utf-16-le"
    if xml_payload.startswith(b"\xfe\xff"):
        return "utf-16-be"
    if xml_payload.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    head = xml_payload[:200].decode("ascii", errors="ignore")
    m = re.search(r"""<\?xml[^>]*encoding\s*=\s*["']([^"']+)["']""", head, re.IGNORECASE)
    if m:
        return m.group(1)
    return "utf-8"


def _parse_extrusion_open_tag(tag_text: str) -> Dict[str, str]:
    """
    Parse an opening <Extrusion ...> tag using xml.etree.ElementTree to validate
    well-formed XML and decode XML entities (&amp;, &quot;, &#...;, etc.) reliably.
    """
    probe = tag_text if tag_text.endswith("/>") else tag_text[:-1] + "/>"
    try:
        elem = ET.fromstring(probe)
    except ET.ParseError as exc:
        raise KeywordsXmlFormatError(f"Malformed <Extrusion> start tag: {exc}") from exc
    if elem.tag != "Extrusion":
        raise KeywordsXmlFormatError(f"Unexpected element tag {elem.tag!r}.")
    return dict(elem.attrib)


def _escape_xml_attr(value: str) -> str:
    """Escape attribute value for double-quoted XML output."""
    return xml_escape(value, {'"': "&quot;"})


def toggle_keywords_extrusion(
    xml_bytes: bytes,
    cut_id: int,
    parent_sketch_id: int,
    target_state: PocketSuppressionState,
    *,
    expected_current_state: Optional[PocketSuppressionState] = None,
) -> bytes:
    """
    Transition a blind Pocket <Extrusion> opening tag inside the Keywords XML stream.

    Preserves any witnessed 0x86 framing prefix, preserves every byte outside the
    matched opening tag verbatim, preserves document encoding, and validates XML
    well-formedness before and after the localized tag replacement.
    """
    if cut_id <= 0 or parent_sketch_id <= 0:
        raise KeywordsXmlFormatError("cut_id and parent_sketch_id must be positive integers.")

    prefix, xml_payload = strip_keywords_framing_prefix(xml_bytes)
    encoding = _detect_xml_encoding(xml_payload)
    try:
        text = xml_payload.decode(encoding)
    except UnicodeDecodeError as exc:
        raise KeywordsXmlFormatError(f"Failed decoding Keywords XML with {encoding}: {exc}") from exc

    # Validate overall XML well-formedness first so corrupt XML is never patched.
    try:
        ET.fromstring(text)
    except ET.ParseError as exc:
        raise KeywordsXmlFormatError(f"Malformed Keywords XML document: {exc}") from exc

    cut_id_str = str(cut_id)
    parent_id_str = str(parent_sketch_id)
    matched_spans: List[Tuple[int, int, Dict[str, str], str]] = []

    for match in _EXTRUSION_OPEN_TAG_RE.finditer(text):
        full_tag = match.group(0)
        attrs = _parse_extrusion_open_tag(full_tag)
        if attrs.get("id") == cut_id_str:
            matched_spans.append((match.start(), match.end(), attrs, match.group("selfclose")))

    if not matched_spans:
        raise KeywordsXmlFormatError(f"No <Extrusion> element found with id={cut_id_str!r}.")
    if len(matched_spans) > 1:
        raise KeywordsXmlFormatError(
            f"Multiple <Extrusion> elements found with duplicate id={cut_id_str!r}."
        )

    start, end, attrs, selfclose = matched_spans[0]
    if "Name" not in attrs:
        raise KeywordsXmlFormatError(
            f"<Extrusion id={cut_id_str!r}> is missing required 'Name' attribute."
        )
    feature_name = attrs["Name"]

    has_dissectable = (
        attrs.get("Dissectable") == "true"
        and attrs.get("DissectableRoot") == "true"
        and "DissectableChildren" in attrs
    )
    is_suppressed_cut = (
        attrs.get("Type") == "Cut-Extrude"
        and "Dissectable" not in attrs
        and "DissectableChildren" not in attrs
        and "DissectableRoot" not in attrs
    )

    if has_dissectable and not is_suppressed_cut:
        if attrs.get("DissectableChildren") != parent_id_str:
            raise KeywordsXmlFormatError(
                f"Parent sketch mismatch on <Extrusion id={cut_id_str!r}>: "
                f"expected DissectableChildren={parent_id_str!r}, "
                f"found {attrs.get('DissectableChildren')!r}."
            )
        allowed_active = {"id", "Name", "Dissectable", "DissectableChildren", "DissectableRoot"}
        extra = set(attrs.keys()) - allowed_active
        if extra:
            raise KeywordsXmlFormatError(
                f"Unsupported attributes {sorted(extra)} on active <Extrusion id={cut_id_str!r}>."
            )
        current_state = PocketSuppressionState.ACTIVE
    elif is_suppressed_cut and not has_dissectable:
        allowed_suppressed = {"id", "Name", "Type"}
        extra = set(attrs.keys()) - allowed_suppressed
        if extra:
            raise KeywordsXmlFormatError(
                f"Unsupported attributes {sorted(extra)} on suppressed <Extrusion id={cut_id_str!r}>."
            )
        current_state = PocketSuppressionState.SUPPRESSED
    else:
        raise KeywordsXmlFormatError(
            f"Contradictory or unrecognized attribute set on <Extrusion id={cut_id_str!r}>: {attrs!r}."
        )

    if expected_current_state is not None and current_state != expected_current_state:
        raise KeywordsXmlFormatError(
            f"Contradictory Keywords XML state for id={cut_id_str!r}: "
            f"found {current_state.value}, expected {expected_current_state.value}."
        )

    # Same-state no-op preserves the original opening tag bytes verbatim (including
    # any original entity/quote style or attribute ordering on the existing tag).
    if current_state == target_state:
        return prefix + xml_payload

    escaped_name = _escape_xml_attr(feature_name)
    if target_state == PocketSuppressionState.ACTIVE:
        new_tag = (
            f'<Extrusion id="{cut_id_str}" Name="{escaped_name}" '
            f'Dissectable="true" DissectableChildren="{parent_id_str}" '
            f'DissectableRoot="true"{selfclose}>'
        )
    else:
        new_tag = (
            f'<Extrusion id="{cut_id_str}" Name="{escaped_name}" '
            f'Type="Cut-Extrude"{selfclose}>'
        )

    updated_text = text[:start] + new_tag + text[end:]
    try:
        ET.fromstring(updated_text)
    except ET.ParseError as exc:
        raise KeywordsXmlFormatError(f"Patched Keywords XML failed validation: {exc}") from exc

    encoded_payload = updated_text.encode(encoding)
    # Re-attach original BOM if Python's named codec (e.g. utf-16-le) stripped it
    if xml_payload.startswith(b"\xff\xfe") and not encoded_payload.startswith(b"\xff\xfe"):
        encoded_payload = b"\xff\xfe" + encoded_payload
    elif xml_payload.startswith(b"\xfe\xff") and not encoded_payload.startswith(b"\xfe\xff"):
        encoded_payload = b"\xfe\xff" + encoded_payload
    elif xml_payload.startswith(b"\xef\xbb\xbf") and not encoded_payload.startswith(b"\xef\xbb\xbf"):
        encoded_payload = b"\xef\xbb\xbf" + encoded_payload

    return prefix + encoded_payload


def toggle_blind_pocket_metadata(
    cnfgobjs_bytes: bytes,
    keywords_xml_bytes: bytes,
    cut_id: int,
    parent_sketch_id: int,
    target_state: PocketSuppressionState,
    *,
    expected_current_state: Optional[PocketSuppressionState] = None,
) -> Tuple[bytes, bytes]:
    """
    Atomically validate and transition both Default CnfgObjs and Keywords XML
    for a blind Pocket suppression toggle.
    """
    doc = parse_cnfgobjs(cnfgobjs_bytes)
    cnfg_rec = next((r for r in doc.records if r.feature_id == cut_id), None)
    cnfg_inferred = (
        cnfg_rec.suppression_state if cnfg_rec is not None else PocketSuppressionState.ACTIVE
    )

    if expected_current_state is not None and cnfg_inferred != expected_current_state:
        raise SuppressionToggleError(
            f"CnfgObjs state ({cnfg_inferred.value}) contradicts expected_current_state "
            f"({expected_current_state.value}) for cut_id={cut_id}."
        )

    new_keywords = toggle_keywords_extrusion(
        keywords_xml_bytes,
        cut_id=cut_id,
        parent_sketch_id=parent_sketch_id,
        target_state=target_state,
        expected_current_state=cnfg_inferred,
    )
    new_cnfgobjs = toggle_cnfgobjs_pocket(
        cnfgobjs_bytes,
        cut_id=cut_id,
        target_state=target_state,
        expected_current_state=cnfg_inferred,
    )
    return new_cnfgobjs, new_keywords


# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the target SOLIDWORKS Keywords pitch without reserializing unrelated XML (Gemini)."""
from decimal import Decimal, ROUND_HALF_UP
from xml.parsers import expat


def update_pitch(xml_bytes, name, count, old_mm, new_mm, *, direction=1):
    if type(count) is not int or count not in (2, 3):
        raise ValueError("count must be 2 or 3")
    for value in (old_mm, new_mm):
        pitch = Decimal(str(value))
        if not (Decimal(10) < pitch and (count - 1) * pitch + Decimal(10) < Decimal(40)):
            raise ValueError("pitch out of bounds")
    return update_indexed_pitch(xml_bytes, name, count, old_mm, new_mm, direction=direction)


def update_indexed_pitch(xml_bytes, name, count, old_mm, new_mm, *, direction=1):
    """Change only the indexed length of a two- or three-instance pattern with native owner 51."""
    if direction not in (1, 2):
        raise ValueError("Unknown pattern direction")
    count_name, pitch_name = ("D1", "D3") if direction == 1 else ("D2", "D4")
    if not isinstance(xml_bytes, (bytes, bytearray)):
        raise TypeError("xml_bytes must be bytes")
    if type(count) is not int or count not in (2, 3):
        raise ValueError("count must be 2 or 3")
    q, div = Decimal("0.01"), Decimal("25.4")
    old_d, new_d = Decimal(str(old_mm)), Decimal(str(new_mm))
    for p in (old_d, new_d):
        if not p.is_finite() or p <= 0:
            raise ValueError("invalid indexed pattern pitch")
    # The SOLIDWORKS inch display in these documents drops trailing zeros.
    # Its native 12.75 mm control stores "0.5".
    def display(value):
        return str((value / div).quantize(q, ROUND_HALF_UP)).rstrip("0").rstrip(".").encode("ascii")
    old_b, new_b = display(old_d), display(new_d)
    if xml_bytes.startswith((b"<", b"\xef\xbb\xbf")):
        off = 0
    elif xml_bytes[:1] == b"\x86" and xml_bytes[1:].startswith((b"<", b"\xef\xbb\xbf")):
        off = 1
    else:
        raise ValueError("invalid XML prefix")
    body = bytes(xml_bytes[off:])
    p = expat.ParserCreate("utf-8")
    depth, in_feat, feat_hits, dim = 0, False, 0, None
    count_hits, count_text, pitch_hits, pitch_start, pitch_text, pitch_span = 0, [], 0, None, [], None

    def fail(*_):
        raise ValueError("DTD not allowed")

    def bad_markup(*_):
        if dim is not None:
            raise ValueError("unexpected markup in Dimension")

    def start(tag, attrs):
        nonlocal depth, in_feat, feat_hits, dim, count_hits, pitch_hits, pitch_start
        depth += 1
        if depth == 1 and tag != "Keywords":
            raise ValueError("unexpected native Keywords root")
        if depth == 2 and attrs.get("id") == "51":
            if tag != "Feature" or attrs.get("Name") != name or attrs.get("Type") != "LPattern":
                raise ValueError("native Keywords owner differs from the terminal pattern")
            feat_hits += 1
            if feat_hits > 1:
                raise ValueError("duplicate Feature")
            in_feat = True
        elif in_feat and depth == 3 and tag == "Dimension":
            dn = attrs.get("Name")
            if dn == count_name:
                count_hits += 1
                if count_hits > 1:
                    raise ValueError(f"duplicate {count_name}")
                dim = count_name
                count_text.clear()
            elif dn == pitch_name:
                pitch_hits += 1
                if pitch_hits > 1:
                    raise ValueError(f"duplicate {pitch_name}")
                dim, pitch_start = pitch_name, None
                pitch_text.clear()
        elif in_feat and depth > 3 and dim is not None:
            raise ValueError("nested markup in Dimension")

    def char(data):
        nonlocal pitch_start
        if dim == count_name:
            count_text.append(data)
        elif dim == pitch_name:
            if pitch_start is None:
                pitch_start = p.CurrentByteIndex
            pitch_text.append(data)

    def end(_):
        nonlocal depth, in_feat, dim, pitch_span
        if in_feat and depth == 3 and dim is not None:
            if dim == count_name and "".join(count_text) != str(count):
                raise ValueError(f"{count_name} count mismatch")
            if dim == pitch_name:
                pitch_end = p.CurrentByteIndex
                if pitch_start is None or body[pitch_start:pitch_end] != old_b or "".join(pitch_text).encode("utf-8") != old_b:
                    raise ValueError(f"{pitch_name} text mismatch or entity-bearing")
                pitch_span = (pitch_start, pitch_end)
            dim = None
        elif in_feat and depth == 2:
            in_feat = False
        depth -= 1

    p.StartDoctypeDeclHandler = fail
    p.CommentHandler = p.ProcessingInstructionHandler = p.StartCdataSectionHandler = bad_markup
    p.StartElementHandler, p.CharacterDataHandler, p.EndElementHandler = start, char, end
    p.Parse(body, True)
    if feat_hits != 1 or count_hits != 1 or pitch_hits != 1 or pitch_span is None:
        raise ValueError("target Feature or Dimension not found")
    s, e = pitch_span
    return bytes(xml_bytes[:off + s]) + new_b + bytes(xml_bytes[off + e:])

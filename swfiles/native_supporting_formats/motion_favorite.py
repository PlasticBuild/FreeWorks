"""Parse the measured SOLIDWORKS Design Library Motion favorite records."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from math import isfinite
import re
from struct import iter_unpack, pack, unpack_from


VERSION = 4020
STRING = b"\xff\xfe\xff"
FAVORITE_CLASS = b"\xff\xff\x01\x00\x0f\x00moAEMFavorite_c"
SPLINE_CLASS = b"\xff\xff\x01\x00\x11\x00moSimSplineData_c"
MOTOR_FIELDS = ("Description", *(f"Dimension {n}" for n in range(6)),
                "Direction Sense", "Driving Type", "Expression", "Motion Type")
TORQUE_FIELDS = ("Description", "End Time", "Expression", "Final Value", "Initial Value",
                 "Linear Force", "OptionMask", "Reverse Direction", "Start Time")
LAYOUTS = {
    "Linear Damper": ("Constant", "Description", "NonLinearExponent"),
    "Torsional Damper": ("Constant", "Description", "NonLinearExponent"),
    "Linear Spring": ("Coil Diameter", "Constant", "Damper Checked", "Description",
                      "Natural Length", "NonLinearExponent", "Number of Coil Turns", "Wire Diameter"),
    "Torsional Spring": ("Constant", "Damper Checked", "Description", "Natural Angle", "NonLinearExponent", "Reverse Direction"),
    "Linear Motor": MOTOR_FIELDS,
    "Rotational Motor": MOTOR_FIELDS,
    "Linear Force": ("Description", "Expression", "Linear Force", "OptionMask", "Reverse Direction"),
    "Torque": TORQUE_FIELDS,
}
LINEAR_SUMMARY = re.compile(r"Damper Type: Linear\nExpression: F = cv\^2\nConstant\(k\): ([0-9]+\.[0-9]{2}) N/\(mm/s\)\n")
LINEAR_SUMMARY_FORMAT = "Damper Type: Linear\nExpression: F = cv^2\nConstant(k): {value:.2f} N/(mm/s)\n"
FIXED_DECIMAL = re.compile(r"[0-9]+\.[0-9]{16}")


@dataclass(frozen=True)
class StringRecord:
    value: str
    start: int
    end: int


@dataclass(frozen=True)
class MotionFavorite:
    version: int
    title: StringRecord
    kind: StringRecord
    summary: StringRecord
    fields: tuple[tuple[StringRecord, StringRecord], ...]
    interpolation: tuple[tuple[float, float], ...]
    interpolation_kind_word: int | None

    def properties(self):
        return {name.value: value.value for name, value in self.fields}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def read_string(raw, offset):
    require(0 <= offset <= len(raw) - 4 and raw[offset:offset+3] == STRING,
            f"Expected counted Unicode operand at {offset}")
    units = raw[offset+3]
    end = offset + 4 + 2 * units
    require(units < 255 and end <= len(raw), f"Unsupported counted Unicode operand at {offset}")
    try:
        value = raw[offset+4:end].decode("utf-16le")
    except UnicodeDecodeError as error:
        raise ValueError(f"Invalid Unicode operand at {offset}") from error
    require(all(ch == "\n" or ch.isprintable() for ch in value), f"Unexpected control text at {offset}")
    return StringRecord(value, offset, end)


def encoded_string(text):
    body = text.encode("utf-16le")
    require(len(body) // 2 < 255, "The Motion favorite string is too long")
    return STRING + bytes((len(body) // 2,)) + body


def parse_favorite(raw):
    """Read all fields of one measured favorite family without application code."""
    prefix = pack("<I", VERSION) + FAVORITE_CLASS
    require(raw.startswith(prefix), "Unsupported Motion favorite class or version")
    title = read_string(raw, len(prefix))
    kind = read_string(raw, title.end)
    summary = read_string(raw, kind.end)
    count_at = summary.end
    require(len(raw) >= count_at + 4, "Missing Motion favorite record count")
    count, = unpack_from("<I", raw, count_at)
    has_spline = kind.value == "Rotational Motor"
    fields_in_order = LAYOUTS.get(kind.value)
    require(fields_in_order and title.value and summary.value and count == len(fields_in_order),
            "Unsupported Motion favorite kind or field count")
    offset = count_at + 4
    fields = []
    for _ in range(count):
        name = read_string(raw, offset)
        value = read_string(raw, name.end)
        fields.append((name, value))
        offset = value.end
    if has_spline:
        require(raw[offset:offset+len(SPLINE_CLASS)] == SPLINE_CLASS,
                "Missing measured rotary interpolation type")
        offset += len(SPLINE_CLASS)
        require(len(raw) >= offset + 8, "Truncated interpolation record header")
        code, size = unpack_from("<2I", raw, offset)
        offset += 8
        require(code == 1 and size >= 2 and len(raw) == offset + size * 16,
                "Unexpected rotary interpolation sample section")
        samples = tuple(iter_unpack("<2d", raw[offset:]))
        require(all(isfinite(x) and isfinite(y) for x, y in samples)
                and all(a[0] < b[0] for a, b in zip(samples, samples[1:])),
                "Interpolation samples are not finite and ordered")
    else:
        require(raw[offset:] == b"\x00\x00", "Unexpected Motion favorite trailer")
        code, samples = None, ()
    keys = tuple(name.value for name, _value in fields)
    require(keys == fields_in_order, "Unexpected Motion favorite property order")
    favorite = MotionFavorite(VERSION, title, kind, summary, tuple(fields), samples, code)
    require(favorite.properties().get("Description") == title.value,
            "Favorite title differs from its measured Description")
    return favorite


def linear_damper_constant(favorite):
    """Return the verified display coefficient and its counted scalar record."""
    require(favorite.kind.value == "Linear Damper", "The measured writer only supports Linear Damper")
    fields = {name.value: value for name, value in favorite.fields}
    scalar = fields["Constant"]
    summary = LINEAR_SUMMARY.fullmatch(favorite.summary.value)
    require(summary and fields["NonLinearExponent"].value == "2" and FIXED_DECIMAL.fullmatch(scalar.value),
            "Unexpected measured Linear Damper summary or coefficient layout")
    displayed = Decimal(summary[1])
    require(displayed > 0 and Decimal(scalar.value) == displayed * 1000,
            "Linear Damper display and stored coefficients disagree")
    return displayed, scalar


def _coefficient(displayed_constant):
    try:
        target = Decimal(str(displayed_constant))
        require(target.is_finite() and target > 0 and target == target.quantize(Decimal(".01")),
                "Expected a positive coefficient with at most two displayed decimal places")
    except InvalidOperation as error:
        raise ValueError("Unsupported Linear Damper coefficient magnitude or precision") from error
    return target


def author_linear_damper(title, displayed_constant):
    """Encode the measured legacy linear damper without an input favorite."""
    require(title.strip() and all(character.isprintable() for character in title),
            "Give the Linear Damper a printable name")
    coefficient = _coefficient(displayed_constant)
    kind = "Linear Damper"
    summary = LINEAR_SUMMARY_FORMAT.format(value=coefficient)
    fields = dict(zip(LAYOUTS[kind], (format(coefficient * 1000, ".16f"), title, "2"), strict=True))
    output = bytearray(pack("<I", VERSION) + FAVORITE_CLASS)
    for value in (title, kind, summary):
        output.extend(encoded_string(value))
    output.extend(pack("<I", len(fields)))
    for name, value in fields.items():
        output.extend(encoded_string(name))
        output.extend(encoded_string(value))
    output.extend(b"\0\0")
    readback = parse_favorite(output)
    require(linear_damper_constant(readback)[0] == coefficient and readback.properties() == fields,
            "New Linear Damper failed a complete typed readback")
    return bytes(output)


def write_linear_damper(raw, displayed_constant):
    """Edit the measured display value and its corresponding stored decimal field."""
    favorite = parse_favorite(raw)
    old, scalar = linear_damper_constant(favorite)
    target = _coefficient(displayed_constant)
    if target == old:
        return raw
    current_summary = favorite.summary
    displayed_summary = LINEAR_SUMMARY.fullmatch(current_summary.value)
    before, after = displayed_summary.span(1)
    summary = current_summary.value[:before] + format(target, ".2f") + current_summary.value[after:]
    native = format(target * 1000, ".16f")
    edits = ((current_summary, summary), (scalar, native))
    data = raw
    for record, text in reversed(edits):
        data = data[:record.start] + encoded_string(text) + data[record.end:]
    readback = parse_favorite(data)
    require(linear_damper_constant(readback)[0] == target and
            readback.properties() == favorite.properties() | {"Constant": native},
            "Edited Linear Damper failed a complete typed readback")
    return data

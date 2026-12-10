"""Encode one observed 17000 relation manager and its drafting defaults.

The defaults recipe separates serialized strings and repeated unit objects
from numeric settings whose semantics are incomplete. It has no user history.
"""

from argparse import ArgumentParser
import json
from pathlib import Path
from runpy import run_path
from struct import pack


HERE = Path(__file__).resolve().parent
RECORDS = run_path(str(HERE / "part-records.py"))
BEGIN = RECORDS["class_tag"]("moRelMgr_c")
END = RECORDS["class_tag"]("moEnvFolder_c")
STRING_TAG = bytes.fromhex("fffeff")
LENGTH_UNIT_TAG = pack("<H", 0x800a)
SCHEMA_BODY_SIZE = 17310


def dimension_length_records():
    outer = bytearray(RECORDS["unit_base"](rule=0, step=1, places=1, kind=2))
    outer[:4] = pack("<I", 3)
    return LENGTH_UNIT_TAG + outer + bytes(4) + RECORDS["unit_base"]() + bytes(2)


def numeric_defaults(data):
    return [len(data), [[index, value] for index, value in enumerate(data) if value]]


def observe_defaults(region):
    """Characterize a measured relation-free default; used to make the recipe once."""
    if not region.startswith(BEGIN) or len(region) != len(BEGIN) + SCHEMA_BODY_SIZE:
        raise ValueError("Unrecognized default relation-manager extent")
    remaining = region[len(BEGIN):]
    if remaining[:4] != bytes(4):
        raise ValueError("This defaults recipe requires an empty equation manager")
    rows = []
    start = position = 0
    unit = dimension_length_records()
    while position < len(remaining):
        if remaining.startswith(unit, position):
            end, row = position + len(unit), ["unit"]
        elif remaining.startswith(STRING_TAG, position) and position + 4 <= len(remaining):
            count = remaining[position + 3]
            end = position + 4 + 2 * count
            if count == 255 or end > len(remaining):
                raise ValueError("Unexpected non-compact drafting string")
            row = ["text", remaining[position + 4:end].decode("utf-16-le")]
        else:
            position += 1
            continue
        if start != position:
            rows.append(["settings", *numeric_defaults(remaining[start:position])])
        rows.append(row)
        start = position = end
    if start != len(remaining):
        rows.append(["settings", *numeric_defaults(remaining[start:])])
    if sum(row[0] == "unit" for row in rows) != 8:
        raise ValueError("Drafting units disagree with the known class map")
    return rows


def encode(records, *, font=None):
    payload = bytearray(BEGIN)
    for kind, *values in records:
        if kind == "text":
            value, = values
            if font is not None and value == "Century Gothic":
                value = font
            payload.extend(RECORDS["wide"](value))
        elif kind == "unit":
            payload.extend(dimension_length_records())
        elif kind == "settings":
            size, fields = values
            data = bytearray(size)
            for offset, value in fields:
                data[offset] = value
            payload.extend(data)
        else:
            raise ValueError(f"Unknown drafting record kind {kind}")
    return bytes(payload)


def encode_defaults(path, *, font=None):
    return encode(json.loads(path.read_text(encoding="utf-8")), font=font)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("recipe", type=Path)
    args = parser.parse_args()
    config = args.config.read_bytes()
    begin, end = config.index(BEGIN), config.index(END)
    source = config[begin:end]
    recipe = observe_defaults(source)
    if encode(recipe) != source:
        raise ValueError("Measured detailing recipe did not round-trip")
    with args.recipe.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("[\n")
        handle.write(",\n".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in recipe))
        handle.write("\n]\n")
    print(f"Generated a typed recipe with {len(recipe)} records; native shape settings size {len(source)} bytes")


if __name__ == "__main__":
    main()

"""Read and edit primary diameter and linear precision in the measured ISO drafting standard."""

from argparse import ArgumentParser
from base64 import b64decode
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from struct import pack_into, unpack_from
import zlib


LENGTH = 17599
MAGIC = bytes.fromhex("68420000ffff01000e00") + b"moDetailDefs_c"
BASELINE_DIGEST = "67e42039ea1f2ee9b8470f894e0544a9ae33c842a9fb0e13edf9ef072f254738"
DIAMETER = (4662,4692)
LINEAR = (1135,1165)
DEFAULTS = Path(__file__).with_name("iso_drafting_defaults.json")


@dataclass(frozen=True)
class DraftingPrecision:
    diameter_decimals: int
    linear_decimals: int


def _valid(value):
    return type(value) is int and 0 <= value <= 8


def _write_pair(data, offsets, value):
    for offset in offsets:
        pack_into("<I",data,offset,value)


def _read_pair(data, offsets):
    value,copy = (unpack_from("<I",data,offset)[0] for offset in offsets)
    if not _valid(value) or value != copy:
        raise ValueError("The native primary precision copies disagree or lie outside 0–8")
    return value


def read_standard(data):
    if len(data) != LENGTH or not data.startswith(MAGIC):
        raise ValueError("Expected the measured SOLIDWORKS ISO-MODIFIED drafting standard")
    diameter,linear = _read_pair(data,DIAMETER),_read_pair(data,LINEAR)
    normalized = bytearray(data)
    _write_pair(normalized,DIAMETER,2)
    _write_pair(normalized,LINEAR,4)
    if sha256(normalized).hexdigest() != BASELINE_DIGEST:
        raise ValueError("Unsupported native drafting layout or additional settings")
    return DraftingPrecision(diameter,linear)


def update_standard(data, *, diameter_decimals=None, linear_decimals=None):
    original = read_standard(data)
    diameter = original.diameter_decimals if diameter_decimals is None else diameter_decimals
    linear = original.linear_decimals if linear_decimals is None else linear_decimals
    if not (_valid(diameter) and _valid(linear)):
        raise ValueError("Use an integer precision from 0 to 8 for each field")
    changed = bytearray(data)
    _write_pair(changed,DIAMETER,diameter)
    _write_pair(changed,LINEAR,linear)
    if read_standard(changed) != DraftingPrecision(diameter,linear):
        raise ValueError("The edited drafting standard could not be read back")
    return bytes(changed)


def author_standard(*, diameter_decimals, linear_decimals):
    """Fill the measured precision fields in the bundled neutral ISO settings."""
    if not (_valid(diameter_decimals) and _valid(linear_decimals)):
        raise ValueError("Use an integer precision from 0 to 8 for each field")
    with DEFAULTS.open("rb") as asset:
        raw = asset.read(4097)
    if len(raw) > 4096:
        raise ValueError("The bundled ISO drafting defaults exceed their size limit")
    defaults = json.loads(raw)
    if (defaults.get("source_sha256") != BASELINE_DIGEST
            or defaults.get("format") != "ISO-MODIFIED precision defaults v17000"):
        raise ValueError("Unrecognized bundled ISO drafting defaults")
    decoder = zlib.decompressobj()
    try:
        data = decoder.decompress(b64decode(defaults["settings_zlib_base64"], validate=True), LENGTH + 1)
    except zlib.error as error:
        raise ValueError("Invalid compressed ISO drafting defaults") from error
    if not decoder.eof or decoder.unused_data or len(data) != LENGTH or read_standard(data) != DraftingPrecision(0, 0):
        raise ValueError("The bundled ISO drafting defaults failed validation")
    return update_standard(data, diameter_decimals=diameter_decimals, linear_decimals=linear_decimals)


def write_standard(source, output, *, diameter_decimals=None, linear_decimals=None):
    if (source.suffix.casefold() != ".sldstd" or output.suffix.casefold() != ".sldstd" or
            source.resolve() == output.resolve()):
        raise ValueError("Choose separate input and output .sldstd files")
    with source.open("rb") as handle:
        data = handle.read(LENGTH+1)
    changed = update_standard(data,diameter_decimals=diameter_decimals,linear_decimals=linear_decimals)
    with output.open("xb") as handle:
        handle.write(changed)
    return read_standard(changed)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--diameter-decimals",type=int)
    parser.add_argument("--linear-decimals",type=int)
    precision = write_standard(**vars(parser.parse_args()))
    print(f"Diameter {precision.diameter_decimals} decimals, linear {precision.linear_decimals} decimals")

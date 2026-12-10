"""Serialize the measured single-version part History record."""

from pathlib import Path
from runpy import run_path
from struct import pack


SERIAL = run_path(str(Path(__file__).with_name("definition.py")))


def encode(*, stream_version=17000, date_code=2024282, saved_model=True):
    if not 0 <= date_code < (1 << 24):
        raise ValueError("The native date code occupies 24 bits")
    class_tag, wide = SERIAL["class_tag"], SERIAL["wide"]
    part_version = pack("<I6xI", 1, 0x6ad70b1f) + wide("") + pack("<I", stream_version)
    date_history = pack("<5I10x", 1, date_code | (int(saved_model) << 24), 0, 0xffffffff, 20)
    return (class_tag("moVersionHistory_c") + part_version
            + class_tag("moDateCodeHistory_c") + date_history)

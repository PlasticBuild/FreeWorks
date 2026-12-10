"""Write the version biography without any source machine information."""

from pathlib import Path
from runpy import run_path
from struct import pack


SERIAL = run_path(str(Path(__file__).with_name("definition.py")))


def encode(*, record=True, path="", environment_token=0x547a5000, path_token=0x04e975c1):
    class_tag, wide = SERIAL["class_tag"], SERIAL["wide"]
    header = class_tag("moBiography_c") + pack("<I", int(record))
    if not record:
        return header

    # One version row. The platform tuple identifies the compatible record
    # schema. It carries no current machine properties or path locations.
    version_data = pack("<9I", 17000, 2024282, 1, 9, 16, 2, 10, 0, 26300)
    locale_data = wide("") + pack("<H12x", 0x0409)
    previous_paths = (wide("") + bytes(12)) * 6
    environment = pack("<QI", 0, environment_token)
    path_slots = [""] * 5 + [path]
    saved_paths = b"".join(wide(value) + pack("<IBBIH", 3, 0, 0xa0, path_token, 0) for value in path_slots)
    return header + version_data + locale_data + previous_paths + environment + saved_paths

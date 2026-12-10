"""Encode the assembly Config-0 header, document settings, and drafting records."""

from argparse import ArgumentParser
from pathlib import Path
from runpy import run_path
from struct import pack_into


HERE = Path(__file__).resolve().parent
PART = HERE.parent / "history-structure-expansion/config"
BODY = run_path(str(PART / "part-records.py"))
DETAIL = run_path(str(PART / "detailing-records.py"))


def encode_prefix(title, ending_size, *, length_hint=0.0, template=False):
    archive = BODY["Archive"]()
    archive.object("moAssembly_c")
    root_size = len(archive.data)
    archive.put("3I", 0, 0, BODY["VERSION"])
    archive.object("moNodeName_c")
    archive.text(title)
    archive.data.extend(BODY["named_fields"](identifier=0, flags=256))
    archive.put("I", 0)

    appearance = len(archive.data)
    BODY["visual_defaults"](archive)
    for offset in (26, 34):
        pack_into("<I", archive.data, appearance + offset, 0xc0c0c0)
    pack_into("<d", archive.data, appearance + 62, 1.0)
    pack_into("<I", archive.data, appearance + 166, 0xffffffff)

    units = len(archive.data)
    BODY["units_table"](archive)
    pack_into("<d", archive.data, units + 95, length_hint)
    archive.object("moUnitComponent_c")
    archive.put("H12x", 2)
    archive.object("moTransRefPlaneData_c")
    archive.put("6IBII", 1, 1, 0x00f78453, 0x00672305, 95, 0, 0, 0, 0)
    archive.put("16x2dIH", 1000, 1e-8, 2, 0)
    archive.put("4I78xI8x", 0xaaaaaaaa, 0xbbbbbbbb, 0, int(not template), 101)
    section_size = len(archive.data)
    archive.put("I6xI8xII", 0, 100, 10000, 0x10000000)
    pack_into("<I", archive.data, root_size, section_size - root_size - 4)
    pack_into("<I", archive.data, section_size, len(archive.data) - section_size - 4 + ending_size)
    return bytes(archive.data)


def drafting():
    data = bytearray(DETAIL["encode_defaults"](PART / "default-drafting-records.json"))
    pack_into("<d", data, 2661, 0.0)
    data[14687] = 0
    return bytes(data)


def encode_configuration(title, *, template=False, datum=False):
    tail = run_path(str(HERE / "encode-config-tail.py"))["encode"](template=template, datum=datum)
    ending = drafting() + tail
    header = encode_prefix(title, len(ending), length_hint=.49 if datum else 0.0, template=template)
    return header + ending


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("empty", type=Path)
    parser.add_argument("datum", type=Path)
    args = parser.parse_args()
    api = run_path(str(HERE.parent / "standalone-feature-writer.py"))
    for source, hint in ((args.empty, 0.0), (args.datum, 0.49)):
        native = api["read_archive"](source).streams["Contents/Config-0"].expanded
        rel = native.index(DETAIL["BEGIN"])
        end = native.index(DETAIL["END"], rel)
        typed = encode_prefix("AssemblyCoreWorking", len(native) - rel, length_hint=hint) + drafting()
        if typed != native[:end]:
            differences = [(i, want, have) for i, (want, have) in enumerate(zip(native[:end], typed)) if want != have]
            raise ValueError(f"Assembly config header differs {len(typed)}/{end} bytes, first differences {differences[:20]}")
        print(f"{source.name}: generated and byte-matched {end} assembly configuration bytes")

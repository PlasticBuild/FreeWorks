"""Author a source-free native A4 drawing with an aligned Front and Right pair."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from struct import pack
from xml.etree.ElementTree import Element, fromstring, tostring


HERE = Path(__file__).resolve().parent
FRONT = run_path(str(HERE.parent / "front/write-front-view.py"))
SPEC = run_path(str(HERE / "right-field-spec.py"))
RECORDS = run_path(str(HERE / "right-drawing-fields.py"))["RECORDS"]
DEFINITION, DISPLAY, KEYWORDS, HEADER = (SPEC[k] for k in ("DEFINITION", "DISPLAY", "KEYWORDS", "HEADER"))
ALIGNMENT_PATH = HERE.parents[2] / "drawing/standalone-projected-layout.py"
if not ALIGNMENT_PATH.is_file():
    ALIGNMENT_PATH = HERE.parents[1] / "drawing-multiple-view/projected_layout.py"
ALIGNMENT = run_path(str(ALIGNMENT_PATH))


def identity(output, model, **kwargs):
    if model.name.casefold() != SPEC["MODEL"].casefold():
        raise ValueError(f"Use the qualified companion part name {SPEC['MODEL']}")
    values = FRONT["identity"](output, model, **kwargs)
    right_alias = values["model_title"] + "-2"
    values.update(right=SPEC["RIGHT"], right_alias=right_alias, right_bucket=right_alias + "@" + SPEC["RIGHT"])
    return values


def adjust_placement(definition, display, right_x_mm, shared_y_mm):
    api = ALIGNMENT
    front_x, right_x, shared_y = (SPEC[k] / 1000 for k in ("FRONT_X", "RIGHT_X", "SHARED_Y"))
    right_target, y_target = right_x_mm / 1000, shared_y_mm / 1000
    if not (front_x < right_target <= api["PAGE"][0] - api["RIGHT_X_MARGIN"] and .025 <= y_target <= .185):
        raise ValueError("Position the aligned Front and Right views within the A4 sheet")
    front_at = api["unique"](definition, api["FRONT"])
    right_label_at = api["unique"](definition, api["RIGHT"]) + 22
    fixed_sheet = " " * 15
    layout = api["ProjectedLayout"](fixed_sheet, "", "", "", SPEC["NOTE"],
                                    front_x, right_x, shared_y, front_at, right_label_at)
    if not api["near"](right_target, right_x):
        api["move_right"](definition, display, layout, right_target)
    if not api["near"](y_target, shared_y):
        api["move_aligned_y"](definition, display, layout, y_target)


def typed_records(values, right_x_mm, shared_y_mm):
    if values["note"] != SPEC["NOTE"]:
        raise ValueError("The generated drawing requires the measured note and glyph extents")
    raw = {}
    for name, (size, fields) in RECORDS.items():
        fixed = {key: " " * width for _, key, width in SPEC["TEXT"][name]}
        raw[name] = bytearray(FRONT["EMIT"](size, fields, strings=fixed))
    adjust_placement(raw[DEFINITION], raw[DISPLAY], right_x_mm, shared_y_mm)
    streams = {
        name: FRONT["replace_strings"](data, SPEC["TEXT"][name], values) for name, data in raw.items()
    }
    begin, end = SPEC["HEADER_BOUNDS"]
    header_slots = tuple(
        (offset - begin, field, width) for offset, field, width in SPEC["TEXT"][DEFINITION]
        if begin <= offset < end
    )
    streams[HEADER] = FRONT["replace_strings"](SPEC["make_header"](raw[DEFINITION]), header_slots, values)
    return streams


def keywords(values):
    root = fromstring(FRONT["keywords"](values)[1:])
    for index, number, name, kind in ((5, 17, "Detail Folder3", "Detail Folder"),
                                      (6, 19, "Plane4", "Plane"), (8, 21, "Plane5", "Plane")):
        root.insert(index, Element("Feature", id=str(number), Name=name, Type=kind))
    root.insert(list(root).index(root.findall("Reference")[1]), Element(
        "Reference", id="16", Name=values["right_alias"], Type=values["model_title"] + "-",
    ))
    sheet_sketch = root.findall("Sketch")[-1]
    for number, name in ((20, "Sketch4"), (22, "Sketch5")):
        root.insert(list(root).index(sheet_sketch), Element(
            "Sketch", id=str(number), Name=name, Type="Sketch",
        ))
    for owner in (root.find("Sheet"), root):
        front = owner.find("View")
        right = Element(front.tag, {**front.attrib, "Name": values["right"]})
        right.text = front.text
        owner.insert(list(owner).index(front), right)
    return bytes((0x86,)) + tostring(root, encoding="utf-8", xml_declaration=True) + b"\r\n"


def make_streams(values, right_x_mm=SPEC["RIGHT_X"], shared_y_mm=SPEC["SHARED_Y"]):
    streams = FRONT["EMPTY"]["make_streams"]()
    streams.update(typed_records(values, right_x_mm, shared_y_mm))
    streams.update({
        KEYWORDS: keywords(values),
        "DWG/DWG_HEADER": pack("<HH", 0, 2),
        "SheetPreviews/SheetNames": pack("<H", 1) + FRONT["WIDE"](values["sheet"]) + bytes(4),
        "ThirdPtyStore/VisualStates_DisplayPane": pack("<II", 17000, 0),
        "_DL_VERSION_17000/DLUpdateStamp": pack("<IH", 103, 0),
    })
    layout = ALIGNMENT["read_layout"](streams[DEFINITION], streams[KEYWORDS])
    if not (ALIGNMENT["near"](layout.right_x, right_x_mm / 1000)
            and ALIGNMENT["near"](layout.y, shared_y_mm / 1000)):
        raise ValueError("Placement readback differs from the generated Front/Right request")
    return streams


def write(output, model, *, right_x_mm=SPEC["RIGHT_X"], shared_y_mm=SPEC["SHARED_Y"], **options):
    streams = make_streams(identity(output, model, **options), right_x_mm, shared_y_mm)
    archive = FRONT["EMPTY"]["NATIVE"]["build"](streams)
    restored = FRONT["EMPTY"]["ARCHIVE"]["parse_archive"](archive)
    if {name: entry.expanded for name, entry in restored.streams.items()} != streams:
        raise ValueError("Generated two-view file failed archive readback")
    with output.open("xb") as file:
        file.write(archive)
    print(f"{sha256(archive).hexdigest()}  {output.name}, {len(streams)} streams")
    return output


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("--right-x-mm", type=float, default=SPEC["RIGHT_X"])
    parser.add_argument("--shared-y-mm", type=float, default=SPEC["SHARED_Y"])
    parser.add_argument("--sheet", default="FreeWorks-A4")
    parser.add_argument("--view", default="Drawing View1")
    write(**vars(parser.parse_args()))

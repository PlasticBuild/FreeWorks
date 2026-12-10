# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the measured 15 mm Detail crop on either qualified 16 mm layout."""

from dataclasses import dataclass
from hashlib import sha256
from math import hypot, isclose
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree import ElementTree


DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
HEADER = "Header2"
GEOMETRY = "Contents/VBLists"
KEYWORDS = "swXmlContents/KeyWords"
PROPERTIES = "docProps/ISolidWorksInformation.xml"
HISTORY = "_MO_VERSION_17000/History"
MODEL = "FreeWorks-Drawing-Cylinder-R10.SLDPRT"
CODEC = Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"
SOURCE_SHA = "f5dbdae0f6f2030901bf828d0b0da1cae20bd8cfcbeecc6bc3193dba13f06424"

PARENT_SCALE = 2.0
PARENT_CENTER = (.13874999999999998, .081625)
SKETCH_CENTER_X = .008
DETAIL_SCALE = 4.0

# These endpoint measurements include the child projection recomputation.
# The shape-specific child center and bounds are measured, not interpolated.
DETAIL_CENTER = (.18921527383340359, .081656546282861925)
DETAIL_OUTLINE = (.1810153011872789, .0414566091136081, .26141527024129241, .12185653374353476)
DETAIL_MODEL_BOUNDS = (.1852153011872789, .0456566091136081, .2572152702412924, .11765653374353477)
STOCK_CENTER = (.18921528239130653, .0816565621153457)
STOCK_OUTLINE = (.17861528605405638, .03905660313228199, .26381528537451493, .12425653972486088)
STOCK_MODEL_BOUNDS = (.1828152860540564, .043256603132281995, .25961528537451495, .12005653972486088)
CLASS_TAG = b"\xff\xff\x01\x00"
CLASSES = (
    (13070, "moDrawingRefPlnData_c"),
    (16192, "moDetailCircle_c"),
    (17579, "moDetailView"),
    (17840, "moDetailViewLabel_c"),
    (18011, "moLabelAttachPoint_c"),
    (18572, "moTextDataLabel_c"),
    (25284, "moCompDetailCircle_c"),
)

# Guard the relative owner windows, masking only checked f64s and two observed
# 0/1 flags on the shared Drawing/Header aggregate and the Detail circle.
OWNER_RECORDS = {
    DEFINITION: (
        (2526, 2622, "drawing aggregate", (2614,), "d3d05b53e4a3abfbda9b89a14cc016e3c601a19df25dbb44ba05d50d588abcd4"),
        (13649, 13701, "Front profile", (), "4fa07eb7ecaa9ca5486de0c25a69cff8c90eee9d7adb1505fdca5c24b9b97cfc"),
        (16192, 17579, "Detail circle", (17336,), "111de65244414b1acdb4c9cfe9f2de53293d2065d1b1fc76dc87c52ec8cda4d3"),
        (17579, 18100, "child view and label attachment", (), "0b006cce5c6b25deb2651adc4c326cf2763ba350df61d9c881231f728c2f4561"),
        (18279, 18330, "label point", (), "82da69fe68124a0a1c678cb1baf58eea241d0099d7c3c110329cefc505dffe3b"),
        (20711, 20788, "paired label points", (), "ab8c78866273e66d3ef37b22bf41a655216e2eebf858a01868db1bb5352d7ca4"),
        (22725, 22825, "model placement and inverse", (), "0cdcce3342d79dc8af988285792d0091bf90dbc26b55de33baf773c7d8088f85"),
        (23496, 23552, "second inverse placement", (), "08712c522f3267ae990210829b77d06a4da20cdb17ed606c053427889c56d427"),
        (24785, 25011, "child transform and bounds", (), "614feef0b20bcf96571eb57c48c28e6c74e16a1f08e28606d9b8dc316c7733fd"),
        (25284, 25327, "child owner", (), "e655c8b683ab26970efcae4fa44d6bd1fc5e8b1e5c2197365f6bfd2fd9dab1d7"),
        (25596, 25644, "child projected extent", (), "4d4f75cdba57eb8074a4f5321979b6d81f74e3e20c4bd0535bfc71d4b427ca70"),
    ),
    HEADER: (
        (2473, 2569, "header aggregate", (2561,), "d3d05b53e4a3abfbda9b89a14cc016e3c601a19df25dbb44ba05d50d588abcd4"),
    ),
    DISPLAY: (
        (3949, 4420, "crop display", (), "f26b40f7e0e6804550d020267b616b9ffa6c19dab2a9a47d19dd45e4f6776f8e"),
        (6170, 7190, "child display", (), "d226e7f1b5dca292426bcec0c3d7e070df2ad56ee7ade1ab3f5bc1dfec00b5e2"),
    ),
}


@dataclass(frozen=True)
class CropLayout:
    detail_shift: int
    aggregate_shift: int
    cache_hashes: tuple[str, ...]

    def at(self, stream, offset):
        if stream == HEADER or (stream == DEFINITION and offset < 2700):
            return offset + self.aggregate_shift
        if stream == DEFINITION:
            return offset + self.detail_shift
        return offset


LAYOUTS = {
    (49492, 2641, 7305): CropLayout(0, 0, ("cd1ebb3c782243eea8a5719e80efd7133116f3ceafbaadfb232f0afd8759c8ce",)),
    (49610, 2609, 7305): CropLayout(-14, -32, (
        "a8ff5aac8561c1ea7b40305e69184121c7a60629f10b9f70901e6a04817b1c25",
        "385adc5fe7d3a1aa99f1a83512830704bd42310eeb35bb83f75c806be41a30b1",
    )),
}


@dataclass(frozen=True)
class DetailCrop:
    layout: CropLayout
    radius_mm: int
    rim: str
    paper_center: tuple[float, float]
    sketch_center_x: float


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fields_for_measured_crop(radius_mm=15, rim="right", *, paper_center=PARENT_CENTER, sketch_center_x=SKETCH_CENTER_X):
    """Return f64 fields relative to the measured crop anchors in run05 coordinates."""
    radius = radius_mm / 1000
    paper_x, paper_y = paper_center
    if radius_mm == 16:
        detail_x, detail_y = STOCK_CENTER
        bounds = (*STOCK_OUTLINE, *STOCK_MODEL_BOUNDS)
        label_paper_y, title_y, subtitle_y = .03972160313228199, .035195908601824734, .030670214071367476
        parent_title_y = .10128825714285716
        display_title_y, display_title_z = .09898801975525703, -7.3749662510896365e-16
    else:
        detail_x, detail_y = DETAIL_CENTER
        bounds = (*DETAIL_OUTLINE, *DETAIL_MODEL_BOUNDS)
        label_paper_y, title_y, subtitle_y = .0421216091136081, .03759591458315084, .03307022005269358
        parent_title_y = .10028825714285719
        display_title_y, display_title_z = .0979913340409713, -7.305368059647236e-16

    local_radius = radius / PARENT_SCALE
    if rim == "top":
        front_dx, front_dy = .007650438047704284, .0023389736377818987
        rim_dx, rim_dy = 0.0, local_radius
        paper_dx, paper_dy = 0.0, radius
    else:
        front_dx, front_dy = local_radius, 0.0
        rim_dx, rim_dy = local_radius, 0.0
        paper_dx, paper_dy = radius, 0.0

    _, bottom, right, top = bounds[:4]
    sheet_left = .09855
    aggregate = {
        0: (sheet_left + right) / 2,
        24: right,
        32: top,
        56: bottom,
        72: hypot(right - sheet_left, top - bottom) / 2,
    }

    definition = {2534 + offset: value for offset, value in aggregate.items()}
    definition.update({
        13679: sketch_center_x + front_dx, 13687: front_dy,
        16405: parent_title_y,
        16580: sketch_center_x + rim_dx, 16588: rim_dy,
        18069: label_paper_y, 18296: label_paper_y,
        20724: label_paper_y, 20756: label_paper_y,
        22739: detail_x, 22747: detail_y,
        22788: -detail_x / DETAIL_SCALE, 22796: -detail_y / DETAIL_SCALE,
        23516: -detail_x / DETAIL_SCALE, 23524: -detail_y / DETAIL_SCALE,
        24806: detail_x, 24814: detail_y,
        24971: detail_x, 24979: detail_y,
        25604: detail_x - .04, 25612: detail_y - .04,
        25620: detail_x + .04, 25628: detail_y + .04,
    })
    definition.update((24907 + 8 * index, value) for index, value in enumerate(bounds))

    endpoint_x, endpoint_y = paper_x + paper_dx, paper_y + paper_dy
    display = {
        3981: endpoint_x, 3989: endpoint_y, 4005: endpoint_x, 4013: endpoint_y,
        4361: display_title_y, 4369: display_title_z,
        6234: title_y, 6528: subtitle_y,
        6769: detail_x, 6777: detail_y, 7153: detail_x, 7161: detail_y,
    }
    display.update((6806 + 8 * index, value) for index, value in enumerate(bounds))
    header = {2481 + offset: value for offset, value in aggregate.items()}
    return {DEFINITION: definition, DISPLAY: display, HEADER: header}


def verify_links(streams):
    index = streams[KEYWORDS]
    require(index.startswith(b"\x86<?xml") and len(index) < 100000 and b"<!" not in index,
            "Unqualified native Detail view index")
    try:
        root = ElementTree.fromstring(index[1:])
    except (ElementTree.ParseError, UnicodeError) as exc:
        raise ValueError("Invalid native Detail view index XML") from exc
    sheets = root.findall("./Sheet")
    require(root.tag == "Keywords" and len(sheets) == 1, "Expected a single native Detail sheet")
    sheet, = sheets
    require(sheet.get("Name") == "CheckA4" and sheet.get("id") == "4" and sheet.findtext("PaperSize") == "A4" and
            sheet.findtext("ScaleNumerator") == "2.000000" and sheet.findtext("ScaleDenominator") == "1.000000",
            "Expected a 2:1 A4 native Detail parent sheet")
    require(len(root.findall('./Feature[@id="18"][@Name="Detail Circle1"][@Type="Detail Circle"]')) == 1,
            "Missing the measured native crop owner ID 18")
    views = {"Front XY", "Detail View A (4 : 1)"}
    for owner in (root, sheet):
        rows = owner.findall("./View")
        require(len(rows) == 2 and {row.get("Name") for row in rows} == views and
                all(row.get("id") == "0" and row.get("Description") == "Default" and
                    (row.text or "").casefold() == MODEL.casefold() for row in rows),
                "Native views do not bind the measured Default part")

    props = streams[PROPERTIES]
    binding = b'<property name="SW-Config-Model-View-Sheet-List" pid="30"><vt:lpstr>'
    require(props.count(binding) == 1, "Expected one native model binding property")
    _, _, value = props.partition(binding)
    value, end, _ = value.partition(b"</vt:lpstr></property>")
    fields = value.split(b"@")
    require(end and len(fields) == 12 and fields[:4] == [b"2:", b"", b"Default", b"0"] and
            fields[5:9] == [b"Front XY", b"CheckA4", b"Default", b"0"] and
            fields[10:] == [b"Detail View A (4 : 1)", b"CheckA4"] and fields[4] == fields[9] and
            fields[4].replace(b"\\", b"/").rsplit(b"/", 1)[-1].lower() == MODEL.lower().encode("ascii"),
            "Native view link properties do not bind the same measured part")


def close(left, right):
    return isclose(left, right, abs_tol=1e-12, rel_tol=0.0)


def verify_owners(streams, layout, fields):
    definition = streams[DEFINITION]
    for offset, name in CLASSES:
        encoded = name.encode("ascii")
        token = CLASS_TAG + pack("<H", len(encoded)) + encoded
        require(definition.count(token) == 1 and definition.startswith(token, layout.at(DEFINITION, offset)),
                f"Unqualified native {name} owner")

    for stream, records in OWNER_RECORDS.items():
        covered = set()
        for start, end, label, flags, expected in records:
            shift = layout.at(stream, start) - start
            region = bytearray(streams[stream][start + shift:end + shift])
            for flag in flags:
                require(region[flag - start] in (0, 1), f"Unqualified native {label} flag")
                region[flag - start] = 0
            for field in fields[stream]:
                if start <= field and field + 8 <= end:
                    region[field - start:field - start + 8] = bytes(8)
                    covered.add(field)
            require(sha256(region).hexdigest() == expected, f"Unqualified native {label} record")
        require(covered == fields[stream].keys(), f"Crop operands lack an owner in {stream}")


def inspect(streams):
    """Read the guarded 4:1 Detail and classify its measured crop radius and rim."""
    require({DEFINITION, HEADER, DISPLAY, GEOMETRY, KEYWORDS, PROPERTIES, HISTORY} <= streams.keys(),
            "Incomplete native Detail drawing")
    lengths = tuple(len(streams[name]) for name in (DEFINITION, HEADER, DISPLAY))
    require(lengths in LAYOUTS, "Unqualified native Detail crop layout")
    layout = LAYOUTS[lengths]
    require(sha256(streams[GEOMETRY]).hexdigest() in layout.cache_hashes, "Unqualified native Detail source cache")
    require(len(streams[HISTORY]) == 101, "Unqualified native Detail history")
    verify_links(streams)

    definition = streams[DEFINITION]
    center_at = layout.at(DEFINITION, 16556)
    local_x, local_y, local_z, rim_x, rim_y, rim_z = unpack_from("<6d", definition, center_at)
    paper_x, paper_y = unpack_from("<2d", streams[DISPLAY], 4029)
    require(close(local_x, SKETCH_CENTER_X) and close(local_y, 0.0) and close(local_z, 0.0) and close(rim_z, 0.0) and
            close(paper_x, PARENT_CENTER[0]) and close(paper_y, PARENT_CENTER[1]), "Unexpected native crop anchors")
    radius = PARENT_SCALE * hypot(rim_x - local_x, rim_y - local_y)
    require(close(radius, .015) or close(radius, .016), "Unmeasured native Detail crop radius")
    radius_mm = round(radius * 1000)
    rim = "top" if close(rim_x, local_x) else "right"
    require(rim == "right" or (radius_mm == 16 and layout.detail_shift == 0), "Unmeasured native crop rim orientation")

    expected = fields_for_measured_crop(radius_mm, rim, paper_center=(paper_x, paper_y), sketch_center_x=local_x)
    verify_owners(streams, layout, expected)
    for stream, fields in expected.items():
        for offset, value in fields.items():
            absolute = layout.at(stream, offset)
            actual, = unpack_from("<d", streams[stream], absolute)
            require(close(actual, value), f"Unexpected native crop operand in {stream} at {absolute}")
    return DetailCrop(layout, radius_mm, rim, (paper_x, paper_y), local_x)


def rewrite(raw, radius_mm, *, codec=None):
    """Repack a qualified source with the measured 16-to-15 mm crop fields."""
    require(radius_mm in (15, 16), "Only the measured 15 mm crop transition is supported")
    if codec is None:
        codec = run_path(str(CODEC))
    archive = codec["parse_archive"](raw)
    original = {name: row.expanded for name, row in archive.streams.items()}
    before = inspect(original)
    if radius_mm == before.radius_mm:
        return raw
    require(radius_mm == 15, "The measured standalone crop transition changes 16 mm to 15 mm")
    fields = fields_for_measured_crop(paper_center=before.paper_center, sketch_center_x=before.sketch_center_x)
    changed = {}
    for name, operands in fields.items():
        source = bytearray(archive.streams[name].expanded)
        for offset, value in operands.items():
            pack_into("<d", source, before.layout.at(name, offset), value)
        changed[name] = bytes(source)

    output = codec["rewrite_archive"](archive, changed, relocate=True)
    checked = codec["parse_archive"](output)
    require(checked.streams.keys() == archive.streams.keys(), "Crop archive inventory changed")
    for name, old in archive.streams.items():
        new = checked.streams[name]
        require(new.expanded == changed.get(name, old.expanded), f"Changed unexpected crop payload {name}")
        if name not in changed:
            require(raw[old.payload:old.end] == output[new.payload:new.end], f"Changed packed crop payload {name}")
    after = inspect({name: row.expanded for name, row in checked.streams.items()})
    require(after == DetailCrop(before.layout, 15, "right", before.paper_center, before.sketch_center_x),
            "Repacked crop changed its source layout or anchors")
    return output

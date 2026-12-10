"""Generate document-level records for the measured empty assembly schema."""

from pathlib import Path
from runpy import run_path
from struct import pack, pack_into
from uuid import UUID
import xml.etree.ElementTree as ET


WORK = Path(__file__).resolve().parents[2]
PART = run_path(str(WORK / "source-less-native-structure" / "definition.py"))
HEADER = run_path(str(WORK / "source-less-native-structure" / "model-header-branch" / "model-header.py"))
class_tag, wide = PART["class_tag"], PART["wide"]
ASSEMBLY_SCHEMA = UUID("83a33d36-27c5-11ce-bfd4-00400513bb57")
ASSEMBLY_FONTS = (
    "ArcLenDim", "LinearDimExt", "LinearDim", "ChamferDim", "Auxilliary", "Sketch", "BendDown", "Callout",
    "Explodelines", "CosmeticThread", "Hidden", "AngOrdinateDim", "Detail", "Visible", "OrdinateDimExt",
    "BreakLines", "Dimensions", "Section", "ChamferDimExt", "Crosshatch", "EmphasizedOutline", "ViewArrow",
    "Adjoining Component", "AngleDimExt", "TanHidden", "ArcLenDimExt", "EnvelopComponent", "DiameterDim",
    "AngleDim", "OrdinateDim", "DiameterDimExt", "AngOrdinateDimExt", "CalloutExt", "RadialDim", "TanVisible",
    "Centerlines", "BendUp", "SpeedpakVisible", "RadialDimExt", "DetailBorder",
)


def assembly_camera(measured_visuals=True):
    camera = bytearray(PART["camera_defaults"]())
    camera[20:36] = ASSEMBLY_SCHEMA.bytes_le
    if measured_visuals:
        pack_into("<4d", camera, 146, .03096782820097245, 0, 0, 1)
        pack_into("<3Hf2H", camera, 178, 0x300, 0x100, 0x200,
                  2.3292284767606475e-10, 0x1400, 0x7a00)
    return bytes(camera)


def definition_mode(template):
    mode = bytes(6) + bytes([int(template)]) + bytes(15)
    trailer = pack("<QI", 0xffffffffffffffff, 0x00012035) + bytes(1)
    return mode + trailer


def definition_bom():
    bom = class_tag("moBomInfoMgr_c") + pack("<IHIIBBH", 0, 2, 0x9589, 0, 3, 2, 0)
    return bom


def definition(*, template=False, minimal_styles=True, measured_visuals=True):
    return (assembly_camera(measured_visuals) + PART["drafting_defaults"](minimal=minimal_styles)
            + definition_mode(template) + definition_bom() + PART["journal_defaults"]())


def assembly_drafting(*, minimal=False):
    tag = class_tag("uiLineFontMgr_c")
    settings = PART["drafting_defaults"](minimal=minimal)
    if minimal:
        return settings + pack("<H", 1)
    styles = settings[:settings.index(tag)]
    config_rows = bytearray()
    for index, key in enumerate(ASSEMBLY_FONTS):
        config_rows.extend(wide(key))
        config_rows.extend(class_tag("uiLFConfig_c") if index == 0 else pack("<H", 0x800d))
        style = PART["FONT_ALIASES"].get(key, "CONTINUOUS")
        weight = 1 if key == "Visible" else 2 if key in ("Section", "ViewArrow", "EmphasizedOutline") else 0
        config_rows.extend(wide(style) + pack("<HfH", weight, -1.0, 2 if key == "EmphasizedOutline" else 0))
    return styles + tag + pack("<H", len(ASSEMBLY_FONTS)) + config_rows + pack("<H", 1)


def assembly_journal():
    journal = bytearray(PART["journal_defaults"]())
    title_end = len(class_tag("uoJournal_c", schema=0)) + len(wide("Design Journal.doc"))
    journal[title_end + 37] = 1
    pack_into("<d", journal, title_end + 211, 0.0)
    assembly_defaults = wide("") * 2 + pack("<8xd12xd4xd4x6I", .0127, .75, .000125, 1, 1, 1, 1, 0, 10)
    return bytes(journal) + assembly_defaults


def complete_definition(*, template=False, minimal_styles=False):
    """Emit the assembly Definition without an environment or authorship record."""
    return (assembly_camera() + assembly_drafting(minimal=minimal_styles) + definition_mode(template)
            + definition_bom() + assembly_journal())


def history(*, template=False, date_code=2024282):
    version_record = pack("<I6xI", 1, 0x6ad70b20) + wide("") + pack("<I", 17000)
    date_records = pack("<5I10x", 1, date_code | (int(not template) << 24), 0, 0xffffffff, 20)
    return class_tag("moVersionHistory_c") + version_record + class_tag("moDateCodeHistory_c") + date_records


def empty_biography():
    return class_tag("moBiography_c") + pack("<I", 0)


def empty_objects():
    return pack("<I", 0) + wide("") * 2


def empty_component_tree(title, *, created=1728388800):
    root = ET.Element("swSolidWorks", xmlns="http://www.solidworks.com/sw2003/schema",
                      swObjCount="3", swVersion="17000")
    header = ET.SubElement(root, "swHeader", swObjCount="1")
    ET.SubElement(header, "swFile", id="3", swDocType="ASSEMBLY", swCreationTime=str(created),
                  swPath=title + ".SLDASM")
    models = ET.SubElement(root, "swModelList", swObjCount="1")
    ET.SubElement(models, "swModel", id="2", swName=title, swConfigurationName="Default", swConfigurationId="0",
                  swLastModifiedStamp="103", swConfigurationFlags="-2147221120", swFileRef="3",
                  swAssemblyFeatureEffectedComponents="")
    configs = ET.SubElement(root, "swConfigurationList", swObjCount="1")
    ET.SubElement(configs, "swConfiguration", id="1", swName="Default", swID="0", swReference=title,
                  swMostRecentConfiguration="YES", swConfigurationNeedsUpdate="NO", swDefeatureConfiguration="NO",
                  swModelRef="2")
    ET.SubElement(root, "swExtFeatureList", swObjCount="0")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def model_header(title, *, template=False, created=1728388800, template_created=1728388800, datum_name=None):
    """Emit the observed assembly identity and known default object log."""
    roles = (
        (0, "Assem2"), (2, "Annotations"), (3, "Front Plane"), (4, "Top Plane"),
        (5, "Right Plane"), (6, "Origin"), (7, "Lights and Cameras"), (8, "Design Binder"),
        (9, "Comments"), (10, "Live Section Planes"), (11, "Mates"), (12, "Ambient"),
        (13, "Directional1"), (14, "Directional2"), (15, "Directional3"), (16, "Equations"),
        (17, "Notes"), (18, "Notes1___EndTag___"), (19, "Markups"), (20, "Sensors"),
        (21, "Favorites"), (22, "History"), (23, "Selection Sets"),
    )
    if datum_name:
        roles += ((25, datum_name),)
    archive = HEADER["Archive"]()
    archive.object("moHeader_c")
    archive.write("I", 1)
    for author in ("FreeWorks", ""):
        archive.object("su_CStringArray", schema=0)
        archive.write("H", 1)
        archive.string(author)
    archive.object("suObList")
    archive.write("H", len(roles))
    for object_id, role in roles:
        events = ((0, "Created"), (1, "Modified")) if 3 <= object_id <= 6 or object_id == 25 else ((0, "Created"),)
        archive.object("moLogs_c")
        archive.write("H", len(events))
        for event, label in events:
            archive.object("moStamp_c")
            archive.write("HII", event, 0, created if object_id == 25 else template_created)
            archive.string(label)
        archive.write("I", object_id)
        archive.string(role)
    snapshot = created + 2
    header_revision = 102 if template else 105 if datum_name else 103
    archive.write("IIHI", template_created, 26 if datum_name else 24, 0, header_revision)
    archive.object("moExtObject_c")
    archive.object("moCStringHandle_c")
    archive.string("" if template else title + ".SLDASM")
    archive.object("moCStringHandle_c")
    archive.string(title)
    archive.write("HBI", 3, 0, created)
    for _ in range(3):
        archive.string("")
    archive.write("BBIIIi", 0, 8, snapshot, 1, 0, -1)
    archive.string("Default")
    archive.write("16xI8xI18xII", 101, created, 4, snapshot)
    archive.object("suObList")
    archive.write("H12xI2iI60xI", 0, 1 if template else 2, -1, -1, 2, 1)
    return bytes(archive.data)

"""Author the measured Detail A label owner and annotation attachment."""

from struct import pack, pack_into, unpack_from

from .detail_glyphs import _advance, _f32
from .detail_history import anchor, class_tag, require, wide


LABEL_TEMPLATE = "<VLNAME> <VLLABEL>\r\n<VLSCALE> <VLSCALEV>"
ATTACH_POINT = (.22121528571428564, .06919657142857144, 0.)
PAPER_ANCHOR = (.22121528571428561, .03972160313228199, 0.)
FOLDER_REF = 0x010b
VIEW_REF = 0x0109


def author_label_header(front):
    """Emit 732 bytes up to the first child text data owner."""
    tags = {name: class_tag(name) for name in
            ("moCompNote_c", "moNoteData_c", "moGenericText_c", "moTextDataLineHead_c")}
    at = {name: anchor(front, tag) for name, tag in tags.items()}
    component = front[at["moCompNote_c"] + len(tags["moCompNote_c"]):at["moNoteData_c"]]
    require(len(component) == 82 and component[42:58] == bytes([255]) * 16,
            "Unexpected inherited Front note component")

    source_name = wide("FreeWorks-Note")
    named = at["moNoteData_c"] + len(tags["moNoteData_c"]) + 2
    require(front.startswith(source_name, named) and unpack_from("<H", front, named - 2) == (0x8036,),
            "Unexpected source note owner")
    note_start = named + len(source_name)
    note_tail = bytearray(front[note_start:note_start + 26])
    require(unpack_from("<2H", note_tail, 22) == (0x0086, 1),
            "The Front note no longer binds its measured folder")
    pack_into("<H", note_tail, 22, FOLDER_REF)

    generic = at["moGenericText_c"]
    front_attrs = bytearray(front[generic + 73:generic + 177])
    require(wide("RECHECK R10!") in front[generic:generic + 73] and
            unpack_from("<I", front_attrs) == (0x15,) and front_attrs[6] == 0,
            "Unexpected note text attributes")
    pack_into("<I", front_attrs, 0, 0x0b)
    front_attrs[6] = 1
    pack_into("<2d", front_attrs, 58, 1.e-6, 1.e-6)

    line_start = at["moTextDataLineHead_c"] + len(tags["moTextDataLineHead_c"])
    line_head = bytearray(front[line_start:line_start + 148])
    require(unpack_from("<2I", line_head) == (0, 11) and wide("$$.") in line_head,
            "Unexpected native Front text line head")
    width = 0.
    for char in "DETAIL A":
        width = _f32(width + _advance(char))
    pack_into("<I", line_head, 4, 0x13)
    pack_into("<f", line_head, 12, width)

    label = (class_tag("moDetailViewLabel_c") + pack("<4H", 0, FOLDER_REF, 0, 0x8098) + component
             + pack("<2H", 0x809a, 0x8044) + wide("DetailItem3") + note_tail)
    # These fields agree across the measured A saves. The first double has an
    # unknown origin and is retained at its measured value for the A label.
    style = pack("<2d2I3d2I6x", -7.574178091316389e-16, .0004149999999999987, 4, 1, 0., -.00175, 0., 1, 1)
    attachment = (class_tag("moLabelAttachPoint_c") + pack("<6dI2H", *ATTACH_POINT, *PAPER_ANCHOR, 0, VIEW_REF, 0)
                  + bytes(47) + style + pack("<H", 0x809f) + wide(LABEL_TEMPLATE) + pack("<3d", *PAPER_ANCHOR)
                  + front_attrs + pack("<4H", 0x80a1, 0x80a3, 8, 0x80a5) + line_head)
    require(len(label) == 171 and len(attachment) == 561, "Unexpected child label or attachment framing")
    return bytes(label + attachment)

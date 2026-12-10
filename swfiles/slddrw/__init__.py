# SPDX-License-Identifier: LGPL-2.1-or-later
"""General native SOLIDWORKS drawing (.slddrw) reading and editing without SOLIDWORKS.

reader (sheets, views, notes, dimension hook), writer (Save As edits into a copy of the source),
fcbridge (FreeCAD TechDraw pages with linked editable parts). The measured readers in
swfiles/native_*drawing* keep priority; this package handles every other drawing.
"""


def set_dimension_reader(func):
    """Install a dimension decoder: func(definition_bytes, keywords_xml_bytes) -> list of dicts."""
    from . import reader
    reader.dimension_reader = func


def set_dimension_editor(func):
    """Install a dimension label mover: func(definition_bytes, name, (x, y) metres) -> definition_bytes."""
    from . import writer
    writer.dimension_label_editor = func


def install_gemini_dims():
    """Wire Gemini's slddrw_dims package (job G-DRW1) in when it is present next to swfiles."""
    try:
        from slddrw_dims import dims, edit
    except ImportError:
        return False
    set_dimension_reader(dims.read_dimensions)
    set_dimension_editor(edit.move_dimension_text)
    return True

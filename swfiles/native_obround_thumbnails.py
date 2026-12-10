# SPDX-License-Identifier: LGPL-2.1-or-later
"""Remove stale embedded raster thumbnails from this obround's ZIP-format 2024 archive."""
from pathlib import PurePosixPath
from struct import unpack_from
from urllib.parse import unquote
from xml.etree.ElementTree import fromstring


RASTERS = frozenset(("Preview", "PreviewPNG"))


def omit_stale_thumbnails(codec, archive, *, dib_size=(2130, 1166)):
    """Retain every other native member's compressed bytes, local offset and directory data."""
    from .native_drawing_sheet_model_edit import _omit_previews

    members = archive.streams
    present = RASTERS & members.keys()
    if not present:
        return archive.data
    if present != RASTERS:
        raise ValueError("The observed native part carries both raster thumbnails")
    png = members["PreviewPNG"].expanded
    dib = members["Preview"].expanded
    if (len(png) < 33 or png[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            or unpack_from(">II", png, 16) != (640, 480)):
        raise ValueError("Unknown native PNG thumbnail")
    if (len(dib) < 44 or unpack_from("<Ii", dib) != (len(dib)-4, 40)
            or unpack_from("<iiHHI", dib, 8) != (*dib_size, 1, 8, 1)):
        raise ValueError("Unknown native DIB thumbnail")
    for path, entry in members.items():
        if path.endswith(".rels") or path == "[Content_Types].xml":
            for record in fromstring(entry.expanded):
                target = record.get("Target") or record.get("PartName") or ""
                if PurePosixPath(unquote(target).replace("\\", "/")).name.lower() in ("preview", "previewpng"):
                    raise ValueError("A package relationship explicitly references a preview")
    return _omit_previews(archive, codec["parse_archive"], names=RASTERS)

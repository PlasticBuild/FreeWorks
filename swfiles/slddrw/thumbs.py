# SPDX-License-Identifier: LGPL-2.1-or-later
"""Thumbnails for a FreeCAD-saved .SLDDRW (OFF by default).

SOLIDWORKS needs no view caches from us: across every PC check of our saves (drwcache-01..02, drw-e2e,
drwsect, drwdetail; about 200 opens) it reported needs_rebuild_on_open = false and the views as stored equal
the views after a rebuild. What a save that adds or deletes views does lose is the picture: caches.py drops
Preview / PreviewPNG (they would show the old views), so the Open dialog and file browsers show no thumbnail,
and Images/Sheet_0 (the sheet tab picture) still shows the sheet as it was.

This module puts the sheet as FreeCAD drew it back in: PreviewPNG and Images/Sheet_0 (PNG, 640 x 480 as
SOLIDWORKS writes them). The legacy Preview stream (an RLE8 bitmap) is left out. The PNG comes from the
FreeCAD side (swstyle.drawthumb.page_png); this module only stores it (no FreeCAD import)."""
import struct

from ..sldasm import container

ENABLED = False                 # off by default (coordinator 12-04 16:12Z)
PREVIEW_PNG = "PreviewPNG"
SHEET_IMAGE = "Images/Sheet_%d"
SIZE = (640, 480)


class ThumbsError(Exception):
    pass


def png_size(png):
    if png[:8] != b"\x89PNG\r\n\x1a\n" or png[12:16] != b"IHDR":
        raise ThumbsError("not a PNG")
    return struct.unpack(">II", png[16:24])


def with_thumbnails(raw, png, sheet_pngs=None, force=False):
    """Container bytes of ``raw`` with PreviewPNG = ``png`` and Images/Sheet_<n> = sheet_pngs[n] (default: the
    preview for sheet 0). Existing streams are replaced, missing ones added."""
    if not (ENABLED or force):
        raise ThumbsError("writing thumbnails is not enabled yet")
    png_size(png)
    want = {PREVIEW_PNG: png}
    for n, p in (sheet_pngs or {0: png}).items():
        png_size(p)
        want[SHEET_IMAGE % n] = p
    arch = container.parse(raw)
    have = set(arch.names())
    out = container.repack(arch, {k: v for k, v in want.items() if k in have}) \
        if any(k in have for k in want) else raw
    new = {k: v for k, v in want.items() if k not in have}
    return container.add_streams(out, new) if new else out

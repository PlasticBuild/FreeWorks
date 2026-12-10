# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retire circular contours in measured SOLIDWORKS cut histories."""

import re
from struct import pack, pack_into, unpack_from

from .native_body_position import require
from .native_counterbore_pmi import caption_string
from .native_patterned_pmi import PAGE_SIZE, _database, read_hash_rows
from .sldtree.archive import read_names, read_scalars
from .sldtree.raw_array_sketches import _record_heads, _tables


def _cut_references(cut, label, removed=0, *, added=0, class_shift=0, blind=False):
    # Retiring a contour releases five archive objects. Creating one adds ten.
    width = len(label.encode("utf-16-le"))
    if blind:
        shift = width - 48
        require(len(cut) == 3076 + shift, "This blind-cut archive cannot change its contour count.")
        base, = unpack_from("<H", cut, 894 + shift)
        references = ((734, (base + 17) | 0x8000), (762, (base + 14) | 0x8000),
                      (894, base), (902, base), (956, base + 15), (958, base + 18),
                      (1022, base + 21), (1024, base + 23), (1028, base + 25), (1108, base))
    else:
        shift = width - 54
        short = len(cut) == 1330 + shift
        require(short or len(cut) == 1338 + shift, "This through-cut archive cannot change its contour count.")
        if short:
            require(unpack_from("<H", cut, 734 + shift) == (0x80e7 + class_shift,),
                    "Unexpected local reference in the short through-cut archive.")
            shift -= 8
        base, = unpack_from("<H", cut, 890 + shift)
        references = ((890, base), (898, base),
                      (952, base + 15), (954, base + 17), (958, base + 19),
                      (1022, base + 22), (1024, base + 24), (1028, base + 26), (1108, base))
        if not short:
            references = ((734, (base + 14) | 0x8000), *references)
    require(0x110 <= base < 0x8000 and all(unpack_from("<H", cut, offset + shift)[0] == old
                                          for offset, old in references),
            "Unexpected native cut archive references.")
    for offset, old in references:
        pack_into("<H", cut, offset + shift, old + 10 * added - 5 * removed)
    return cut


def _retire_circle(history, scalar, points, curves, class_shift):
    slot, = unpack_from("<H", history, scalar + 45)
    curve = curves[slot]
    radial, = unpack_from("<H", history, curve + 64)
    center, = unpack_from("<H", history, curve + 84)
    center_links = points[center] + 84
    radial_links = points[radial] + 82
    require(history[scalar + 37] == 0 and history[curve + 17] == 1
            and all(history[at + 37] == 4 for at in (curve, points[radial], points[center]))
            and history[center_links:center_links + 8] == pack("<HIH", 1, 0, 1)
            and history[radial_links:radial_links + 20] ==
                pack("<4H3I", 2, 2, 0x80c1 + class_shift, slot, 0xffffffff, 0, 0),
            "Unexpected native circle and point links during removal.")
    history[scalar + 37] = 1
    history[curve + 17] = 0
    for at in (curve, points[radial], points[center]):
        history[at + 37] = 5
    history[center_links:center_links + 8] = bytes(8)
    identity, = unpack_from("<I", history, curve - 4)
    return identity, radial_links


def display_bounds(history, rows, cut):
    """Locate and validate the live display groups and their association list."""
    active_ids = [i for i, row in enumerate(rows) if not row.retired]
    count = len(active_ids)
    start = rows[-1].offset + 129
    end = start + 1537 * count
    tag, size = unpack_from("<2H", history, start - 4)
    class_shift = tag - 0x8053
    require(class_shift in (0, 2) and size == count
            and all(unpack_from("<H", history, start + 1537 * i) == (0x80cc + class_shift,)
                    and unpack_from("<I", history, start + 1537 * i + 39) == (11 + ordinal,)
                    for i, ordinal in enumerate(active_ids))
            and cut - end == 413 + 68 * count and unpack_from("<I", history, end + 208) == (count,),
            "Unexpected native circular-dimension display layout.")
    return start, end, class_shift


def compact_display_selectors(tail, *, span, physical, count, class_shift, live_curve_ids):
    """Read the independent selector allocation in a compact blind-cut archive."""
    require(len(tail) == 413 + 68 * count, "Unexpected compact blind-cut dimension trailer.")
    reserved, active = unpack_from("<2I", tail, 204)
    require(0 < count == active <= reserved < physical <= span,
            "Unexpected compact blind-cut dimension trailer.")
    selectors = {}
    for at in range(212, 212 + 68 * count, 68):
        require(unpack_from("<2H", tail, at) == (0x80d3 + class_shift, 1),
                "Unexpected compact blind-cut association record.")
        identity, = unpack_from("<I", tail, at + 4)
        selector, = unpack_from("<I", tail, at + 10)
        selectors[identity] = selector
    require(len(selectors) == count and selectors.keys() == live_curve_ids
            and len(set(selectors.values())) == count and all(index < reserved for index in selectors.values()),
            "The compact blind-cut associations do not identify each live circle once.")
    return selectors


def live_curve_identities(history, rows, curves):
    slots = [unpack_from("<H", history, row.offset + 45)[0] for row in rows]
    require(all(slot < len(curves) for slot in slots), "A live driver refers to a missing circular contour.")
    return {unpack_from("<I", history, curves[slot] - 4)[0] for slot in slots}


def history_after_removal(history, source, removed):
    """Retain sketch entities and dimensions as retired records, preserving other IDs."""
    names = read_names(history)
    cut, = [row.offset for row in names if row.value == source.labels[-1] and row.object_id is not None]
    rows = [row for row in read_scalars(history, names, sw_version=17000)
            if source.sketch_at < row.offset < cut]
    points, curves = [records for at, records, _ in _tables(history, _record_heads(history))
                      if source.sketch_at < at < cut]
    start, end, class_shift = display_bounds(history, rows, cut)
    live = [row for row in rows if not row.retired]
    count = len(live)
    blind = source.blind_depth is not None
    removed_ids = {bore.object_id for bore in source.bores if bore.name in removed}
    before = bytearray(history[:start])
    records = [_retire_circle(before, row.offset, points, curves, class_shift) for row in live
               if row.object_id in removed_ids]
    ids = {identity for identity, _ in records}
    require(len(ids) == len(removed), "Cannot identify the removed sketch circles.")
    pack_into("<H", before, start - 2, count - len(removed))
    for at in sorted((at for _, at in records), reverse=True):
        before[at:at + 20] = bytes(10)

    tail = bytearray(history[end:cut])
    first_link = 212
    links = [tail[at:at + 68] for at in range(first_link, first_link + 68 * count, 68)]
    require(all(link.startswith(pack("<2H", 0x80d3 + class_shift, 1)) for link in links),
            "Unexpected native circle display links.")
    kept = [link for link in links if unpack_from("<I", link, 4)[0] not in ids]
    require(len(kept) == count - len(removed), "Could not find one display link per removed circle.")
    by_id = None
    if blind and unpack_from("<I", tail, 204)[0] < len(curves):
        selectors = compact_display_selectors(
            tail, span=len(rows), physical=len(curves), count=count, class_shift=class_shift,
            live_curve_ids=live_curve_identities(history, live, curves),
        )
        # A surviving floor retains its selector through a later native rebuild.
        by_id = {identity: selector for identity, selector in selectors.items() if identity not in ids}
    pack_into("<I", tail, 208, len(kept))
    tail[first_link:first_link + 68 * count] = b"".join(kept)
    groups = [history[start + 1537 * i:start + 1537 * (i + 1)]
              for i, row in enumerate(live) if row.object_id not in removed_ids]
    cut_bytes = _cut_references(bytearray(history[cut:]), source.labels[-1], len(removed),
                                 class_shift=class_shift, blind=blind)
    return before + b"".join(groups) + tail + cut_bytes, by_id


def annotations_after_removal(keywords, pmi, source, removed):
    owner = re.compile(rb'<Sketch id="%d" [^>]*>(.*?)</Sketch>' % source.sketch_id)
    entry, = owner.finditer(keywords)
    old = entry[1]
    new = old
    for name in removed:
        pattern = rb'<Dimension Name="%s">[^<]*</Dimension>' % name.encode()
        new, count = re.subn(pattern, b"", new)
        require(count == 1, "A removed dimension is missing from the native keyword index.")
    start, end = entry.span(1)
    keywords = keywords[:start] + new + keywords[end:]
    captions = tuple(b"\xa7cadText" + caption_string(f"{name}@{source.labels[2]}".encode()) for name in removed)
    rows = read_hash_rows(pmi)
    kept = [(key, data) for key, data in rows if not any(caption in data for caption in captions)]
    require(len(rows) - len(kept) == len(removed), "A removed dimension is missing from the native annotation store.")
    result = pmi[:2 * PAGE_SIZE] + _database(reversed(kept))[2 * PAGE_SIZE:]
    require(read_hash_rows(result) == kept, "The updated native annotation store failed readback.")
    return keywords, result

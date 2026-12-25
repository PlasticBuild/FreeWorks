# SPDX-License-Identifier: LGPL-2.1-or-later
"""A sketch text stays one text when it is moved, turned, scaled, copied or deleted.

A text is many curves (each letter's outline) held still by hidden Block relations, and a record of what was typed and
where (sketchtext). The sketch tools knew only the curves:

- one curve of a letter that was picked moved or went away by itself;
- the record kept the old place, angle and height, so a text that was moved jumped back when it was edited;
- the hidden Block relations were taken off by a move, so the letters could be pulled apart;
- a copy was loose curves and no text.

members() gives the whole text for any of its curves, moved() and copied() bring the records and the holds up to date."""

import FreeCAD as App

from . import sketchtext

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def has_text(sketch):
    return sketchtext.PROP in sketch.PropertiesList and bool(sketch.getPropertyByName(sketchtext.PROP))


def _texts(sketch):
    """[(record, its curves' indexes)] of the sketch's texts that still have curves."""
    out = []
    for block in sketchtext.blocks(sketch):
        ids = sketchtext.block_ids(sketch, block)
        if ids:
            out.append((block, ids))
    return out


def members(sketch, entities):
    """entities, and with a curve of a text all the other curves of that text."""
    out = list(entities)
    if not has_text(sketch):
        return out
    have = set(out)
    for _block, ids in _texts(sketch):
        if have.intersection(ids):
            out += [i for i in ids if i not in have]
            have.update(ids)
    return out


def apart(sketch, entities):
    """(the entities that belong to no text, the curves of the texts among them)."""
    texts = set()
    if has_text(sketch):
        have = set(entities)
        for _block, ids in _texts(sketch):
            if have.issuperset(ids):
                texts.update(ids)
    return [g for g in entities if g not in texts], [g for g in entities if g in texts]


def copies(sketch, ids, placement):
    """Copies of whole texts, moved by placement: the new curves' indexes."""
    geos, made = sketch.Geometry, []
    for g in ids:
        geo = geos[g].copy()
        geo.transform(placement.toMatrix())
        made.append(geo)
    first = sketch.GeometryCount
    flags = [sketch.getConstruction(g) for g in ids]
    sketch.addGeometry(made, False)
    new = list(range(first, sketch.GeometryCount))
    turned = [g for g, on in zip(new, flags) if on]
    if turned:
        sketch.toggleConstruction(turned)
    copied(sketch, dict(zip(ids, new)), placement)
    return new


def _hold(sketch, ids):
    """The hidden Block relations that hold a text still, where one is missing."""
    import Sketcher
    held = {c.First for c in sketch.Constraints if c.Type == "Block"}
    loose = [i for i in ids if i not in held]
    if not loose:
        return
    first = sketch.ConstraintCount
    sketch.addConstraint([Sketcher.Constraint("Block", i) for i in loose])
    sketch.setVirtualSpace(list(range(first, sketch.ConstraintCount)), True)


def _placed(block, placement, factor, centre):
    """The record of block after a scale by factor about centre, then placement."""
    block = dict(block)
    x, y = float(block.get("x") or 0.0), float(block.get("y") or 0.0)
    if factor != 1.0:
        x, y = centre[0] + (x - centre[0]) * factor, centre[1] + (y - centre[1]) * factor
        for key in ("height", "spacing"):
            if block.get(key):
                block[key] = float(block[key]) * factor
    if placement is not None:
        p = placement.multVec(App.Vector(x, y, 0))
        x, y = p.x, p.y
        turn = placement.Rotation.toEuler()[0]
        if abs(turn) > 1e-9 and not (block.get("curves") or block.get("curve_ids")):       # on a curve it is each letter's angle
            angle = float(block.get("angle") or 0.0) + turn
            block["angle"] = round((angle + 180.0) % 360.0 - 180.0, 9)
    block["x"], block["y"] = x, y
    return block


def moved(sketch, entities, placement=None, factor=1.0, centre=(0.0, 0.0)):
    """After entities were moved (or scaled) in place: the records of the texts among them say so, and hold them still."""
    if not has_text(sketch):
        return
    try:
        inside, items, held = set(entities), [], []
        for block in sketchtext.blocks(sketch):
            ids = sketchtext.block_ids(sketch, block)
            if not ids:
                continue                    # its curves are gone
            if inside.issuperset(ids):
                block = _placed(block, placement, factor, centre)
                held += ids
            items.append(block)
        if held:
            sketchtext._save_blocks(sketch, items)
            _hold(sketch, held)
    except Exception as err:
        _fw_log("textwhole.py:moved", err)


def copied(sketch, mapping, placement=None, factor=1.0, centre=(0.0, 0.0)):
    """After entities were copied (mapping: original index to copy's index): the copy of a text is a text of its own."""
    if not mapping or not has_text(sketch):
        return
    try:
        new, held, geos = [], [], sketch.Geometry
        for block, ids in _texts(sketch):
            if any(i not in mapping for i in ids):
                continue
            mine = [mapping[i] for i in ids]
            block = _placed(block, placement, factor, centre)
            block["ids"] = sketchtext.geo_ids(sketch, mine)
            block["tags"] = [geos[i].Tag for i in mine]
            if block.get("curves") or block.get("curve_ids"):
                along = sketchtext.indices_of(sketch, block.get("curves"), block.get("curve_ids"))
                if not along or any(i not in mapping for i in along):
                    continue                # its curve was not copied: plain curves, as before
                along = [mapping[i] for i in along]
                block["curve_ids"] = sketchtext.geo_ids(sketch, along)
                block["curves"] = [geos[i].Tag for i in along]
            new.append(block)
            held += mine
        if new:
            sketchtext._save_blocks(sketch, [b for b, _ids in _texts(sketch)] + new)
            _hold(sketch, held)
    except Exception as err:
        _fw_log("textwhole.py:copied", err)

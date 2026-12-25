# SPDX-License-Identifier: LGPL-2.1-or-later
"""Is a solid sound? OpenCascade's check takes most of a second on a part of 800 faces, and one OK of a fillet asked it
up to seven times about the same shape: the preview's, the one made for OK, and the check for damaged bodies after. The
answer depends only on what the shape is made of, so it is remembered by that: a shape that was changed in place, or one
that differs in a single number, is checked anew. Only a good answer is kept. Switch SoundOnce (on)."""

import collections
import hashlib
import re

import FreeCAD as App

FACES = 150         # below this the check itself is quicker
KEEP = 64
_FLAGS = re.compile(rb"\n[01]{3}([01]{4})\n")     # free, modified, checked: what was done with a shape, not what it is
_UNIT = re.compile(rb"\s*1 +0 +0 +0 +0 +1 +0 +0 +0 +0 +1 +0\s*")
_PARTS = re.compile(rb"^[+-]\d+ \d+ .*$", re.M)          # a shape's list of parts: number and place of each
_PLACE = re.compile(rb"([+-]\d+) \d+")
_good = collections.OrderedDict()


def on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("SoundOnce", True)
    except Exception:
        return True


def _key(bare):
    """What a shape without its mesh is made of, wherever it lies; one solid in a compound counts as the solid."""
    solids = bare.Solids
    if len(solids) == 1 and solids[0].countElement("Face") == bare.countElement("Face") \
            and solids[0].countElement("Edge") == bare.countElement("Edge"):
        bare = solids[0]
    bare.Placement = App.Placement()
    text = _FLAGS.sub(rb"\n...\1\n", bare.exportBrepToString().encode())
    head, rest = text.split(b"\nCurve2ds ", 1)
    if _all_unit(head.split(b"\nLocations ", 1)[1]):       # a feature's shape has more of these than the same solid before
        head, rest = b"", _PARTS.sub(lambda m: _PLACE.sub(rb"\1", m.group()), rest)
    return hashlib.blake2b(head + b"\n" + rest).digest()


def _all_unit(places):
    """True when none of the places in a BREP text moves anything."""
    rows = places.split(b"\n")[1:]
    while rows:
        if rows[0].startswith(b"1"):
            if not _UNIT.fullmatch(b" ".join(rows[1:4])):
                return False
            del rows[:4]
        else:
            del rows[:1]            # made of the ones before it
    return True


def whole(shape):
    """shape.isValid(), each shell first: OpenCascade can crash, and FreeCAD with it, when it looks at a solid one of whose
    shells is broken. A Shell thicker than the wall leaves such solids."""
    return all(shell.isValid() for shell in shape.Shells) and shape.isValid()


def sound(shape):
    """shape.isValid(), checked once. A big shape is checked without its mesh, whose lines FreeCAD's check compares with
    the edges too: a right solid can read as broken once it has been on the screen."""
    if not on() or shape.isNull() or shape.countElement("Face") < FACES:
        return whole(shape)
    bare = shape.copy()
    key = _key(shape.copy())
    if key in _good:
        _good.move_to_end(key)
        return True
    if not bare.isValid():      # not whole(): that takes twice as long, on every fillet of a big part
        return False
    _good[key] = None
    while len(_good) > KEEP:
        _good.popitem(last=False)
    return True

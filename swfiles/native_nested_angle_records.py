# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and update the child Angle mate in the measured rigid nested assembly."""

from math import degrees, isclose
from struct import unpack_from

from . import native_complex_angle_records as core
from .native_mates import decode_plane_mates
from .sldtree.archive import read_names, read_scalars


MATES = 'Contents/Config-0-MatesList'
FIXED = 'FreeWorks-Mate-Fixed-R10-1'
MOVER = 'FreeWorks-Mate-Moving-R12-1'
MATE_NAMES = ('FreeWorks-Right-Plane-Coincident','FreeWorks-Front-Plane-Angle')
REFERENCES = (('',2),('Right Plane@',1),('Front Plane@',1))
DISPLAY_ZEROES = (7765,7917,7925,8534,8550)


def _map_mover(payload,title,before,after):
    core.require(title and '@' not in title,'Expected the child native assembly title')
    for prefix,count in REFERENCES:
        old,new = (core.wide(f'{prefix}{instance}@{title}') for instance in (before,after))
        core.require(payload.count(old)==count,'Unexpected nested mover occurrence or datum reference ownership')
        payload = payload.replace(old,new)
    return payload


def _qualify(payload,title):
    mates = decode_plane_mates(payload)
    expected = tuple(zip(MATE_NAMES,('Coincident','Angle'),('Right Plane','Front Plane'),strict=True))
    core.require(mates is not None and tuple((row.name,row.kind,row.plane) for row in mates)==expected
                 and all(row.components==(FIXED,MOVER) for row in mates),
                 'Expected the original child Coincident and Angle mate references')
    names = read_names(payload)
    owned = tuple((row.value,row.object_id) for row in names if row.object_id is not None)
    core.require(owned==tuple(zip(MATE_NAMES,(26,28),strict=True)),'The nested native mate object identities changed')
    labels = {row.offset:row.value for row in names}
    drives = [row for row in read_scalars(payload,names) if labels.get(row.name_offset)=='D1']
    core.require(len(drives)==1 and drives[0].object_id==27, 'The nested Angle driving dimension owner changed')
    translated = _map_mover(payload,title,MOVER,core.MOVER)
    neutral = core.replace_aliases(translated,title,core.NEUTRAL_TITLE)
    angle = core.validate_normalized(neutral)
    core.require(all(abs(unpack_from('<d',neutral,at)[0])<1e-13 for at in DISPLAY_ZEROES)
                 and core._near(unpack_from('<d',neutral,7797)[0],.04182581518689053),
                 'Unexpected nonzero display coordinate in the nested Angle mate')
    return translated,angle


def read_angle_mates(payload,title):
    """Return the current child angle in degrees after qualifying its native records."""
    return degrees(_qualify(payload,title)[1])


def rewrite_angle_mates(payload,title,old_degrees,new_degrees):
    """Rewrite the child driver's two copies and its 62 derived angle carriers."""
    translated,_angle = _qualify(payload,title)
    changed = core.rewrite_angle_mates(translated,title,old_degrees,new_degrees)
    restored = _map_mover(changed,title,core.MOVER,MOVER)
    core.require(len(restored)==len(payload) and isclose(read_angle_mates(restored,title),new_degrees,abs_tol=1e-12),
                 'The rewritten child mate lost its native driver or reference identities')
    return restored

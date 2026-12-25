# SPDX-License-Identifier: LGPL-2.1-or-later
"""Notes the add-on writes into a drawing while it is being saved (center mark tags, dimension values, pictures)."""


def note(obj, prop, value):
    """obj.prop = value for a note that no shape depends on: the object is not marked for a rebuild, or the next save
    of the drawing asks whether to rebuild it first."""
    clean = "Touched" not in obj.State
    setattr(obj, prop, value)
    if clean:
        obj.purgeTouched()

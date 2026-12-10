# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the editable Pocket's suppression in the measured active part configuration."""

from hashlib import sha256
from math import isclose
from pathlib import Path
from xml.etree.ElementTree import ParseError

from .native_tall_depth import _state, original


MARKER = "FreeWorksConfiguredCutState"
SOURCE_DIGEST = "FreeWorksConfiguredCutSourceHash"
SUPPRESSION = "FreeWorksConfiguredCutSuppressed"


def changed(doc, body):
    return str(int(bool(getattr(body.Tip, "Suppressed", False)))) != doc.Meta.get(SUPPRESSION)


def remember(doc, body, path, streams, configuration_name):
    from .native_configured_cut_records import native_scope

    try:
        scope = native_scope(streams, configuration_name)
        edit = "depth_and_suppression" if scope.slot == 1 else "suppression"
        state, pad = _state(doc, body, edit=edit)
        suppressed = bool(body.Tip.Suppressed)
        if suppressed != scope.suppressed or not isclose(pad.Length.Value, scope.depth_m * 1000, rel_tol=0, abs_tol=1e-7):
            return
        archive = original(Path(path))
        if any(name not in archive.streams or archive.streams[name].expanded != data for name, data in streams.items()):
            return
    except (AttributeError, KeyError, OSError, ParseError, TypeError, ValueError):
        return
    doc.Meta = {**doc.Meta, MARKER: state, SOURCE_DIGEST: sha256(archive.data).hexdigest(),
                SUPPRESSION: str(int(suppressed))}


def write(doc, body, source, target):
    from .native_configured_cut_records import native_scope, write as write_records
    from .part import ACTIVE_CONFIGURATION, _closed, configured_bodies
    from .sw2fc import xt

    archive = original(source)
    if sha256(archive.data).hexdigest() != doc.Meta.get(SOURCE_DIGEST):
        raise ValueError("Reopen the native part after its source has changed")
    streams = {name: stream.expanded for name, stream in archive.streams.items()}
    scope = native_scope(streams, doc.Meta.get(ACTIVE_CONFIGURATION))
    edit = "depth_and_suppression" if scope.slot == 1 else "suppression"
    state, pad = _state(doc, body, edit=edit)
    if state != doc.Meta.get(MARKER):
        raise ValueError("Native configured Cut Save As supports only changing the measured depth and Pocket state")
    suppressed = bool(body.Tip.Suppressed)
    if scope.slot != 1 and not isclose(pad.Length.Value, scope.depth_m * 1000, rel_tol=0, abs_tol=1e-7):
        raise ValueError("The active configuration's Pad depth also changed")
    write_records(archive, target, xt, suppressed, depth_m=pad.Length.Value / 1000)
    (_label, saved, _appearance), = configured_bodies(target, scope.slot)
    live = body.Shape
    if len(saved.Solids) != 1 or not _closed(saved) or live.cut(saved).Volume + saved.cut(live).Volume > 1e-7:
        raise ValueError("The saved configuration solid differs from the edited FreeCAD body")

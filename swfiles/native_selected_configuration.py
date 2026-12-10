# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save a selected native part configuration as the saved active configuration."""

from hashlib import sha256
from pathlib import Path
from xml.etree.ElementTree import ParseError

from .native_tall_depth import _state, original


MARKER = "FreeWorksSelectedNativeConfigurationState"
SOURCE_DIGEST = "FreeWorksSelectedNativeConfigurationSourceHash"
SELECTED_SLOT = "FreeWorksSelectedNativeConfigurationSlot"
EDIT_CUT = "FreeWorksSelectedNativeConfigurationCutEdit"
BLANK_HISTORIES = frozenset({
    "24c16495cadd3d84b6ee90c471450739c5be032cbe68e7c1dbe6794fc0359d22",
    "96d076d06d8f3854d372a34bfa8c006932c1481e68718e19e36f5b79f419d2e6",
})


def remember(doc, body, path, streams, selected_slot):
    from .native_config_switch_records import native_scope

    try:
        native_scope(streams, selected_slot)
        can_restore_cut = (selected_slot == 2 and body.Tip.Suppressed
                           and sha256(streams["Contents/Config-2-ResolvedFeatures"]).hexdigest() in BLANK_HISTORIES)
        edit = "suppression" if can_restore_cut else "fixed"
        state, _pad = _state(doc, body, edit=edit, ignore_empty_material=True)
        archive = original(Path(path))
        if any(name not in archive.streams or archive.streams[name].expanded != data for name, data in streams.items()):
            return
    except (AttributeError, KeyError, OSError, ParseError, TypeError, ValueError):
        return
    doc.Meta = {**doc.Meta, MARKER: state, SOURCE_DIGEST: sha256(archive.data).hexdigest(),
                SELECTED_SLOT: str(selected_slot), EDIT_CUT: str(int(can_restore_cut))}


def _restore_cut(archive, target, xt, selected_slot):
    from . import native_config_switch_records as selection, native_configured_cut_records as cut

    streams = {name: row.expanded for name, row in archive.streams.items()}
    if selected_slot != 2 or sha256(streams["Contents/Config-2-ResolvedFeatures"]).hexdigest() not in BLANK_HISTORIES:
        raise ValueError("The selected Blank cut history differs from the measured layout")
    changes = selection.replacements_for(streams, xt, selected_slot)
    active = {**streams, **changes}
    scope = cut.native_scope(active, "Blank")
    if not scope.suppressed:
        raise ValueError("The selected Blank configuration does not contain its suppressed Pocket")
    codec, graph = cut.tools()
    changes.update(cut.replacements_for(active, xt, graph, scope, False))
    output = codec["rewrite_archive"](archive, changes, relocate=True)
    reopened = codec["parse_archive"](output)
    if {name: row.expanded for name, row in reopened.streams.items()} != {**streams, **changes}:
        raise ValueError("The selected configuration and Pocket failed archive readback")
    with target.open("xb") as destination:
        destination.write(output)


def write(doc, body, source, target):
    from .native_config_switch_records import write as write_records
    from .native_named_configuration_records import active_part_scope
    from .part import ACTIVE_CONFIGURATION, _closed, configured_bodies
    from .sw2fc import xt

    can_restore_cut = doc.Meta.get(EDIT_CUT) == "1"
    edit = "suppression" if can_restore_cut else "fixed"
    state, _pad = _state(doc, body, edit=edit, ignore_empty_material=True)
    if state != doc.Meta.get(MARKER):
        raise ValueError("Save As can activate the selected native configuration with its original features")
    archive = original(source)
    if sha256(archive.data).hexdigest() != doc.Meta.get(SOURCE_DIGEST):
        raise ValueError("Reopen the native part after its source has changed")
    selected = int(doc.Meta[SELECTED_SLOT])
    if can_restore_cut and not body.Tip.Suppressed:
        _restore_cut(archive, target, xt, selected)
    else:
        write_records(archive, target, xt, selected)
    active_slot, active_name, streams = active_part_scope(target)
    if active_slot != selected or active_name != doc.Meta.get(ACTIVE_CONFIGURATION):
        raise ValueError("The selected native configuration did not become active")
    (_label, saved, _appearance), = configured_bodies(target, selected, data=streams)
    live = body.Shape
    if len(saved.Solids) != 1 or not _closed(saved) or live.cut(saved).Volume + saved.cut(live).Volume > 1e-7:
        raise ValueError("The saved active solid differs from the selected FreeCAD body")

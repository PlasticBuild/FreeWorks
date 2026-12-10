# SPDX-License-Identifier: LGPL-2.1-or-later
"""Qualify the current tube when SOLIDWORKS retains a stale sibling partition."""
from .native_body_position import require
from .native_configured_tube import overrides
from .native_tube_activation import MANAGER, NAMES, _check_pad_identity, _manager
from .native_tube_geometry import rewrite_partition
from .native_tube_history import rewrite_history
from .native_tube_pmi import _config_values


def qualified_active(streams, rows, active, withheld):
    stored = {i for i in rows if f"Contents/Config-{i}-Partition" in streams}
    require(tuple(row[0] for row in rows.values()) == NAMES and stored == {0, 2}
            and {active} | withheld == stored and len(withheld) == 1
            and all(not rows[i][4] for i in stored)
            and all(rows[i][4] for i in rows.keys() - stored),
            "Unrecognized stale configuration in the native part index")
    _check_pad_identity(streams, (active,), legacy=False)
    manager = streams[MANAGER]
    require(_manager(manager, rows, active, active, 17000) == manager,
            "The native tube manager disagrees with its current configuration")
    prefix = f"Contents/Config-{active}"
    history, material = streams[prefix+"-ResolvedFeatures"], streams[prefix+"-Partition"]
    values = _config_values(history)
    name, actual = overrides(streams)[active]
    require(name == NAMES[active] and "Pad" in actual and
            all(abs(value - actual[key][0]) < 1e-8
                for key, value in zip(("D1", "D2", "D3", "Pad"), values) if key in actual),
            "The tube's current history disagrees with its independently configured dimensions")
    require(rewrite_history(history, values, values, 17000) == history
            and rewrite_partition(material, values, values) == material,
            "The current native tube is inconsistent with its driving dimensions")

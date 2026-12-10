# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recognize an unmodified two-feature part emitted by the standalone obround author."""
from .native_body_position import HEADER
from .native_corner_mirror_labels import _declaration, _string
from .native_loft_author import _check_leaf, _encoders
from .native_obround_author import build_profile_streams


def authored_parent_leaf(raw, streams, parent):
    """Return the original native filename only if the complete encoded source is reproduced.

    The caller supplies the original bytes, expanded streams and the two-feature
    profile read from those bytes. The physical filename can have changed.
    """
    header = streams.get(HEADER)
    if not header or streams.get("Header2") != header:
        return None
    try:
        leaf, _ = _string(header, _declaration(header,b"moCStringHandle_c"))
        _check_leaf(leaf)
        expected = build_profile_streams(parent, leaf)
    except (ValueError, KeyError, IndexError):
        return None
    # This includes the original title, feature/sketch/dimension identities,
    # geometry and rollback, PMI keys, material settings, and every extra or
    # missing stream. The final check also covers archive framing and trailers.
    if streams != expected:
        return None
    encoded = _encoders()["build"](dict(sorted(expected.items())))
    return leaf if raw == encoded else None

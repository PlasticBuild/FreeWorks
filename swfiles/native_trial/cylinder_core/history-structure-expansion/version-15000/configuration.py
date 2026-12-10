# SPDX-License-Identifier: LGPL-2.1-or-later
"""Encode the qualified generated cylinder Config-0 for SOLIDWORKS format 15000."""

from functools import lru_cache
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from


HERE = Path(__file__).resolve().parent
WRITER = HERE.parent / "write-structured-cylinder.py"
TASK_COLUMNS = ("Description", "High Priority", "Low Priority", "Complete", "Reminder")
ONE = pack("<I", 1)


@lru_cache(maxsize=4)
def _codecs(writer):
    history = writer.parent
    return (run_path(str(writer))["configuration"],
            run_path(str(history / "version-16000/configuration.py")),
            run_path(str(history / "config/part-records.py"))["wide"])


def _layout_cuts(payload, previous, wide):
    """Identify the six measured deletions in canonical compact 16000 coordinates."""
    unique, declaration, require = (previous[key] for key in ("_unique", "_declaration", "require"))
    relation = unique(payload, "moRelMgr_c")
    environment = unique(payload, "moEnvFolder_c")
    thread = unique(payload, "moCThreadRefMgr_c")
    explode = unique(payload, "moPrtExplViewManager_c")
    section = 18 + unpack_from("<I", payload, 14)[0]
    require(section + 162 == relation and environment - relation == 16992 and environment < thread < explode,
            "Unexpected 16000 cylinder Config-0 framing")
    require(unpack_from("<I", payload, section)[0] == len(payload) - section - 4,
            "Unexpected second 16000 Config-0 section length")

    columns = pack("<H", len(TASK_COLUMNS)) + b"".join(wide(label) for label in TASK_COLUMNS)
    require(len(columns) == 126 and payload.count(columns) == 1
            and payload.startswith(columns + wide("Century Gothic"), relation + 613),
            "Unexpected counted relation-manager task column roster")
    require(payload[environment - 6:environment] == ONE + bytes(2),
            "Unexpected end of the default relation manager")

    thread_class = declaration("moCThreadRefMgr_c")
    thread_data = thread + len(thread_class)
    require(payload[thread:explode] == thread_class + bytes(23) + pack("<3I", 1, 0, 0),
            "Unexpected empty cosmetic-thread manager payload")
    cuts = (
        (relation + 613, columns),
        (relation + 6769, ONE),
        (relation + 9819, bytes(8)),
        (relation + 16004, ONE),
        (environment - 6, ONE),
        (thread_data + 19, bytes(4)),
    )
    require(all(payload.startswith(field, at) for at, field in cuts),
            "A qualified 15000 Config-0 omission moved or changed")
    return section, cuts


def _contract(payload, previous, wide):
    section, cuts = _layout_cuts(payload, previous, wide)
    updated = bytearray(payload)
    for offset, field in reversed(cuts):
        del updated[offset:offset + len(field)]
    pack_into("<I", updated, section, len(updated) - section - 4)
    return bytes(updated)


def contract_16000(payload, *, title=None, writer=WRITER):
    """Contract an exact compact 16000 Config-0 produced by the measured writer."""
    writer = Path(writer).resolve()
    source, previous, wide = _codecs(writer)
    actual = previous["_read_title"](payload)
    previous["require"](title is None or title == actual, "The authored 16000 configuration title disagrees")
    canonical = previous["encode"](source(actual), title=actual, writer=writer)
    previous["require"](payload == canonical, "Expected the generated compact 16000 cylinder Config-0")
    return _contract(payload, previous, wide)


"""Classify measured SOLIDWORKS 2024 FormTool native link states."""

from dataclasses import dataclass
from struct import unpack_from

if __package__:
    from .native_forming_tool_path import read_tool_paths
else:
    from native_forming_tool_path import read_tool_paths


SURFACES = bytes.fromhex("ffff01001800") + b"moFormFeatureSurfIdRep_c"
DEFAULT = bytes.fromhex("fffeff07") + "Default".encode("utf-16le")
LINKED = (42, -1)
INDEPENDENT = (-1, 0)


@dataclass(frozen=True)
class FormingLinkMode:
    mode: str
    word_offsets: tuple[int, int]
    words: tuple[int, int]


def read_link_mode(history, *, manager=None):
    """Return the measured linked/independent pair, refusing unknown combinations."""
    if history.count(SURFACES) != 1:
        raise ValueError("Expected the unique measured forming-tool surface map")
    anchor = history.index(SURFACES)
    low, high = anchor - 100, anchor - 14
    if (history[low-len(DEFAULT):low] != DEFAULT
            or history[low+4:low+16] != bytes(12)
            or history[high-16:high] != bytes(14) + b"\x2c\x01"
            or history[high+4:anchor] != bytes.fromhex("02000000000004000000")):
        raise ValueError("The forming-tool surface map has an unknown reference layout")
    values = tuple(unpack_from("<i", history, at)[0] for at in (low, high))
    paths = read_tool_paths(history, manager=manager)
    if values == LINKED:
        return FormingLinkMode("linked", (low, high), values)
    if values == INDEPENDENT and paths.outer_alias is None:
        return FormingLinkMode("independent", (low, high), values)
    raise ValueError("The forming-tool reference words or native-save aliases do not identify a measured state")

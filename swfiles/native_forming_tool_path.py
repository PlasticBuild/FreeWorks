"""Retarget the sole counted tool path in the measured FormTool recipient."""

from dataclasses import dataclass
from pathlib import PureWindowsPath
from struct import pack, unpack_from
import re


OWNER = bytes.fromhex("ffff01000c00") + b"moFormTool_c"
OWNER_END = bytes.fromhex("cc0601001a0075800480fffe")
NATIVE_RETURN_END = bytes.fromhex("d40601001a0075800480fffe")
NATIVE_REPEAT_RETURN_END = bytes.fromhex("d30601001a0075800480fffe")
PATH_CLASS = bytes.fromhex("aa80ac80")
COUNTED_UNICODE = bytes.fromhex("fffeff")
SURFACE_MAP = bytes.fromhex("ffff01001800") + b"moFormFeatureSurfIdRep_c"
EXTENSION = ".sldftp"
WIDE_EXTENSION = EXTENSION.encode("utf-16le")
DRIVE = re.compile(r"^[A-Za-z]:\\")
RESERVED = re.compile(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def validate_path(text):
    """Return path style and filename for supported Windows forms."""
    require(isinstance(text, str) and text.isprintable() and "/" not in text,
            "Expected a printable Windows tool path")
    absolute = DRIVE.match(text)
    fields = text[3:].split("\\") if absolute else (text,)
    require(all(name and name not in (".", "..") and name == name.strip()
                and not name.endswith(".") and not RESERVED.fullmatch(name)
                and not any(ch in '<>:"/\\|?*' for ch in name) for name in fields),
            "Expected a bare package leaf or a canonical local absolute path")
    leaf = fields[-1]
    require(PureWindowsPath(leaf).suffix.casefold() == EXTENSION
            and text.casefold().count(EXTENSION) == 1 and text.casefold().endswith(EXTENSION),
            "Expected a sole .SLDFTP file leaf")
    require(0 < len(text.encode("utf-16le")) // 2 < 255, "The counted tool path is too long")
    return ("absolute" if absolute else "relative"), leaf


@dataclass(frozen=True)
class ToolPath:
    owner_at: int
    owner_size: int
    owner_end: int
    token_at: int
    token_end: int
    units: int
    text: str
    style: str
    leaf: str


@dataclass(frozen=True)
class PathAlias:
    token_at: int
    token_end: int
    text: str


@dataclass(frozen=True)
class ToolPaths:
    primary: ToolPath
    outer_alias: PathAlias | None = None
    manager_alias: PathAlias | None = None


def _counted(text):
    encoded = text.encode("utf-16le")
    return COUNTED_UNICODE + bytes((len(encoded) // 2,)) + encoded


def _tool_operands(data):
    folded = data.lower()
    start = 0
    operands = []
    while (suffix := folded.find(WIDE_EXTENSION, start)) >= 0:
        end = suffix + len(WIDE_EXTENSION)
        at = data.rfind(COUNTED_UNICODE, max(0, end - 512), suffix)
        require(at >= 0 and at + 4 + 2 * data[at+3] == end,
                "The forming-tool path is not a counted Unicode operand")
        try:
            text = data[at+4:end].decode("utf-16le")
        except UnicodeDecodeError as error:
            raise ValueError("The forming-tool path contains invalid UTF-16") from error
        validate_path(text)
        operands.append(PathAlias(at, end, text))
        start = end
    return tuple(operands)


def _same_leaf_alias(data, operand, leaf, prefix, suffix):
    require(operand.text == leaf and operand.token_at >= len(prefix)
            and data[operand.token_at-len(prefix):operand.token_at] == prefix
            and data[operand.token_end:operand.token_end+len(suffix)] == suffix,
            "Unexpected forming-tool same-leaf alias or reference framing")


def read_tool_paths(history, *, manager=None):
    """Read the embedded tool path and the measured aliases added by native Save3."""
    require(history.count(OWNER) == 1, "Expected one embedded moFormTool_c owner")
    owner = history.index(OWNER)
    require(len(history) >= owner + 24, "Truncated embedded tool owner")
    size, = unpack_from("<I", history, owner + 20)
    owner_end = owner + 24 + size
    signature = history[owner_end:owner_end+len(OWNER_END)]
    require(signature in (OWNER_END, NATIVE_RETURN_END, NATIVE_REPEAT_RETURN_END),
            "Unexpected embedded tool owner size or next record")
    operands = _tool_operands(history)
    inside = tuple(record for record in operands if owner + 24 < record.token_at < record.token_end < owner_end)
    require(len(inside) == 1, "Expected exactly one forming-tool operand inside the nested tool owner")
    record, = inside
    at, end, text = record.token_at, record.token_end, record.text
    require(history[at-4:at] == PATH_CLASS,
            "Expected a measured counted forming-tool path record")
    style, leaf = validate_path(text)
    stem = _counted(PureWindowsPath(leaf).stem)
    require(history[end:end+2+len(stem)] == PATH_CLASS[-2:] + stem,
            "The nested tool path must be followed by its counted logical name")
    primary = ToolPath(owner, size, owner_end, at, end, history[at+3], text, style, leaf)
    if signature == OWNER_END:
        require(len(operands) == 1 and (manager is None or not _tool_operands(manager)),
                "The single-path source contains unexpected tool aliases")
        return ToolPaths(primary)

    require(len(operands) == 2 and operands[0] == record and manager is not None,
            "The native-return source requires an outer alias and its configuration manager")
    require(at - owner == 2792 and history.count(SURFACE_MAP) == 1,
            "The native-return path or forming surface map is outside the measured record")
    outer = operands[1]
    surface = history.index(SURFACE_MAP)
    require(outer.token_at > owner_end and surface - outer.token_end == 157,
            "The outer forming-tool alias does not bind to the measured surface map")
    _same_leaf_alias(history, outer, leaf, _counted("Default") + pack("<i", 42) + PATH_CLASS,
                     bytes.fromhex("c701020000"))

    aliases = _tool_operands(manager)
    require(len(aliases) == 1, "Expected one native-return forming-tool alias in the manager")
    managed, = aliases
    _same_leaf_alias(manager, managed, leaf, _counted("Default") + bytes(16) + bytes.fromhex("0b800d80"),
                     bytes.fromhex("0d80") + stem + bytes.fromhex("020000"))
    return ToolPaths(primary, outer, managed)


def read_linked_path(history, *, manager=None):
    """Return the qualified primary tool path and require coherent native-save aliases."""
    return read_tool_paths(history, manager=manager).primary


def retarget_linked_path(history, expected_current, new_path, *, manager=None):
    """Change only the owner's path operand and its enclosing byte count."""
    original = read_tool_paths(history, manager=manager)
    current = original.primary
    _, leaf = validate_path(new_path)
    require(current.text == expected_current and current.leaf == leaf,
            "Expected the qualified source path and identical destination leaf")
    encoded = new_path.encode("utf-16le")
    delta = len(encoded) - current.units * 2
    header_size_at = current.owner_at + 20
    new_units = len(encoded) // 2
    edited = (history[:header_size_at] + pack("<I", current.owner_size + delta)
              + history[header_size_at+4:current.token_at+3]
              + bytes((new_units,)) + encoded + history[current.token_end:])
    checked = read_tool_paths(edited, manager=manager)
    verified = checked.primary
    require(verified.text == new_path and verified.token_at == current.token_at
            and verified.owner_end == current.owner_end + delta and verified.token_end == current.token_end + delta,
            "The rewritten counted tool path did not round trip")
    if original.outer_alias is not None:
        old, new = original.outer_alias, checked.outer_alias
        require(new.token_at == old.token_at + delta and new.token_end == old.token_end + delta
                and new.text == old.text and checked.manager_alias == original.manager_alias,
                "The native-return tool aliases changed during primary path rewrite")
    return edited

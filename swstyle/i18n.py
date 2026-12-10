# SPDX-License-Identifier: LGPL-2.1-or-later
"""Translate presentation text without changing command IDs or document data."""
from functools import lru_cache
import json
from pathlib import Path
import re

_RESOURCES = Path(__file__).parent / "resources" / "languages"
_LANGUAGES = ("ja", "fr", "es-ES", "zh-CN", "zh-TW", "de", "it", "pt-BR")
_REGIONAL = {"es": "es-ES", "zh-Hans": "zh-CN", "zh-SG": "zh-CN",
             "zh-Hant": "zh-TW", "zh-HK": "zh-TW", "zh-MO": "zh-TW"}

# FreeCAD uses different translation contexts for e.g. a View menu and a model
# view. Choose the matching context for common controls, even in host locales
# without a supplemental FreeWorks dictionary.
_HOST = {
    "language": ("Gui::Dialog::DlgSettingsGeneral", "Language"),
    "save as": ("StdCmdSaveAs", "Save &As…"),
    "open": ("StdCmdOpen", "&Open…"),
    "save": ("StdCmdSave", "&Save"),
    "close": ("StdCmdCloseActiveWindow", "&Close"),
    "print": ("StdCmdPrint", "&Print"),
    "print preview": ("StdCmdPrintPreview", "Print Previe&w"),
    "line": ("CmdSketcherCreateLine", "Line"),
    "chamfer": ("CmdPartDesignChamfer", "Chamfer"),
    "fillet": ("CmdPartDesignFillet", "Fillet"),
    "rectangle": ("CmdSketcherCreateRectangle", "Rectangle"),
    "file": ("Workbench", "&File"),
    "edit": ("Workbench", "&Edit"),
    "view": ("Workbench", "&View"),
    "tools": ("Workbench", "&Tools"),
    "window": ("Workbench", "&Windows"),
    "help": ("Workbench", "&Help"),
}


@lru_cache(maxsize=64)
def _catalog_code(native):
    from FreeCADGui import supportedLocales
    code = supportedLocales().get(native, native).replace("_", "-")
    if code in _LANGUAGES:
        return code
    return _REGIONAL.get(code) or _REGIONAL.get(code.split("-")[0]) or code.split("-")[0]


def language():
    try:
        from FreeCADGui import getLocale
        return _catalog_code(getLocale())
    except (ImportError, AttributeError):
        return "en"  # FreeCADCmd and non-GUI tools have no translator.


@lru_cache(maxsize=len(_LANGUAGES))
def _catalog(code):
    with (_RESOURCES / (code + ".json")).open(encoding="utf-8") as stream:
        terms = json.load(stream)
    with (_RESOURCES / "freeworks.json").open(encoding="utf-8") as stream:
        for source, translations in json.load(stream).items():
            # FreeCAD is the first choice for an unambiguous matching CAD term.
            key = source.casefold()
            if key in ("direction 1", "direction 2", "print", "print preview"):
                # Pattern directions and the keyboard's Print key have different
                # meanings here. tr() still prefers the native command translation.
                terms[key] = translations[_LANGUAGES.index(code)]
            else:
                terms.setdefault(key, translations[_LANGUAGES.index(code)])
    return terms


def _host_term(key):
    entry = _HOST.get(key)
    if entry is not None:
        from PySide.QtCore import QCoreApplication
        value = QCoreApplication.translate(*entry)
        if value != entry[1]:
            value = re.sub(r"\s*\(&[A-Za-z0-9]\)", "", value)
            return value.replace("&", "").removesuffix("…").removesuffix("...").strip()


def tr(source):
    """Keep English identifiers separate from menu captions and persistent model data."""
    if not source:
        return source
    code = language()
    if code in ("en", "C"):
        return source
    stripped = source.strip()
    suffix = "..." if stripped.endswith("...") else "…" if stripped.endswith("…") else ""
    bare = stripped[:-len(suffix)] if suffix else stripped
    key = bare.replace("&&", "\0").replace("&", "").replace("\0", "&").casefold()
    translated = _host_term(key)
    if not translated and code in _LANGUAGES:
        terms = _catalog(code)
        translated = terms.get(key)
        if not translated and key.endswith(":"):
            word = key[:-1].rstrip()
            value = _host_term(word) or terms.get(word)
            if value:
                colon = "：" if code in ("ja", "zh-CN", "zh-TW") else " :" if code == "fr" else ":"
                translated = value + colon
    if not translated:
        return source
    start = len(source) - len(source.lstrip())
    return source[:start] + translated + suffix + source[len(source.rstrip()):]


def command_label(cmd, large=False):
    """The canonical English label stays available to dispatch, search and customization."""
    original = cmd.caption if large else cmd.label
    if cmd.key.startswith("MacroBtn_"):
        return original
    label = tr(cmd.label)
    if label == cmd.label:
        return original
    if large and "\n" in original and " " in label:
        # Keep both lines close in length at a word boundary.
        spaces = [m.start() for m in re.finditer(" ", label)]
        at = min(spaces, key=lambda position: abs(position - len(label) / 2))
        return label[:at] + "\n" + label[at + 1:]
    return label


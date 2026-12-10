# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep FreeCAD's live language, its saved preference and the English shortcut in sync."""
import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore

from . import paths
from .i18n import tr


def _general():
    return App.ParamGet("User parameter:BaseApp/Preferences/General")


def _supported():
    return Gui.supportedLocales()


def _code(value, locales):
    if value in locales:
        return locales[value]
    normalized = value.replace("_", "-").casefold()
    return next((code for code in locales.values() if code.casefold() == normalized), "")


def choices():
    entries = []
    for name, code in sorted(_supported().items()):
        endonym = QtCore.QLocale(code).nativeLanguageName()
        label = endonym + " (" + name + ")" if endonym and endonym.casefold() != name.casefold() else name
        entries.append((label, code))
    return [(tr("System default"), "")] + entries


def configure_combo(combo):
    combo.setMaxVisibleItems(13)
    combo.setToolTip(tr("Language changes take effect after restarting FreeCAD."))
    # Menu-style platforms otherwise open all 45 languages over the dialog.
    combo.setStyleSheet("QComboBox { combobox-popup: 0; }")


def system_code(tag, locales):
    parts = tag.replace("_", "-").lower().split("-")
    language = parts[0]
    direct = _code(tag, locales)
    if direct:
        return direct
    if language == "zh":
        preferred = "zh-TW" if any(p in {"hant", "tw", "hk", "mo"} for p in parts[1:]) else "zh-CN"
    elif language == "es":
        preferred = "es-ES"
    elif language == "pt":
        preferred = "pt-PT"
    else:
        preferred = language
    return (_code(preferred, locales) or
            next((code for code in locales.values() if code.split("-")[0] == language), "en"))


def selection():
    raw = _general().GetString("Language", "")
    return _code(raw, _supported()) if raw else ""


def before_english():
    return _code(paths.params().GetString("LanguageBeforeEnglish", ""), _supported())


def select(code):
    locales = _supported()
    names = {value: key for key, value in locales.items()}
    if code and code not in names:
        raise ValueError("Unsupported FreeCAD language: " + str(code))
    general = _general()
    previous = general.GetString("Language", "")
    active = code or system_code(QtCore.QLocale.system().name(), locales)
    if _code(Gui.getLocale(), locales) != active:
        Gui.setLocale(active)
    if _code(Gui.getLocale(), locales) != active:
        raise ValueError("FreeCAD could not activate language " + active)
    if code == "en" and _code(previous, locales) != "en":
        if previous:
            paths.params().SetString("LanguageBeforeEnglish", previous)
        else:
            paths.params().RemString("LanguageBeforeEnglish")
    if code:
        general.SetString("Language", names[code])
    else:
        general.RemString("Language")


def english_selected():
    return selection() == "en"


def interface_is_translated():
    return _code(Gui.getLocale(), _supported()) not in ("", "en")


def set_english(enabled):
    if bool(enabled) != english_selected():
        select("en" if enabled else before_english())

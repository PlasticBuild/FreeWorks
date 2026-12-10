# SPDX-License-Identifier: LGPL-2.1-or-later
"""macOS: pop-up menus (right-click, flyouts, the ribbon's drop-downs) and push buttons drawn as AppKit draws them.

The menus were Qt's Fusion ones with the commands' coloured icons, square check boxes and full-width
highlights: the most Windows-looking thing left on a Mac. Here they get a rounded panel, a thin outline,
the system blue as a rounded highlight inset from the edges, a check mark and a chevron as AppKit draws
them and 13 px text; the commands' icons are kept (they tell the commands apart). The menus in the Mac's menu bar are
native already. Preference: Mod/FreeWorks/MacMenus (on by default on macOS).
"""

import os
import sys

import FreeCAD as App
from PySide import QtCore, QtWidgets

from . import paths

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "macos")
_installed = []

QSS = """
QMenu, QMenu#SWFlyout, QMenu#SWRightClickMenu {
    background: ${mm_bg}; border: 1px solid ${mm_line}; border-radius: 10px; padding: 5px 0px;
    color: ${mm_text}; font-size: 13px; }
QMenu::item, QMenu#SWFlyout::item, QMenu#SWRightClickMenu::item {
    padding: 3px 22px 3px 18px; margin: 0px 5px; border-radius: 5px; background: transparent; }
QMenu::item:selected, QMenu#SWFlyout::item:selected, QMenu#SWRightClickMenu::item:selected {
    background: ${mm_accent}; color: #ffffff; }
QMenu::item:disabled, QMenu#SWFlyout::item:disabled, QMenu#SWRightClickMenu::item:disabled {
    color: ${mm_disabled}; background: transparent; }
QMenu::separator, QMenu#SWFlyout::separator, QMenu#SWRightClickMenu::separator {
    height: 1px; background: ${mm_line}; margin: 5px 14px; }
QMenu::icon { left: 10px; }
QMenu::indicator { width: 14px; height: 14px; left: 7px; }
QMenu::indicator:checked { image: url(${mm_check}); }
QMenu::indicator:unchecked { image: none; }
QMenu::right-arrow { image: url(${mm_chevron}); width: 8px; height: 12px; right: 9px; }
QPushButton {
    background: ${pb_fill}; color: ${mm_text}; border: 1px solid ${pb_line}; border-radius: 6px;
    padding: 3px 14px; min-height: 18px; min-width: 56px; font-size: 13px; }
QPushButton:hover { background: ${pb_hover}; }
QPushButton:pressed, QPushButton:checked { background: ${pb_down}; }
QPushButton:default { background: ${mm_accent}; color: #ffffff; border: 1px solid ${mm_accent}; }
QPushButton:default:pressed { background: ${pb_accent_down}; }
QPushButton:disabled { background: ${pb_disabled}; color: ${mm_disabled}; border: 1px solid ${pb_line}; }
QPushButton:focus { outline: none; }
"""


def wanted():
    return sys.platform == "darwin" and paths.params().GetBool("MacMenus", True)


def qss():
    """The menus' style sheet, in the theme's light or dark (style.qss() adds it on macOS)."""
    if not wanted():
        return ""
    from . import style
    dark = style.dark()
    tone = "dark" if dark else "light"
    path = lambda name: os.path.join(HERE, "%s-%s.svg" % (name, tone)).replace("\\", "/")
    return style.fill(QSS,
                      mm_bg="#2a2a2a" if dark else "#f6f6f6",
                      mm_line="rgba(255, 255, 255, 30)" if dark else "rgba(0, 0, 0, 30)",
                      mm_text="#e8e8e8" if dark else "#1d1d1f",
                      mm_disabled="#6e6e6e" if dark else "#a0a0a0",
                      mm_accent="#0a84ff" if dark else "#007aff",
                      pb_fill="#5a5a5a" if dark else "#ffffff",
                      pb_hover="#636363" if dark else "#f7f7f7",
                      pb_down="#747474" if dark else "#e6e6e6",
                      pb_disabled="#3a3a3a" if dark else "#f2f2f2",
                      pb_line="rgba(255, 255, 255, 20)" if dark else "rgba(0, 0, 0, 40)",
                      pb_accent_down="#3a9bff" if dark else "#0062d6",
                      mm_check=path("check"), mm_chevron=path("chevron"))


def _polish(obj, event):
    """A menu's corners are rounded only on a translucent pop-up: asked for before its window exists."""
    if isinstance(obj, QtWidgets.QMenu) and not obj.testAttribute(QtCore.Qt.WA_TranslucentBackground):
        obj.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
    return False


def install():
    if _installed or not wanted():
        return
    # Qt hides menu icons on macOS by default; FreeCAD's menus show them, and so do these
    QtWidgets.QApplication.instance().setAttribute(QtCore.Qt.AA_DontShowIconsInMenus, False)
    from . import events
    events.register("macmenus-polish", (QtCore.QEvent.Polish,), _polish)
    _installed.append(True)
    App.Console.PrintLog("FreeCAD: macOS menus on\n")

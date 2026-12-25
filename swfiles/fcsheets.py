# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeCAD's own drawing sheets, wherever this FreeCAD keeps them.

FreeCAD 27.1 put its TechDraw templates in other folders than 26.3 and gave the blank ones other names
(ISO/A4_Landscape_blank.svg became Blank/A4/landscape/A4_blank_landscape.svg). Ask here for the 26.3 name.
"""
import os
import re

_files = {}         # templates folder -> {file name: path}


def root():
    """The folder of FreeCAD's templates, or ""."""
    import FreeCAD as App
    for base in (App.getResourceDir(), os.path.join(App.getResourceDir(), "share")):
        path = os.path.join(base, "Mod", "TechDraw", "Templates")
        if os.path.isdir(path):
            return path
    return ""


def _names(name):
    """The names a sheet may have: its own, and the one 27.1 gave a blank sheet."""
    yield name
    blank = re.fullmatch(r"(.+)_(Landscape|Portrait)_blank\.svg", name)
    if blank:
        yield "%s_blank_%s.svg" % (blank.group(1), blank.group(2).lower())


def name_of(path):
    """The file name of a sheet, a blank one by its 26.3 name ("A4_Landscape_blank.svg") in every FreeCAD."""
    name = re.split(r"[\\/]", path or "")[-1]
    blank = re.fullmatch(r"(.+)_blank_(landscape|portrait)\.svg", name)
    return "%s_%s_blank.svg" % (blank.group(1), blank.group(2).capitalize()) if blank else name


def stock(relative):
    """The path of FreeCAD's sheet (its 26.3 name, for example "ISO/A4_Landscape_blank.svg"). Where this FreeCAD has no such
    sheet: the path it would have there, which is no file."""
    folder = root()
    path = os.path.join(folder, *relative.split("/"))
    if not folder or os.path.isfile(path):
        return path
    if folder not in _files:
        _files[folder] = {name: os.path.join(at, name) for at, _dirs, names in os.walk(folder) if "localized" not in at
                          for name in names}
    return next((_files[folder][name] for name in _names(os.path.basename(path)) if name in _files[folder]), path)


def moved(path):
    """A saved path of one of FreeCAD's sheets, as it is in the FreeCAD in use: after an update of FreeCAD the old one's folder
    may be gone. Any other path, or one that is still there, comes back as it is."""
    parts = re.split(r"[\\/]Mod[\\/]TechDraw[\\/]Templates[\\/]", path or "")
    if len(parts) != 2 or os.path.isfile(path):
        return path
    now = stock(parts[1].replace("\\", "/"))
    return now if os.path.isfile(now) else path

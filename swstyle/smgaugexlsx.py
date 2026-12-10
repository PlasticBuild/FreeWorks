# SPDX-License-Identifier: LGPL-2.1-or-later
"""smgaugexlsx-050: SOLIDWORKS gauge tables (.xlsx) in the Sheet Metal Gauges box.

SolidWorks keeps its gauge tables as Excel workbooks (the "Sheet Metal Gauge Tables" folder of its
install, and the tables shops make from them). A table names itself, its bend allowance type, its units
and often its material in a few rows at the top, and then lists one row per gauge and bend radius:

    Table name:   Aluminum - Metric
    Type:         K-Factor
    Units:        Millimeters
    Material:     Aluminum
    Gauge No.     Gauge (Thickness)   Available bend radius   K-factor
    Gauge 10      2.588               1.00                    0.5
                                      2.00                    0.45
    Gauge 12      2.053               1.00                    0.5

FreeWorks' Browse... in Sheet Metal Gauges read only its own CSV (one row per gauge: Gauge, Thickness,
Radius with radii split by ;, K-Factor). With this on, Browse... also takes .xlsx files laid out as
SolidWorks' (and CSV files saved from them), starting in SolidWorks' gauge table folder when it is on
this computer:
- the table is listed under its "Table name" (else the file's name);
- rows with no gauge name carry on the gauge above, adding its radii;
- inch tables are turned into mm;
- each radius keeps its own K-Factor (a radius picked in the box takes its K-Factor), the gauge's
  K-Factor is that of its first radius; a table of another type (Bend Allowance, Bend Deduction) has no
  K-Factor column, and its gauges take the usual 0.44;
- an old .xls file is refused in plain words (save it as .xlsx).
The file is only read, never written.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/GaugeTablesXlsx (bool; read at
start-up). smgauge.py, smbaseflange.py and smbendtable.py are not edited: smgauge.load and the two
Browse... buttons are wrapped at start-up.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import csv
import glob
import os

import FreeCAD as App

PARAM = "GaugeTablesXlsx"
FILTER = "Gauge tables (*.xlsx *.csv *.xls)"
NO_XLS = ("Old Excel .xls files cannot be read here. Open the table in Excel and save it as .xlsx (Excel "
          "Workbook) or .csv, then browse to that file.")
SW_FOLDERS = ("C:/ProgramData/SOLIDWORKS/SOLIDWORKS */lang/*/Sheet Metal Gauge Tables",
              "C:/ProgramData/SolidWorks/SOLIDWORKS */lang/*/Sheet Metal Gauge Tables")
ORIGINAL = {}


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# ---------------------------------------------------------------- reading the rows
def _text(v):
    return ("%s" % v).strip() if v is not None else ""


def _num(v):
    t = _text(v).replace(",", ".")
    if not t:
        return None
    if t[-2:].lower() in ("mm",):
        t = t[:-2].strip()
    if t[-1:] == '"':
        t = t[:-1].strip()
    try:
        return float(t)
    except ValueError:
        return None


def _key(v):
    return "".join(ch for ch in _text(v).lower() if ch.isalnum())


def _meta(rows):
    """The labelled cells above the header: {"table name": ..., "type": ..., "units": ..., "material": ...}."""
    out = {}
    wanted = {"tablename": "table name", "name": "table name", "type": "type", "bendallowancetype": "type",
              "units": "units", "unit": "units", "material": "material"}
    for row in rows:
        cells = [_text(c) for c in row]
        for i, c in enumerate(cells):
            k = _key(c.rstrip(":"))
            if k in wanted and wanted[k] not in out:
                rest = next((x for x in cells[i + 1:] if x), "")
                if rest:
                    out[wanted[k]] = rest
    return out


def _header(rows):
    """(row index, {"gauge": col, "thickness": col, "radius": col, "k": col}) of the column header row."""
    for r, row in enumerate(rows):
        cols = {}
        for c, cell in enumerate(row):
            k = _key(cell)
            if not k:
                continue
            if "thick" in k and "thickness" not in cols:
                cols["thickness"] = c          # "Gauge (Thickness)", "Thickness"
            elif "radius" in k or "radii" in k:
                cols.setdefault("radius", c)
            elif k.startswith("kfactor") or k == "k":
                cols.setdefault("k", c)
            elif k.startswith("gauge") and "gauge" not in cols:
                cols["gauge"] = c              # "Gauge No.", "Gauge"
        if "gauge" in cols and "thickness" in cols:
            return r, cols
    return None, None


def _inches(units):
    u = _key(units)
    return u.startswith("in") or u == "english"


def parse(rows, fallback_name):
    """(table name, {gauge label: {"thickness", "radii", "k", "k_by_radius"}}, meta) from a sheet's rows
    laid out as SolidWorks' gauge tables. Raises ValueError when there is no gauge in it."""
    from . import smgauge
    meta = _meta(rows)
    at, cols = _header(rows)
    if at is None:
        raise ValueError("No gauges in %s: the other CAD program's gauge tables have a header row with Gauge No. and "
                         "Gauge (Thickness)." % fallback_name)
    scale = 25.4 if _inches(meta.get("units", "")) else 1.0
    table, gauge, thick = {}, None, None
    for row in rows[at + 1:]:
        cell = lambda name: row[cols[name]] if name in cols and cols[name] < len(row) else ""
        g = _text(cell("gauge"))
        t = _num(cell("thickness"))
        if g:
            gauge = g if not g.replace(".", "").isdigit() else "Gauge %s" % g
            thick = None
        if gauge is None:
            continue
        if t is not None:
            thick = t * scale
        if thick is None:
            continue
        entry = table.setdefault(gauge, {"thickness": thick, "radii": [], "k": None, "k_by_radius": {}})
        r = _num(cell("radius"))
        k = _num(cell("k"))
        if r is not None:
            r = round(r * scale, 4)
            if r not in entry["radii"]:
                entry["radii"].append(r)
            if k is not None:
                entry["k_by_radius"][r] = k
        if k is not None and entry["k"] is None:
            entry["k"] = k
    for entry in table.values():
        if entry["k"] is None:
            entry["k"] = smgauge.K_AIR_BEND
        if not entry["radii"]:
            entry["radii"] = [entry["thickness"]]
    if not table:
        raise ValueError("No gauges in %s: the rows under Gauge No. are empty." % fallback_name)
    return meta.get("table name") or fallback_name, table, meta


def rows_of(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".xls":
        raise ValueError(NO_XLS)
    if ext == ".xlsx":
        from . import smbendtable
        return smbendtable._xlsx_rows(path)
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.reader(f))


def load(path):
    """smgauge.load for SolidWorks' tables too: FreeWorks' own CSV first, else SolidWorks' layout."""
    from . import smgauge
    ext = os.path.splitext(path)[1].lower()
    first = None
    if ext not in (".xlsx", ".xls"):
        try:
            return ORIGINAL["load"](path)
        except ValueError as error:
            first = error
    name = os.path.splitext(os.path.basename(path))[0]
    try:
        title, table, _meta = parse(rows_of(path), name)
    except ValueError:
        if first is not None:
            raise first
        raise
    smgauge.TABLES[title] = table
    return title


# ---------------------------------------------------------------- a radius picked takes its K-Factor
def k_for(table_name, gauge, radius):
    """The K-Factor a SolidWorks table gives this gauge at this radius, else None."""
    from . import smgauge
    row = smgauge.row(table_name, gauge) or {}
    by = row.get("k_by_radius") or {}
    for r, k in by.items():
        if abs(r - float(radius)) < 1e-6:
            return k
    return None


def _apply_rows(self):
    """GaugeRows.apply, then the picked radius's own K-Factor when the table gives one."""
    problem = ORIGINAL["rows_apply"](self)
    if problem or not self.on():
        return problem
    k = k_for(self.table_name(), self.number.currentText(), self.radius.value())
    if k is not None:
        self.kfactor.blockSignals(True)
        self.kfactor.setValue(k)
        self.kfactor.blockSignals(False)
    return problem


def _apply_base(self):
    """Base Flange's _apply_gauge, then the picked radius's own K-Factor when the table gives one."""
    problem = ORIGINAL["base_apply"](self)
    try:
        on = self.gauge.isChecked() or self.from_material.isChecked()
        if problem or not on or self.allowance.currentText() != "K-Factor":
            return problem
        k = k_for(self._table_name(), self.gauge_no.currentText(), self.radius.value())
        if k is not None:
            busy, self.busy = self.busy, True
            self.kfactor.setValue(k)
            self.busy = busy
    except Exception as _fw_err:
        _fw_log("smgaugexlsx.py:base k", _fw_err)
    return problem


# ---------------------------------------------------------------- Browse...
def start_folder():
    """SolidWorks' gauge table folder on this computer (the newest), else ""."""
    found = []
    for pattern in SW_FOLDERS:
        try:
            found += [p for p in glob.glob(pattern) if os.path.isdir(p)]
        except Exception as _fw_err:
            _fw_log("smgaugexlsx.py:glob", _fw_err)
    return sorted(set(found))[-1] if found else ""


def ask_path():
    from PySide import QtWidgets
    import FreeCADGui as Gui
    path, _f = QtWidgets.QFileDialog.getOpenFileName(Gui.getMainWindow(), "Open Gauge Table", start_folder(), FILTER)
    return path


def _browse_rows(self):
    """GaugeRows' Browse... (Convert to Sheet Metal, Swept Flange)."""
    path = ask_path()
    if path:
        try:
            self.add_table(path)
        except Exception as error:
            _show_error(self, error)


def _browse_base(self):
    """Base Flange / Sheet-Metal1's Browse...."""
    path = ask_path()
    if path:
        self.add_gauge_table(path)


def _show_error(owner, error):
    label = getattr(owner, "error", None)
    if label is not None and hasattr(label, "setText"):
        label.setText(str(error))
        label.setVisible(True)
    else:
        App.Console.PrintWarning("FreeCAD: %s\n" % error)


def install():
    """startup: smgauge reads SolidWorks' tables, and the Browse... buttons offer them."""
    if not enabled():
        return False
    from . import smgauge
    if getattr(smgauge.load, "_fw_gaugexlsx", False):
        return True
    ORIGINAL["load"] = smgauge.load
    load._fw_gaugexlsx = True
    smgauge.load = load
    try:
        ORIGINAL["rows_browse"], ORIGINAL["rows_apply"] = smgauge.GaugeRows._browse, smgauge.GaugeRows.apply
        smgauge.GaugeRows._browse, smgauge.GaugeRows.apply = _browse_rows, _apply_rows
    except Exception as _fw_err:
        _fw_log("smgaugexlsx.py:rows", _fw_err)
    try:
        from . import smbaseflange
        P = smbaseflange.Panel
        ORIGINAL["base_browse"], ORIGINAL["base_apply"] = P._browse_gauges, P._apply_gauge
        P._browse_gauges, P._apply_gauge = _browse_base, _apply_base
    except Exception as _fw_err:
        _fw_log("smgaugexlsx.py:base", _fw_err)
    return True

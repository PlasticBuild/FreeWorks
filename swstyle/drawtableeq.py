# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: equations in table cells (=SUM(C2:C5), =B2*C2).

In a SolidWorks BOM or General Table a cell can hold an equation: type "=" and a formula over the table's cells
(columns A, B, C..., rows 1, 2, 3... from the header) with SUM, COUNT, AVG / AVERAGE, MIN, MAX, ROUND and ABS, and
the cell shows the result; it is worked out again when the cells it reads change (a BOM's quantities after an
update), and editing the cell shows the formula again. Here a cell typed "=SUM(C2:C5)" showed that text, and no
cell could total or work out anything.

On:
- a cell typed with "=" keeps its formula (hidden SWTableEquations, by row and column from the header) and shows
  its result: "1 + 2" numbers, cell references (B3), ranges (C2:C5), + - * / and brackets, and the functions
  above. A cell read as a number takes its leading number ("12 mm" is 12; text counts as 0 and is left out of
  SUM / COUNT / AVG / MIN / MAX over a range). Equations may use other equation cells; a loop or a mistake shows
  "#ERR";
- editing the cell shows the formula; typing text without "=" over it ends the equation;
- on the sheet tick the results are worked out again when a cell changed (a BOM update, a typed value);
- results: whole numbers as they are, others at two decimals.
Limit: an Insert / Delete Row or Column does not move the equations' references; an equation whose cell no longer
shows its result (moved, typed over) is dropped, its last result left as text.

Off by default until the PC check passes: Preferences parameter "TableEquations" (Mod/FreeWorks/Drawings) = True,
read live (off: typed "=" text stays text; equations already in a table keep their last results and are not worked
out again). install() (drawannot calls it when it loads) wraps drawtableedit.edit_cell and the in-place cell
editor's load (at once when they are loaded, else on the first sheet tick), and drawattach.follow_scale.
"""

import json
import math
import re
import sys

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "TableEquations"
EQS = "SWTableEquations"          # {"r,c": {"f": formula, "v": shown result}}, r / c logical, from 0 (header row 0)
ERR = "#ERR"

_FW_SEEN = set()
_SIGS = {}


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


# --------------------------------------------------------------------------- the formula
TOKEN = re.compile(r"\s*(?:(\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+)|([A-Za-z]+\d+:[A-Za-z]+\d+)|([A-Za-z]+\d+)|"
                   r"([A-Za-z]+)\s*\(|([-+*/(),]))")
NUM = re.compile(r"\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)")


class FormulaError(Exception):
    pass


def col_index(letters):
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def parse_ref(ref):
    m = re.match(r"([A-Za-z]+)(\d+)$", ref)
    return int(m.group(2)) - 1, col_index(m.group(1))


def number(text):
    """The leading number of a cell's text, None for text."""
    m = NUM.match(str(text or ""))
    return float(m.group(1)) if m else None


def _tokens(src):
    out, i = [], 0
    src = src.strip()
    while i < len(src):
        m = TOKEN.match(src, i)
        if not m or m.end() == i:
            raise FormulaError("cannot read %r" % src[i:])
        if m.group(1) is not None:
            out.append(("num", float(m.group(1))))
        elif m.group(2):
            a, b = m.group(2).split(":")
            out.append(("range", parse_ref(a), parse_ref(b)))
        elif m.group(3):
            out.append(("ref", parse_ref(m.group(3))))
        elif m.group(4):
            out.append(("func", m.group(4).upper()))
        else:
            out.append(("op", m.group(5)))
        i = m.end()
    return out


def _agg(name, vals):
    if name == "SUM":
        return sum(vals)
    if name == "COUNT":
        return float(len(vals))
    if not vals:
        raise FormulaError("%s of nothing" % name)
    if name in ("AVG", "AVERAGE"):
        return sum(vals) / len(vals)
    if name == "MIN":
        return min(vals)
    if name == "MAX":
        return max(vals)
    raise FormulaError("no function %s" % name)


def evaluate(formula, cell):
    """formula ("=..." or without "=") worked out; cell(r, c) gives a cell's number (None: text)."""
    toks = _tokens(formula.lstrip("="))
    pos = [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else ("end",)

    def take():
        t = peek()
        pos[0] += 1
        return t

    def expr():
        v = term()
        while peek() in (("op", "+"), ("op", "-")):
            v = v + term() if take()[1] == "+" else v - term()
        return v

    def term():
        v = factor()
        while peek() in (("op", "*"), ("op", "/")):
            op = take()[1]
            w = factor()
            if op == "/" and w == 0:
                raise FormulaError("divided by 0")
            v = v * w if op == "*" else v / w
        return v

    def factor():
        t = take()
        if t == ("op", "-"):
            return -factor()
        if t == ("op", "+"):
            return factor()
        if t[0] == "num":
            return t[1]
        if t[0] == "ref":
            v = cell(*t[1])
            return 0.0 if v is None else v
        if t == ("op", "("):
            v = expr()
            if take() != ("op", ")"):
                raise FormulaError("a bracket is not closed")
            return v
        if t[0] == "func":
            name = t[1]
            args = []                 # each argument: a list of numbers (a range: its numeric cells)
            if peek() != ("op", ")"):
                while True:
                    if peek()[0] == "range" and pos[0] + 1 <= len(toks) and \
                            (pos[0] + 1 == len(toks) or toks[pos[0] + 1] in (("op", ","), ("op", ")"))):
                        _r, (r0, c0), (r1, c1) = take()
                        vals = []
                        for r in range(min(r0, r1), max(r0, r1) + 1):
                            for c in range(min(c0, c1), max(c0, c1) + 1):
                                v = cell(r, c)
                                if v is not None:
                                    vals.append(v)
                        args.append(vals)
                    else:
                        args.append([expr()])
                    if peek() == ("op", ","):
                        take()
                        continue
                    break
            if take() != ("op", ")"):
                raise FormulaError("a bracket is not closed")
            flat = [v for a in args for v in a]
            if name == "ROUND":
                if len(args) not in (1, 2) or any(len(a) != 1 for a in args):
                    raise FormulaError("ROUND(value, places)")
                return round(args[0][0], int(args[1][0]) if len(args) == 2 else 0)
            if name == "ABS":
                if len(flat) != 1:
                    raise FormulaError("ABS(value)")
                return abs(flat[0])
            return _agg(name, flat)
        raise FormulaError("unexpected %r" % (t,))
    v = expr()
    if peek() != ("end",):
        raise FormulaError("left over: %r" % (peek(),))
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        raise FormulaError("not a number")
    return v


def shown(v):
    if abs(v - round(v)) < 1e-9:
        return "%d" % int(round(v))
    return "%.2f" % v


# --------------------------------------------------------------------------- a table's equations
def equations(t):
    try:
        return json.loads(getattr(t, EQS, "") or "{}") if EQS in t.PropertiesList else {}
    except ValueError:
        return {}


def store(t, eqs):
    if EQS not in t.PropertiesList:
        if not eqs:
            return
        t.addProperty("App::PropertyString", EQS, "FreeCAD", "the table's cell equations and their results")
        try:
            t.setPropertyStatus(EQS, ["Hidden"])
        except Exception as error:
            _fw_log("drawtableeq hide", error)
    text = json.dumps(eqs, sort_keys=True)
    if getattr(t, EQS) != text:
        setattr(t, EQS, text)


def work_out(rows, eqs):
    """{key: shown result} of every equation over rows (logical, header first)."""
    out, busy = {}, set()

    def cell(r, c):
        key = "%d,%d" % (r, c)
        if key in eqs:
            if key in busy:
                raise FormulaError("a loop")
            if key not in out:
                busy.add(key)
                try:
                    out[key] = shown(evaluate(eqs[key]["f"], cell))
                finally:
                    busy.discard(key)
            return number(out[key])
        if 0 <= r < len(rows) and 0 <= c < len(rows[r]):
            return number(rows[r][c])
        return None
    for key in sorted(eqs):
        if key in out:
            continue
        try:
            r, c = (int(x) for x in key.split(","))
            cell(r, c)
        except Exception:
            out[key] = ERR
    for key in eqs:
        out.setdefault(key, ERR)
    return out


def recompute(DTE, t):
    """The table's equations worked out again; True when a cell was written."""
    eqs = equations(t)
    if not eqs:
        return False
    rows = DTE.rows(t)
    for key in list(eqs):
        r, c = (int(x) for x in key.split(","))
        here = rows[r][c] if r < len(rows) and c < len(rows[r]) else None
        if here != eqs[key].get("v"):
            eqs.pop(key)                       # typed over, or moved by an inserted row: the equation ends
    vals = work_out(rows, eqs)
    changed = False
    for key, v in vals.items():
        r, c = (int(x) for x in key.split(","))
        eqs[key]["v"] = v
        if rows[r][c] != v:
            rows[r][c] = v
            changed = True
    if changed:
        DTE.write(t, rows, None, DTE._row_heights(t), DTE.merges(t))
    store(t, eqs)
    return changed


# --------------------------------------------------------------------------- hooks
def _wrap(DA):
    from . import drawtableedit as DTE
    if not getattr(DTE, "_fw_table_eq", False):
        edit0 = DTE.edit_cell

        def edit_cell(t, r, c, text, _edit0=edit0):
            key = "%d,%d" % (r, c)
            eqs = equations(t)
            if enabled() and str(text).startswith("=") and len(str(text)) > 1:
                rows = DTE.rows(t)
                if DTE.is_locked(t, r, c, rows) or DTE.first_row_locked(t, r):
                    return _edit0(t, r, c, text)          # says it is locked
                eqs[key] = {"f": str(text), "v": None}
                vals = work_out(rows, eqs)
                eqs[key]["v"] = vals[key]
                out = _edit0(t, r, c, vals[key])
                store(t, eqs)
                recompute(DTE, t)                         # cells reading this one
                return out
            if key in eqs:
                eqs.pop(key)
                store(t, eqs)
            out = _edit0(t, r, c, text)
            if enabled() and eqs:
                recompute(DTE, t)
            return out
        DTE.edit_cell = edit_cell
        DTE._fw_table_eq = True
    from . import drawtablecells as DTC
    if not getattr(DTC, "_fw_table_eq", False):
        CE = DTC.CellEditor
        load0 = CE.load

        def load(self, _load0=load0):
            _load0(self)
            try:
                e = equations(self.t).get("%d,%d" % (self.r, self.c))
                if e and enabled():
                    self.original = e["f"]                # the formula to edit; unchanged = nothing typed
                    self.line.setText(e["f"])
                    self.line.selectAll()
            except Exception as error:
                _fw_log("drawtableeq load", error)
        CE.load = load
        DTC._fw_table_eq = True


def follow(doc):
    from . import drawtableedit as DTE
    out = []
    for t in doc.Objects:
        if EQS not in getattr(t, "PropertiesList", ()) or not getattr(t, EQS, ""):
            continue
        try:
            sig = (getattr(t, EQS), json.dumps(DTE.rows(t)))
            if _SIGS.get((doc.Name, t.Name)) == sig:
                continue
            if recompute(DTE, t):
                out.append(t)
            _SIGS[(doc.Name, t.Name)] = (getattr(t, EQS), json.dumps(DTE.rows(t)))
        except Exception as error:
            _fw_log("drawtableeq follow", error)
    return out


def install(DA):
    if getattr(DA, "_fw_table_eq", False):
        return
    pkg = DA.__name__.rsplit(".", 1)[0]
    if pkg + ".drawtablecells" in sys.modules:
        try:
            _wrap(DA)
        except Exception as error:
            _fw_log("drawtableeq wrap", error)
    from . import drawattach as AT
    scale0 = AT.follow_scale

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        try:
            _wrap(DA)
        except Exception as error:
            _fw_log("drawtableeq wrap", error)
        if enabled():
            try:
                changed = list(changed or []) + follow(doc)
            except Exception as error:
                _fw_log("drawtableeq follow", error)
        return changed
    AT.follow_scale = follow_scale
    DA._fw_table_eq = True

# SPDX-License-Identifier: LGPL-2.1-or-later
"""dtexcel-050: the design table window edits like a spreadsheet, as SolidWorks' Excel design table does.

SolidWorks' design table is an Excel worksheet edited in place: a cell can hold a formula (=B3*2,
=SUM(B3:B5), =IF(B3>10,"S","U")) whose result is the configuration's value, blocks of cells are copied and
pasted (also to and from Excel), Delete clears the picked cells, and Ctrl+D / Ctrl+R fill down / right. FreeWorks'
design table window (dtedit.py) had the layout (title row, parameter row, a row per configuration) and the
lists, but its cells took plain values one at a time: "=B3*2" was a value that matched nothing.

With this on, in the design table window:
- a cell starting with "=" is a formula. It shows its result; editing the cell shows the formula. References
  are A1-style over the window's own grid (column A the configurations, row 2 the parameters, as in
  SolidWorks' worksheet), $ fixes a row or column. Operators + - * / ^ & and = <> < > <= >=; functions SUM, MIN,
  MAX, AVERAGE, COUNT, ROUND, INT, MOD, ABS, SQRT, PI, IF, AND, OR, NOT. Errors show as Excel's (#REF!,
  #DIV/0!, #VALUE!, #NAME?, and #CIRC! for a cell that depends on itself);
- OK puts each formula's result into the configuration and keeps the formulas with the part
  (doc.Meta "FreeWorks:DTFormula:<configuration><tab><parameter>"). Opening the table again shows the
  formulas back where their result still matches the configuration's value; a value changed in the model
  since then (Edit Control: Allow model edits) replaces its formula, as an Excel cell typed over;
- Ctrl+C copies the picked cells (tab-separated values, so Excel takes them), Ctrl+X cuts, Ctrl+V pastes a
  block at the current cell (from Excel too; the grid grows to take it), and a block copied in the window
  pastes its formulas with their references moved, as Excel does; Delete or Backspace clears the picked
  cells; Ctrl+D fills the top cell of the picked cells down, Ctrl+R the left cell right.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/DesignTableExcel (bool; the window at its
next opening).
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


import math
import re

import FreeCAD as App

PARAM = "DesignTableExcel"
META = "FreeWorks:DTFormula:"
HEAD = 1                    # dtedit.HEAD: the parameter row
REF = re.compile(r"(\$?)([A-Za-z]{1,3})(\$?)(\d+)")


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# ---------------------------------------------------------------- A1 references
def col_index(letters):
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def col_letters(i):
    s, n = "", i + 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def is_formula(text):
    return isinstance(text, str) and text.startswith("=") and len(text) > 1


class Err(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- the formula engine
_TOKEN = re.compile(r"""\s*(?:
    (?P<num>\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)|
    (?P<str>"(?:[^"]|"")*")|
    (?P<ref>\$?[A-Za-z]{1,3}\$?\d+)|
    (?P<name>[A-Za-z_][A-Za-z0-9_.]*)|
    (?P<op><>|<=|>=|[-+*/^&=<>(),:])
    )""", re.X)


def _tokens(text):
    out, pos = [], 0
    text = text.rstrip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise Err("#NAME?")
        pos = m.end()
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
    return out


def _num(v):
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if v is None or v == "":
        return 0.0
    try:
        return float(str(v).strip())
    except ValueError:
        raise Err("#VALUE!")


def _text(v):
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        return show(v)
    return "" if v is None else str(v)


def _truth(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.upper() in ("TRUE", "FALSE"):
        return v.upper() == "TRUE"
    return _num(v) != 0.0


def show(v):
    """A result as the cell shows it (Excel's General format)."""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        if math.isinf(v) or math.isnan(v):
            return "#NUM!"
        if v == int(v) and abs(v) < 1e15:
            return "%d" % int(v)
        return "%.10g" % v
    return str(v)


class _Parser:
    def __init__(self, tokens, cell):
        self.t, self.i, self.cell = tokens, 0, cell

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self, value=None):
        k, v = self.peek()
        if k is None or (value is not None and v != value):
            raise Err("#NAME?")
        self.i += 1
        return k, v

    def parse(self):
        v = self.compare()
        if self.i != len(self.t):
            raise Err("#NAME?")
        return v

    def compare(self):
        a = self.concat()
        k, v = self.peek()
        if k == "op" and v in ("=", "<>", "<", ">", "<=", ">="):
            self.take()
            b = self.concat()
            if isinstance(a, str) or isinstance(b, str):
                x, y = _text(a).upper(), _text(b).upper()
            else:
                x, y = _num(a), _num(b)
            return {"=": x == y, "<>": x != y, "<": x < y, ">": x > y, "<=": x <= y, ">=": x >= y}[v]
        return a

    def concat(self):
        a = self.add()
        while self.peek() == ("op", "&"):
            self.take()
            a = _text(a) + _text(self.add())
        return a

    def add(self):
        a = self.mul()
        while self.peek()[0] == "op" and self.peek()[1] in "+-":
            _k, op = self.take()
            b = self.mul()
            a = _num(a) + _num(b) if op == "+" else _num(a) - _num(b)
        return a

    def mul(self):
        a = self.power()
        while self.peek()[0] == "op" and self.peek()[1] in "*/":
            _k, op = self.take()
            b = self.power()
            if op == "*":
                a = _num(a) * _num(b)
            else:
                d = _num(b)
                if d == 0.0:
                    raise Err("#DIV/0!")
                a = _num(a) / d
        return a

    def power(self):
        a = self.unary()
        while self.peek() == ("op", "^"):
            self.take()
            b = self.unary()
            try:
                a = _num(a) ** _num(b)
            except (OverflowError, ZeroDivisionError, ValueError):
                raise Err("#NUM!")
            if isinstance(a, complex):
                raise Err("#NUM!")
        return a

    def unary(self):
        k, v = self.peek()
        if k == "op" and v in "+-":
            self.take()
            x = _num(self.unary())
            return -x if v == "-" else x
        return self.primary()

    def primary(self):
        k, v = self.peek()
        if k == "num":
            self.take()
            return float(v)
        if k == "str":
            self.take()
            return v[1:-1].replace('""', '"')
        if k == "ref":
            self.take()
            if self.peek() == ("op", ":"):
                raise Err("#VALUE!")        # a range only inside SUM(...) and the like
            got = self.cell(*_rc(v))
            return 0.0 if got == "" else got        # Excel: =Z99 on an empty cell is 0
        if k == "op" and v == "(":
            self.take()
            x = self.compare()
            self.take(")")
            return x
        if k == "name":
            self.take()
            name = v.upper()
            if name in ("TRUE", "FALSE") and self.peek() != ("op", "("):
                return name == "TRUE"
            if self.peek() != ("op", "("):
                raise Err("#NAME?")
            return self.call(name)
        raise Err("#NAME?")

    def _branch(self):
        """An IF branch: its error only counts if that branch is taken."""
        try:
            return self.compare()
        except Err as e:
            self._skip()
            return e

    def _skip(self):
        """After an error inside a branch: on to the , or ) that ends it."""
        depth = 0
        while self.i < len(self.t):
            k, v = self.t[self.i]
            if k == "op" and v == "(":
                depth += 1
            elif k == "op" and v in (",", ")"):
                if depth == 0:
                    return
                if v == ")":
                    depth -= 1
            self.i += 1

    def args(self):
        """The arguments, each a list of values (a range gives several)."""
        self.take("(")
        out = []
        if self.peek() == ("op", ")"):
            self.take()
            return out
        while True:
            k, v = self.peek()
            nxt = self.t[self.i + 1] if self.i + 1 < len(self.t) else (None, None)
            if k == "ref" and nxt == ("op", ":"):
                self.take()
                self.take(":")
                _k2, v2 = self.take()
                if _k2 != "ref":
                    raise Err("#NAME?")
                (r1, c1), (r2, c2) = _rc(v), _rc(v2)
                out.append([self.cell(r, c) for r in range(min(r1, r2), max(r1, r2) + 1)
                            for c in range(min(c1, c2), max(c1, c2) + 1)])
            else:
                out.append([self.compare()])
            if self.peek() == ("op", ","):
                self.take()
                continue
            self.take(")")
            return out

    def call(self, name):
        if name == "IF":            # only the branch taken is worked out, as Excel
            self.take("(")
            cond = _truth(self.compare())
            self.take(",")
            a = self._branch()
            b = False
            if self.peek() == ("op", ","):
                self.take()
                b = self._branch()
            self.take(")")
            got = a if cond else b
            if isinstance(got, Err):
                raise Err(got.code)
            return got
        args = self.args()
        flat = [x for a in args for x in a]
        nums = [x for x in flat if isinstance(x, float) or (isinstance(x, str) and _isnum(x))]
        if name == "SUM":
            return sum(_num(x) for x in nums)
        if name in ("MIN", "MAX"):
            vals = [_num(x) for x in nums]
            return (min if name == "MIN" else max)(vals) if vals else 0.0
        if name == "AVERAGE":
            if not nums:
                raise Err("#DIV/0!")
            return sum(_num(x) for x in nums) / len(nums)
        if name == "COUNT":
            return float(len(nums))
        if name == "PI":
            return math.pi
        one = lambda: _num(_only(args, 1)[0][0])
        if name == "ABS":
            return abs(one())
        if name == "SQRT":
            x = one()
            if x < 0:
                raise Err("#NUM!")
            return math.sqrt(x)
        if name == "INT":
            return float(math.floor(one()))
        if name == "NOT":
            return not _truth(_only(args, 1)[0][0])
        if name in ("AND", "OR"):
            vals = [_truth(x) for x in flat]
            return all(vals) if name == "AND" else any(vals)
        if name == "ROUND":
            a = _only(args, 2)
            x, n = _num(a[0][0]), int(_num(a[1][0]))
            q = 10.0 ** n
            return math.floor(abs(x) * q + 0.5) / q * (1 if x >= 0 else -1)
        if name == "MOD":
            a = _only(args, 2)
            x, d = _num(a[0][0]), _num(a[1][0])
            if d == 0.0:
                raise Err("#DIV/0!")
            return x - d * math.floor(x / d)
        raise Err("#NAME?")


def _only(args, n):
    if len(args) != n or any(len(a) != 1 for a in args):
        raise Err("#VALUE!")
    return args


def _isnum(s):
    try:
        float(s)
        return True
    except ValueError:
        return False


def _rc(ref):
    m = REF.fullmatch(ref)
    if not m:
        raise Err("#REF!")
    return int(m.group(4)) - 1, col_index(m.group(2))


class Sheet:
    """The window's cells for working formulas out: get(r, c) gives a cell's text (as typed)."""

    def __init__(self, get):
        self.get, self.done, self.busy = get, {}, set()

    def value(self, r, c):
        if r < 0 or c < 0:
            raise Err("#REF!")
        key = (r, c)
        if key in self.done:
            v = self.done[key]
            if isinstance(v, Err):
                raise Err(v.code)
            return v
        text = self.get(r, c)
        if not is_formula(text):
            if text is None or text == "":
                return ""
            return float(text) if _isnum(text) else text
        if key in self.busy:
            raise Err("#CIRC!")
        self.busy.add(key)
        try:
            v = _Parser(_tokens(text[1:]), self.value).parse()
            self.done[key] = v
            return v
        except Err as e:
            self.done[key] = Err(e.code)
            raise
        finally:
            self.busy.discard(key)

    def shown(self, r, c):
        """The text the cell shows: a formula's result or its error, else the cell as typed."""
        text = self.get(r, c)
        if not is_formula(text):
            return text or ""
        try:
            return show(self.value(r, c))
        except Err as e:
            return e.code
        except RecursionError:
            return "#CIRC!"


def shift(formula, dr, dc):
    """A formula copied dr rows and dc columns away: references without $ move with it (#REF! off the grid)."""
    if not is_formula(formula):
        return formula
    out, last = [], 0
    for m in re.finditer(r'"(?:[^"]|"")*"|' + REF.pattern, formula):
        out.append(formula[last:m.start()])
        last = m.end()
        tok = m.group(0)
        if tok.startswith('"'):
            out.append(tok)
            continue
        # a name like LOG10 is not a reference: only letters + digits standing alone
        before = formula[m.start() - 1] if m.start() else ""
        if before.isalpha() or before == "_":
            out.append(tok)
            continue
        dcol, letters, drow, digits = m.group(1), m.group(2), m.group(3), m.group(4)
        c = col_index(letters) + (0 if dcol else dc)
        r = int(digits) + (0 if drow else dr)
        if c < 0 or r < 1:
            out.append("#REF!")
        else:
            out.append("%s%s%s%d" % (dcol, col_letters(c), drow, r))
    out.append(formula[last:])
    return "".join(out)


# ---------------------------------------------------------------- results into the part, formulas kept
def values(rows):
    """dtedit's rows (as typed) with each formula replaced by its result, for cmflows.apply_table."""
    def get(r, c):
        return rows[r][c] if r < len(rows) and c < len(rows[r]) else ""
    sheet = Sheet(get)
    return [[sheet.shown(r, c) if is_formula(v) else v for c, v in enumerate(row)] for r, row in enumerate(rows)]


def formulas_of(rows):
    """{(configuration, parameter): formula} for the configuration rows' formula cells."""
    out = {}
    heads = rows[HEAD] if len(rows) > HEAD else []
    for row in rows[HEAD + 1:]:
        if not row or not str(row[0]).strip():
            continue
        for c in range(1, len(row)):
            if is_formula(row[c]) and c < len(heads) and str(heads[c]).strip():
                out[(str(row[0]).strip(), str(heads[c]).strip())] = row[c]
    return out


def keep(doc, rows):
    """After OK: the part keeps the table's formulas (the old ones go)."""
    meta = {k: v for k, v in dict(doc.Meta or {}).items() if not k.startswith(META)}
    for (cfg, head), f in formulas_of(rows).items():
        meta["%s%s\t%s" % (META, cfg, head)] = f
    doc.Meta = meta


def kept(doc):
    out = {}
    for k, v in dict(doc.Meta or {}).items():
        if k.startswith(META) and "\t" in k:
            cfg, head = k[len(META):].split("\t", 1)
            out[(cfg, head)] = v
    return out


def _same(a, b):
    if _isnum(str(a)) and _isnum(str(b)):
        x, y = float(a), float(b)
        return abs(x - y) <= 1e-6 * max(1.0, abs(x), abs(y))
    return str(a).strip() == str(b).strip()


def restore(rows, stored):
    """The loaded rows with the kept formulas put back where their result still matches the value."""
    if not stored or len(rows) <= HEAD:
        return rows
    rows = [list(r) for r in rows]
    heads = [str(h).strip() for h in rows[HEAD]]
    loaded = {}
    for r in range(HEAD + 1, len(rows)):
        cfg = str(rows[r][0]).strip() if rows[r] else ""
        for c in range(1, len(heads)):
            f = stored.get((cfg, heads[c])) if heads[c] else None
            if f is not None:
                while len(rows[r]) <= c:
                    rows[r].append("")
                loaded[(r, c)] = rows[r][c]
                rows[r][c] = f
    for _round in range(len(loaded) + 1):           # a formula given up can change the results of others
        got = values(rows)
        wrong = [(r, c) for (r, c), v in loaded.items() if is_formula(rows[r][c]) and not _same(got[r][c], v)]
        if not wrong:
            break
        for r, c in wrong:
            rows[r][c] = loaded[(r, c)]
    return rows


# ---------------------------------------------------------------- the window
def install(editor):
    """dtedit.Editor: results shown, the keys, the kept formulas back (nothing while off)."""
    if not enabled():
        return False
    try:
        from PySide import QtCore, QtWidgets

        class _Shown(QtWidgets.QStyledItemDelegate):
            """Shows a formula's result; editing shows the formula. The lists (Options) still work."""

            def __init__(self, ed):
                super().__init__(ed.grid)
                self.ed = ed

            def initStyleOption(self, option, index):
                super().initStyleOption(option, index)
                text = str(index.data() or "")
                if is_formula(text):
                    option.text = self.ed._fw_sheet().shown(index.row(), index.column())

            def createEditor(self, parent, option, index):
                lists = self.ed.lists
                if lists is not None and not is_formula(str(index.data() or "")) and \
                        self.ed.choices(index.row(), index.column()):
                    return lists.createEditor(parent, option, index)
                return super().createEditor(parent, option, index)

            def setEditorData(self, w, index):
                if isinstance(w, QtWidgets.QComboBox) and self.ed.lists is not None:
                    return self.ed.lists.setEditorData(w, index)
                return super().setEditorData(w, index)

            def setModelData(self, w, model, index):
                if isinstance(w, QtWidgets.QComboBox) and self.ed.lists is not None:
                    return self.ed.lists.setModelData(w, model, index)
                return super().setModelData(w, model, index)

        class _Keys(QtCore.QObject):
            def eventFilter(self, obj, event):
                if event.type() != QtCore.QEvent.KeyPress or editor.grid.state() == QtWidgets.QAbstractItemView.EditingState:
                    return False
                try:
                    return key(editor, event)
                except Exception as _fw_err:
                    _fw_log("dtexcel.py:key", _fw_err)
                    return False

        def sheet():
            return Sheet(lambda r, c: editor.text(r, c))

        editor._fw_sheet = sheet
        editor._fw_shown = _Shown(editor)
        editor.grid.setItemDelegate(editor._fw_shown)
        editor._fw_keys = _Keys(editor.grid)
        editor.grid.installEventFilter(editor._fw_keys)
        editor.grid.itemChanged.connect(lambda *_a: editor.grid.viewport().update())   # results follow their cells
        editor._fw_clip = None
        after_load(editor)
        return True
    except Exception as _fw_err:
        _fw_log("dtexcel.py:install", _fw_err)
        return False


def after_load(editor):
    """The kept formulas back in their cells (dtedit.Editor.load has put the values in)."""
    rows = [[editor.text(r, c) for c in range(editor.grid.columnCount())] for r in range(editor.grid.rowCount())]
    back = restore(rows, kept(editor.doc))
    for r, row in enumerate(back):
        for c, v in enumerate(row):
            if is_formula(v) and v != rows[r][c]:
                put(editor, r, c, v)


def put(editor, r, c, text):
    from PySide import QtWidgets
    g = editor.grid
    if r >= g.rowCount() - 1 or c >= g.columnCount() - 1:
        grow(editor, r + 2, c + 2)
    it = g.item(r, c)
    if it is None:
        it = QtWidgets.QTableWidgetItem("")
        g.setItem(r, c, it)
    it.setText(text)


def grow(editor, rows, cols):
    g = editor.grid
    g.blockSignals(True)
    if rows > g.rowCount():
        g.setRowCount(rows)
        g.setVerticalHeaderLabels([str(i + 1) for i in range(rows)])
    if cols > g.columnCount():
        g.setColumnCount(cols)
        g.setHorizontalHeaderLabels([col_letters(i) for i in range(cols)])
    g.blockSignals(False)


def picked(editor):
    """(top, left, bottom, right) of the picked cells (the current cell when none)."""
    ranges = editor.grid.selectedRanges()
    if ranges:
        top = min(x.topRow() for x in ranges)
        left = min(x.leftColumn() for x in ranges)
        bottom = max(x.bottomRow() for x in ranges)
        right = max(x.rightColumn() for x in ranges)
        return top, left, bottom, right
    i = editor.grid.currentIndex()
    return (i.row(), i.column(), i.row(), i.column()) if i.isValid() else None


def copy(editor, cut=False):
    from PySide import QtWidgets
    box = picked(editor)
    if box is None:
        return False
    t, l, b, r = box
    sheet = editor._fw_sheet()
    raw = [[editor.text(y, x) for x in range(l, r + 1)] for y in range(t, b + 1)]
    text = "\n".join("\t".join(sheet.shown(y, x) for x in range(l, r + 1)) for y in range(t, b + 1))
    QtWidgets.QApplication.clipboard().setText(text)
    editor._fw_clip = {"text": text, "raw": raw, "at": (t, l)}
    if cut:
        clear(editor)
    return True


def paste(editor):
    from PySide import QtWidgets
    i = editor.grid.currentIndex()
    if not i.isValid():
        return False
    r0, c0 = i.row(), i.column()
    text = QtWidgets.QApplication.clipboard().text()
    clip = editor._fw_clip
    if clip is not None and clip["text"] == text:
        dr, dc = r0 - clip["at"][0], c0 - clip["at"][1]
        block = [[shift(v, dr, dc) for v in row] for row in clip["raw"]]
    else:
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        block = [ln.split("\t") for ln in lines]
    if not block:
        return False
    for y, row in enumerate(block):
        for x, v in enumerate(row):
            put(editor, r0 + y, c0 + x, v)
    return True


def clear(editor):
    box = picked(editor)
    if box is None:
        return False
    t, l, b, r = box
    for y in range(t, b + 1):
        for x in range(l, r + 1):
            it = editor.grid.item(y, x)
            if it is not None and it.text():
                it.setText("")
    return True


def fill(editor, down=True):
    """Ctrl+D: the top cell of each picked column down the picked rows; Ctrl+R: the left cell right."""
    box = picked(editor)
    if box is None:
        return False
    t, l, b, r = box
    if down:
        if b == t:
            if t == 0:
                return False
            t -= 1                      # Excel: one cell picked takes the cell above
        for x in range(l, r + 1):
            src = editor.text(t, x)
            for y in range(t + 1, b + 1):
                put(editor, y, x, shift(src, y - t, 0))
    else:
        if r == l:
            if l == 0:
                return False
            l -= 1
        for y in range(t, b + 1):
            src = editor.text(y, l)
            for x in range(l + 1, r + 1):
                put(editor, y, x, shift(src, 0, x - l))
    return True


def key(editor, event):
    from PySide import QtCore, QtGui
    Qt = QtCore.Qt
    if event.matches(QtGui.QKeySequence.Copy):
        return copy(editor)
    if event.matches(QtGui.QKeySequence.Cut):
        return copy(editor, cut=True)
    if event.matches(QtGui.QKeySequence.Paste):
        return paste(editor)
    if event.key() in (Qt.Key_Delete, Qt.Key_Backspace) and not event.modifiers():
        return clear(editor)
    if event.modifiers() == Qt.ControlModifier and event.key() == Qt.Key_D:
        return fill(editor, True)
    if event.modifiers() == Qt.ControlModifier and event.key() == Qt.Key_R:
        return fill(editor, False)
    return False


def on_accept(editor, rows):
    """dtedit.Editor.accept: the rows to apply (results in place of formulas); the formulas kept for after OK."""
    if not getattr(editor, "_fw_sheet", None):
        return rows
    editor._fw_rows = rows
    return values(rows)


def after_accept(editor):
    rows = getattr(editor, "_fw_rows", None)
    if rows is not None:
        try:
            keep(editor.doc, rows)
        except Exception as _fw_err:
            _fw_log("dtexcel.py:keep", _fw_err)

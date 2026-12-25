# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: part of a note's text in bold, italic or underlined.

In SolidWorks, editing a note brings up the Formatting toolbar: select a few words and make them bold, italic or
underlined ("Break all sharp edges <b>0.5 MAX</b>"), the rest of the note as it was. Here a note's font style
was the whole note's (Choose Font, Format Painter): one word could not be bold.

On, the Note PM's Text Format group has Bold, Italic and Underline buttons: they put the picked text between
<B> </B>, <I> </I> or <U> </U> (with nothing picked, the pair goes in at the cursor, the cursor between). The
note keeps the marks in its text (SWText) and draws them as bold / italic / underlined runs, across lines and
the wordwrap's breaks too (each line closes the runs still open and the next opens them again); the marks take
no width when the note's border and wrap are measured. A note with marks is drawn the same way with the switch
off (only the buttons go), so it never shows the marks as text.

On by default. Switch: Preferences parameter "NoteRichText" (Mod/FreeWorks/Drawings) = True,
read when the Note PM opens. install() (drawannot calls it when it loads) wraps drawannot.note_svg,
drawannot._text_width and NotePanel.build.
"""

import inspect
import re

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "NoteRichText"
TAGS = {"B": ("", "", 'font-weight="bold"'),
        "I": ("", "", 'font-style="italic"'),
        "U": ("", "", 'text-decoration="underline"')}
OPEN = {v[0]: k for k, v in TAGS.items()}
CLOSE = {v[1]: k for k, v in TAGS.items()}
MARKS = set(OPEN) | set(CLOSE)
TAG_RE = re.compile(r"<(/?)([BIU])>")
TEXT_RE = re.compile(r"(<text\b[^>]*>)(.*?)(</text>)", re.S)

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return False


def has_tags(text):
    return bool(TAG_RE.search(text or ""))


def to_marks(text):
    return TAG_RE.sub(lambda m: TAGS[m.group(2)][1 if m.group(1) else 0], text)


def strip_marks(text):
    return "".join(c for c in text if c not in MARKS)


def _open(k):
    return "<tspan %s>" % TAGS[k][2]


def to_spans(svg):
    """The marks in svg's <text> elements made tspans, balanced in each element (runs carry on into the next)."""
    if not any(c in svg for c in MARKS):
        return svg
    stack = []

    def one(m):
        out = [m.group(1)] + [_open(k) for k in stack]
        for c in m.group(2):
            if c in OPEN:
                stack.append(OPEN[c])
                out.append(_open(OPEN[c]))
            elif c in CLOSE:
                k = CLOSE[c]
                if k not in stack:
                    continue
                again = []
                while stack:
                    top = stack.pop()
                    out.append("</tspan>")
                    if top == k:
                        break
                    again.append(top)
                for top in reversed(again):        # the runs closed only to end k's: opened again
                    stack.append(top)
                    out.append(_open(top))
            else:
                out.append(c)
        out.append("</tspan>" * len(stack))
        out.append(m.group(3))
        return "".join(out)
    svg = TEXT_RE.sub(one, svg)
    return "".join(c for c in svg if c not in MARKS)     # any outside a text element


def wrap_selection(edit, tag):
    """The picked text of a QPlainTextEdit between <tag> and </tag>."""
    cur = edit.textCursor()
    picked = cur.selectedText().replace(" ", "\n")
    cur.insertText("<%s>%s</%s>" % (tag, picked, tag))
    if not picked:
        from PySide import QtGui
        tc = QtGui.QTextCursor             # PySide6: the enums are on the class (MoveOperation / MoveMode)
        op = getattr(tc, "MoveOperation", tc)
        mode = getattr(tc, "MoveMode", tc)
        cur.movePosition(op.Left, mode.MoveAnchor, len(tag) + 3)
        edit.setTextCursor(cur)


def install(DA):
    if getattr(DA, "_fw_note_rich", False):
        return
    svg0, width0 = DA.note_svg, DA._text_width

    def note_svg(text, *a, _svg0=svg0, **kw):
        if not has_tags(text):
            return _svg0(text, *a, **kw)
        body, reach = _svg0(to_marks(text), *a, **kw)
        try:
            return to_spans(body), reach
        except Exception as error:
            _fw_log("drawnoterich spans", error)
            return strip_marks(body), reach

    def _text_width(text, *a, _width0=width0, **kw):
        if text and any(c in text for c in MARKS):
            text = strip_marks(text)
        return _width0(text, *a, **kw)
    note_svg.__signature__ = inspect.signature(svg0)     # redraw_note passes on the options it lists
    DA.note_svg, DA._text_width = note_svg, _text_width
    P = DA.NotePanel
    build0 = P.build

    def build(self, _build0=build0):
        _build0(self)
        if not enabled():
            return
        try:
            from PySide import QtWidgets, QtGui
            box = self.upper.parentWidget()
            row = QtWidgets.QHBoxLayout()
            for tag, name, tip in (("B", "Bold", "Bold"), ("I", "Italic", "Italic"), ("U", "Underline", "Underline")):
                b = QtWidgets.QToolButton(box)
                b.setObjectName("SWNoteRich" + name)
                b.setText(tag)
                f = b.font()
                f.setBold(tag == "B")
                f.setItalic(tag == "I")
                f.setUnderline(tag == "U")
                b.setFont(f)
                b.setToolTip(tip + ": the picked text")
                b.clicked.connect(lambda *_, t=tag: (wrap_selection(self.text, t), self.text.setFocus()))
                row.addWidget(b)
            row.addStretch(1)
            box.layout().addLayout(row)
        except Exception as error:
            _fw_log("drawnoterich build", error)
    P.build = build
    DA._fw_note_rich = True

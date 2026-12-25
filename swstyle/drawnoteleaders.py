# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a note can have more than one leader (one note, "4X" or "BREAK SHARP EDGES", pointing at several
edges). In the Note PM, Ctrl+click on the sheet adds another leader to the note:
- while it is being placed (after its first leader point): each Ctrl+click adds a leader point, then a plain click
  places the note, with all of them;
- after it is placed, or when a picked note is open in the PM: the Ctrl+click adds a leader to that note at once;
- a Ctrl+click on an added leader's point takes that leader away again.
Each added leader leaves the note's own side (Left / Right / Nearest, as the first), with the same leader style
(Straight / Bent / Underlined / Spline), arrow, line style and thickness.

Before this a note had one leader only (two notes were needed for two edges).

The added leaders' points are kept on the note, in its Note PM options (SWNoteOptions "tips", sheet mm, as the
Multi-jog Leader's "jogs"), so they are drawn again whenever the note is (text changed, $PRP links, Rebuild), they
stay on what they point at when the note is dragged, and they go with the note when the view it is attached to
moves (drawattach.follow), and when it is copied (drawlibrary.settle). With the setting on, a Multi-jog Leader's
jog points go with the view as well (before, they stayed where they were and the leader bent back to them at the
next redraw).

On by default. Switch: Preferences parameter "NoteMultipleLeaders" (Mod/FreeWorks/Drawings) =
True. A note that already has added leaders keeps drawing them with the setting off. install() (drawannot calls it
when it loads) wraps drawannot.note_svg and NotePanel (sheet_click, fmt, place, retext),
drawattach.follow and drawlibrary.settle.
"""

import inspect
import json
import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "NoteMultipleLeaders"
NEAR = 1.5                  # mm: a Ctrl+click this close to an added leader's point takes it away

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


def ctrl_held():
    from PySide import QtCore, QtWidgets
    return bool(QtWidgets.QApplication.keyboardModifiers() & QtCore.Qt.ControlModifier)


def _options(o):
    try:
        return json.loads(getattr(o, "SWNoteOptions", "") or "{}")
    except ValueError:
        return {}


def tips_of(o):
    """The points of a note's added leaders (sheet mm)."""
    return [tuple(t) for t in (_options(o).get("tips") or [])]


def set_tips(o, tips):
    f = _options(o)
    if tips:
        f["tips"] = [list(t) for t in tips]
    else:
        f.pop("tips", None)
    if "SWNoteOptions" not in o.PropertiesList:
        o.addProperty("App::PropertyString", "SWNoteOptions", "FreeCAD", "the Note PM's other options")
    o.SWNoteOptions = json.dumps(f)


def shift(o, dx, dy, jogs=True):
    """A note's added leader points (and its Multi-jog points, when jogs) moved by dx, dy."""
    f = _options(o)
    keys = ("tips", "jogs") if jogs else ("tips",)
    if not any(f.get(k) for k in keys):
        return False
    for k in keys:
        if f.get(k):
            f[k] = [[float(x) + dx, float(y) + dy] for x, y in f[k]]
    o.SWNoteOptions = json.dumps(f)
    return True


def leaders_svg(DA, args, tips):
    """SVG of the added leaders of a note drawn by note_svg with args (its bound arguments)."""
    text, at, size = args["text"], args["at"], args["size"]
    if args.get("upper"):
        text = text.upper()
    lines, w = DA.note_lines(text, size, args.get("wrap") or 0.0, args.get("align"), DA.drawn_font(args.get("font"), args.get("doc")),
                             "" if args.get("link") else args.get("look") or "")
    h = size * 1.4 * len(lines)
    angle, border, pad = args.get("angle") or 0.0, args.get("border") or "None", args.get("pad", 1.5)
    fw, fh = DA.frame_size(w, h, size, border, args.get("border_size") or "Tight Fit", args.get("border_user") or 10.0)
    style, attach, arrow = args.get("leader_style") or "Bent", args.get("attach") or "Nearest", args.get("arrow")
    out = []
    for t in tips:
        tx, ty = DA._rel(at, t)
        left = DA.at_left(attach, tx, ty, angle)
        (sx, ly), (s2, y2) = DA.leader_begin(left, w, h, size, angle, border, fw, fh, pad)
        if style == "Straight":
            out.append(DA._arrow(tx, ty, sx, ly, arrow))
        elif style == "Spline":
            out.append(DA._spline_leader(tx, ty, sx, ly, arrow))
        elif style == "Underlined":
            out.append(DA._arrow(tx, ty, *DA._spun(-w / 2 - 1 if left else w / 2 + 1, h / 2 + 0.6, angle), arrow))
        else:                                       # Bent: its own shoulder, then to the point
            out.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>'
                       % (sx, ly, s2, y2, DA.STROKE))
            out.append(DA._arrow(tx, ty, s2, y2, arrow))
    lead = "".join(out)
    if args.get("leader_width"):
        lead = lead.replace('stroke-width="%g"' % DA.STROKE, 'stroke-width="%g"' % args["leader_width"])
    if args.get("leader_dash"):
        lead = lead.replace("<line ", '<line stroke-dasharray="%s" ' % args["leader_dash"])
        lead = lead.replace("<path ", '<path stroke-dasharray="%s" ' % args["leader_dash"])
    return lead


def wrap_note_svg(DA, note0):
    sig = inspect.signature(note0)

    def note_svg(*a, **kw):
        tips = kw.pop("tips", None) or ()
        body, reach = note0(*a, **kw)
        if not tips:
            return body, reach
        try:
            b = sig.bind(*a, **kw)
            b.apply_defaults()
            args = dict(b.arguments)
            if args.get("tip") is None:
                return body, reach                  # added leaders go with the note's first leader
            body += leaders_svg(DA, args, tips)
            at, tip = args["at"], args["tip"]
            r = DA._Reach(float(reach) - DA._reach(at, tip) + max([DA._reach(at, tip)] +
                                                                  [DA._reach(at, t) for t in tips]))
            r.rx, r.ry = reach.rx, reach.ry
            for t in tips:
                tx, ty = DA._rel(at, t)
                if r.rx is not None:
                    r.rx = max(r.rx, abs(tx) + 3.0)
                if r.ry is not None:
                    r.ry = max(r.ry, abs(ty) + 3.0)
            return body, r
        except Exception as error:
            _fw_log("drawnoteleaders draw", error)
            return body, reach
    params = list(sig.parameters.values())
    params.append(inspect.Parameter("tips", inspect.Parameter.KEYWORD_ONLY, default=()))
    note_svg.__signature__ = sig.replace(parameters=params)    # redraw_note passes on the options it lists
    note_svg.__doc__ = note0.__doc__
    note_svg._fw_note0 = note0
    return note_svg


def _pending(panel):
    return panel.__dict__.setdefault("_fw_tips", [])


def _placing(panel):
    return getattr(panel, "tip", None) is not None or bool(getattr(panel, "_jog_clicks", None))


def ctrl_click(panel, p):
    """A Ctrl+click in the Note PM: a leader added (or an added one taken away). True when it handled it."""
    from . import drawannot as DA
    if panel.hole_button.isChecked() or panel.painter.isChecked():
        return None
    if panel.leader_type() == "No Leader":
        panel.say("More leaders need the first one: pick a leader type in Leader, then Ctrl+click.")
        return True
    p = (float(p[0]), float(p[1]))
    if _placing(panel):
        tips = _pending(panel)
        hit = next((t for t in tips if math.hypot(t[0] - p[0], t[1] - p[1]) < NEAR), None)
        if hit is not None:
            tips.remove(hit)
            panel.say("Leader taken away. Ctrl+click for more leaders, or click where the note goes.")
        else:
            tips.append(p)
            panel.say("Leader added. Ctrl+click for more leaders, or click where the note goes.")
        return True
    note = getattr(panel, "editing", None) or getattr(panel, "last", None)
    if note is None:
        panel.say("Click the first leader's point, then Ctrl+click the others.")
        return True
    t0 = getattr(note, "SWTip", None)
    if t0 is None or t0.z < 0:
        panel.say("This note has no leader: more leaders go with a note that has one.")
        return True
    tips = tips_of(note)
    hit = next((t for t in tips if math.hypot(t[0] - p[0], t[1] - p[1]) < NEAR), None)
    if hit is not None:
        tips.remove(hit)
    else:
        tips.append(p)
    set_tips(note, tips)
    DA.redraw_note(note)
    note.Document.recompute()
    panel.say(("Leader taken away from %s." if hit is not None else "Leader added to %s. Ctrl+click for more.")
              % note.Label)
    return True


def install(DA):
    if getattr(DA, "_fw_note_leaders", False):
        return
    DA.note_svg = wrap_note_svg(DA, DA.note_svg)
    cls = DA.NotePanel
    click0, fmt0, place0, retext0 = cls.sheet_click, cls.fmt, cls.place, cls.retext

    def sheet_click(self, p, _click0=click0):
        if enabled() and ctrl_held():
            try:
                if ctrl_click(self, p):
                    return True
            except Exception as error:
                _fw_log("drawnoteleaders click", error)
        return _click0(self, p)

    def fmt(self, _fmt0=fmt0):
        out = _fmt0(self)
        try:
            if self.__dict__.get("_fw_for_last") and getattr(self, "last", None) is not None:
                tips = tips_of(self.last)           # the note on the sheet: its own added leaders
            else:
                tips = list(_pending(self)) if _placing(self) or self.__dict__.get("_fw_placing") else []
            if tips:
                out["tips"] = [list(t) for t in tips]
        except Exception as error:
            _fw_log("drawnoteleaders fmt", error)
        return out

    def place(self, p, tip, _place0=place0):
        self._fw_placing = True
        try:
            return _place0(self, p, tip)
        finally:
            self._fw_placing = False
            _pending(self)[:] = []                  # they are the placed note's now

    def retext(self, _retext0=retext0):
        self._fw_for_last = True
        try:
            return _retext0(self)
        finally:
            self._fw_for_last = False
    cls.sheet_click, cls.fmt, cls.place, cls.retext = sheet_click, fmt, place, retext
    try:
        from . import drawattach as AT
        follow0 = AT.follow

        def follow(doc, _follow0=follow0):
            before = {o.Name: (float(o.X), float(o.Y)) for o in doc.Objects
                      if getattr(o, "SWAnnotation", "") == "Note" and getattr(o, "SWAttachedTo", "")}
            moved = _follow0(doc)
            for o in moved or []:
                xy = before.get(getattr(o, "Name", ""))
                if xy is None:
                    continue
                try:
                    shift(o, float(o.X) - xy[0], float(o.Y) - xy[1], jogs=enabled())
                except Exception as error:
                    _fw_log("drawnoteleaders follow", error)
            return moved
        AT.follow = follow
    except Exception as error:
        _fw_log("drawnoteleaders follow install", error)
    try:
        from . import drawlibrary as LB
        settle0 = LB.settle

        def settle(page, o, at, delta=None, _settle0=settle0):
            if delta is not None and getattr(o, "SWAnnotation", "") == "Note":
                try:
                    shift(o, float(delta[0]), float(delta[1]), jogs=enabled())
                except Exception as error:
                    _fw_log("drawnoteleaders settle", error)
            return _settle0(page, o, at, delta)
        LB.settle = settle
    except Exception as error:
        _fw_log("drawnoteleaders settle install", error)
    DA._fw_note_leaders = True

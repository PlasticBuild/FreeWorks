# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a stacked balloon's balloons are linked to their components, so they follow the BOM.

In SolidWorks each balloon of a stack is attached to a component: renumber the BOM (Sort, item number typed in,
Do not change item numbers off), and every balloon in the stack shows its component's new item number, and the
stack's quantities follow the BOM's QTY. A component deleted leaves its balloon with the old number (dangling).
Single balloons here already did that (drawannot.refresh_balloons); a stacked balloon was drawn once with the item
numbers of that moment, as plain text, so after a renumber the stack pointed at the wrong rows.

On, the Stacked Balloon PM keeps, with the stack it makes, the component each balloon was picked from
(SWStackComponents, beside SWItems), its view (SWView), its leader end and its settings (direction, style, size,
quantity placement and denotation: SWStackOptions). Whenever the balloons are refreshed (refresh_balloons: a BOM
sorted, updated, an item number typed, a balloon placed), each linked stack works out its components' item numbers
and quantities again and, when one changed, is drawn again the same way at its place (its leader end moved with it
when the stack was moved). Item numbers typed into the PM by hand (no component) stay as typed.

On by default. Switch: Preferences parameter "StackedBalloonFollow" (Mod/FreeWorks/Drawings) =
True, read live. install() (drawannot calls it when it loads) wraps StackedBalloonPanel's _number and rebuild, and
drawannot.refresh_balloons.
"""

import json
import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "StackedBalloonFollow"
COMPS = "SWStackComponents"
OPTIONS = "SWStackOptions"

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


def qty_text(q, denote):
    return "%s%s" % (q, denote) if denote in ("X", "x", " X") else "%s %s" % (q, denote)


def stack_body(DA, items, qtys, opts, at, tip):
    """The stack's SVG body and reach, drawn as the Stacked Balloon PM draws it. qtys: per item, "" for none."""
    fit = opts.get("size", "2 Characters")
    T = DA.TEXT_SIZE
    chars = max([len(str(i)) for i in items] + [1]) if fit == "Tight Fit" else int(fit.split()[0])
    r = max(2.0, T * (0.45 * chars + 0.75))
    step = {"Up": (0, -2 * r), "Down": (0, 2 * r), "Left": (-2 * r, 0), "Right": (2 * r, 0)}[
        opts.get("direction", "Right")]
    body = []
    for n, it in enumerate(items):
        cx, cy = step[0] * n, step[1] * n
        body.append(DA._stack_outline(opts.get("shape", "Circular"), cx, cy, r))
        body.append('<text x="%g" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="middle">%s</text>'
                    % (cx, cy + T * 0.35, T, DA._esc(it)))
        q = qtys[n] if n < len(qtys) else ""
        if opts.get("qty") and q:
            where = opts.get("where", "Right")
            qx, qy, anchor = {"Right": (cx + r + 0.8, cy + T * 0.35, "start"),
                              "Left": (cx - r - 0.8, cy + T * 0.35, "end"),
                              "Top": (cx, cy - r - 0.8, "middle"),
                              "Bottom": (cx, cy + r + T + 0.4, "middle")}[where]
            body.append('<text x="%g" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="%s">%s</text>'
                        % (qx, qy, T, anchor, DA._esc(qty_text(q, opts.get("denote", "X")))))
    tx, ty = DA._rel(at, tip)
    L = math.hypot(tx, ty)
    if L > r:
        body.append(DA._arrow(tx, ty, tx * r / L, ty * r / L, "Dot"))
    reach = max(abs(step[0]), abs(step[1])) * len(items) + r + DA._reach(at, tip)
    return "".join(body), reach


def options_of(panel):
    return {"direction": panel.direction.currentText(), "shape": panel.shape.currentText(),
            "size": panel.size.currentText(), "qty": bool(panel.qty_box.isChecked()),
            "where": panel.qty_where.currentText(), "denote": panel.qty_denote.currentText()}


def _prop(s, name, kind, tip):
    if name not in s.PropertiesList:
        s.addProperty(kind, name, "FreeCAD", tip)
        try:
            s.setPropertyStatus(name, "Hidden")
        except Exception as error:
            _fw_log("drawstackfollow hide", error)


def keep(panel, s):
    """On a stack the PM just drew: its components, view, leader end and settings."""
    _sym, tip, at, items = panel.stack
    comps = getattr(panel, "_fw_comps", {})
    _prop(s, COMPS, "App::PropertyStringList", "the component of each stacked balloon")
    s.SWStackComponents = [comps.get(str(it), "") for it in items]
    _prop(s, "SWView", "App::PropertyString", "the view the stack is on")
    s.SWView = panel.view.Name if panel.view is not None else ""
    _prop(s, OPTIONS, "App::PropertyString", "Stacked Balloon settings and leader end")
    s.SWStackOptions = json.dumps(dict(options_of(panel), tip=list(tip), at=list(at)))


def stack_tip(opts):
    """The leader end (sheet mm): it stays where it points when the stack is dragged, and goes with the view when
    that moves (drawattach.follow)."""
    t = opts.get("tip")
    return (float(t[0]), float(t[1])) if t else None


def _options(s):
    try:
        return json.loads(getattr(s, OPTIONS, "") or "{}")
    except ValueError:
        return {}


def _draw(DA, s, opts, items, qtys, tip):
    body, reach = stack_body(DA, items, qtys, opts, (float(s.X), float(s.Y)), tip)
    font = DA.doc_font(s.Document)
    if font:
        body = DA.with_font(body, font)
    s.Symbol = DA.symbol_svg(body, reach)


def redraw(DA, s):
    """The stack as it is, drawn again at its place to its leader end. True when it was."""
    opts = _options(s)
    tip = stack_tip(opts)
    if tip is None:
        return False
    _draw(DA, s, opts, list(s.SWItems or []), list(opts.get("qtys") or []), tip)
    return True


def refresh_stack(DA, s):
    """The stack drawn again when its components' item numbers or quantities changed. True when it was."""
    doc = s.Document
    view = doc.getObject(getattr(s, "SWView", "") or "")
    opts = _options(s)
    if view is None or not opts:
        return False
    items = list(s.SWItems or [])
    comps = list(getattr(s, COMPS, []) or [])
    new = []
    for n, it in enumerate(items):
        c = comps[n] if n < len(comps) else ""
        got = None
        if c and not DA._component_gone(view, c):
            try:
                got = DA.item_of_component(view, c)
            except Exception as error:
                _fw_log("drawstackfollow item", error)
        new.append(str(got) if got else str(it))           # typed by hand, or its component gone: as it was
    qtys = []
    if opts.get("qty"):
        for it in new:
            try:
                qtys.append(DA.quantity(view, it) or "")
            except Exception:
                qtys.append("")
    old_q = opts.get("qtys")
    if new == items and (not opts.get("qty") or qtys == old_q):
        return False
    tip = stack_tip(opts)
    if tip is None:
        return False
    _draw(DA, s, opts, new, qtys, tip)
    s.SWItems = new
    opts.update(at=[float(s.X), float(s.Y)], qtys=qtys)
    s.SWStackOptions = json.dumps(opts)
    return True


def refresh_stacks(DA, doc, page=None):
    out = []
    for s in list(doc.Objects):
        if getattr(s, "SWAnnotation", "") != "StackedBalloon" or COMPS not in getattr(s, "PropertiesList", ()):
            continue
        if page is not None and s not in page.Views:
            continue
        try:
            if refresh_stack(DA, s):
                out.append(s)
        except Exception as error:
            _fw_log("drawstackfollow refresh", error)
    return out


def install(DA):
    P = DA.StackedBalloonPanel
    if getattr(P, "_fw_stack_follow", False):
        return
    number0, rebuild0, refresh0 = P._number, P.rebuild, DA.refresh_balloons

    def _number(self, view, p, _number0=number0):
        if not enabled():
            return _number0(self, view, p)
        try:
            item, comp = DA.item_number(view, p)
            n = str(item)
            if comp is not None:
                self.__dict__.setdefault("_fw_comps", {})[n] = comp.Name
            return n
        except Exception:
            return _number0(self, view, p)

    def rebuild(self, _rebuild0=rebuild0):
        s = _rebuild0(self)
        if s is not None and enabled():
            try:
                keep(self, s)
                if self.qty_box.isChecked() and self.view is not None:
                    opts = json.loads(s.SWStackOptions)
                    opts["qtys"] = [DA.quantity(self.view, it) or "" for it in s.SWItems]
                    s.SWStackOptions = json.dumps(opts)
            except Exception as error:
                _fw_log("drawstackfollow keep", error)
        return s

    def refresh_balloons(doc, page=None, _refresh0=refresh0):
        changed = _refresh0(doc, page)
        if enabled():
            try:
                stacks = refresh_stacks(DA, doc, page)
                if stacks:
                    doc.recompute()
                changed = list(changed or []) + stacks
            except Exception as error:
                _fw_log("drawstackfollow refresh_balloons", error)
        return changed
    P._number, P.rebuild, DA.refresh_balloons = _number, rebuild, refresh_balloons
    P._fw_stack_follow = True

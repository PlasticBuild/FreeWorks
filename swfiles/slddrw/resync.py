# SPDX-License-Identifier: LGPL-2.1-or-later
"""Reads on after something in a drawing that is not known yet (a table, a leader, a new kind of sketch entity).

A Definition stream has no lengths: an object ends where its last field ends, so a walk stops at the first one it does not
know, and everything after it was lost: the other views, dimensions and notes. Here such an object is left out: the place
where the walk goes on is found by trying. A place counts only when the drawing can be walked on from there, with every
object where the ones around it expect it. Objects are numbered in the order they are written, so the number of objects
inside the part left out is not known at first; the first reference to something written after it tells.

For reading only (walked.walk). Saving goes by renumber.walk, which refuses such a drawing."""
import hashlib
import re
import struct

from .mfc import grammar_real, walker

ERRORS = (walker.WalkError, ValueError, KeyError, IndexError, AttributeError, struct.error, RecursionError)
WORK = 160                  # megabytes read again and again at most, for one drawing: some seconds. (Not a time: opening and
                            # saving must find the same things, also on a busy computer.)
FAR = 1 << 19               # bytes: a part left out is not longer
STEP = 3000                 # bytes of new ground that settle a place
DEPTH = 5                   # the objects a walk remembers as a whole: a sheet, its views, what is in their folders
OWN = ("d", "p", "g", "count", "objects", "classes", "ends", "trace", "notes", "marks", "refs", "owner", "cuts", "left_out",
       "first", "whole", "finished", "before", "same", "new")
WAYS = 3                    # explanations of one number that are followed up
LISTS = 16                  # an item may be the last of its list, with empty lists after it

FOLDER = "moDetailFolder_c"         # what is shown in a view, or on a sheet
VIEWS = ("moAbsoluteView", "moUnfoldedView", "moAuxiliaryView", "moDetailView", "moSectionAssemView",
         "moSectionPartView", "moOverlayView")
LIST_OWNERS = (FOLDER, "moDrawing_c", "moDrSheet", *VIEWS)
SHOWN = re.compile(r"moDisplay\w+$|mo\w+ViewLabel_c$")
FEATURES = ("moRefPlane_c", "moProfileFeature_c", "moDrSectionLine_c", "moDetailCircle_c", "moBreakLine_c", "moOverlayView")
SHEET_ITEMS = ("moDrTemplate", "moRefPlane_c", "moProfileFeature_c", "moRevisionTableFeat_c", "moBomFeat_c", *VIEWS)
CUT_PART = "moSectionPart_c"         # the whole model of the part in a section view, with its cut
TABLE = re.compile(r"mo(\w+Table|Bom)Feat_c$")            # what a table is made from (the table itself is read)
NOT_SHOWN = re.compile(TABLE.pattern + "|" + CUT_PART)     # nothing of it is on the sheet


class Shifted(walker.WalkError):
    """A reference to an object or class number that nothing has: ``number``, and the class names asked for."""

    def __init__(self, number, is_class, want, at):
        super().__init__("number %d is not known at %d" % (number, at))
        self.number, self.is_class, self.want = number, is_class, want


class Reader(walker.Reader):
    """walker.Reader that leaves out the objects at the offsets in ``cuts``: {offset: (end, objects inside, classes)}, the
    classes as ((number, name), ...) of those that were declared inside and are used again later."""

    def __init__(self, data, cuts, before=None):
        super().__init__(data, grammar_real.G)
        self.s24, self.bo_ends, self.cuts, self.left_out = 4, {}, cuts, {}
        self.first = min(cuts) if cuts else 1 << 60
        self.whole, self.finished = {}, []              # {offset: what an object there added}, see _again; the offsets
        self.before, self.same, self.new = before, -1, 0           # new: the bytes that needed no reading
        if before is not None:                          # an earlier walk: the same up to the first cut that differs
            self.same = min((at for at in {*cuts, *before.cuts} if cuts.get(at) != before.cuts.get(at)), default=1 << 60)

    def ptr(self, want=None):
        at = self.p
        if at < self.same and at in self.before.whole and self.before.whole[at][0] <= self.same:
            return self._again(at)
        if len(self.owner) > DEPTH:
            return self._ptr(at, want)
        lists = self._lists()
        start, count = [len(x) for x in lists], self.count
        got = self._ptr(at, want)
        if got and got[0] == "obj":
            state = {k: (v.copy() if isinstance(v, (dict, list, set)) else v) for k, v in vars(self).items() if k not in OWN}
            self.finished.append(at)
            self.whole[at] = (self.p, count, self.count, start, [len(x) for x in lists], state, got, [])
        return got

    def index(self, want):
        """An object's number written as a plain u32."""
        at, number = self.p, self.u32()
        if self.objects.get(number, ("",))[0] not in want:
            raise Shifted(number, False, want, at)

    def _lists(self):
        return self.trace, self.notes, self.marks, self.refs, self.finished

    def _again(self, at):
        """What the earlier walk made of the object here."""
        b = self.before
        end, first, count, start, stop, state, got, parts = b.whole[at]
        for mine, theirs, i, j in zip(self._lists(), b._lists(), start, stop):
            mine += theirs[i:j]
        if not parts:
            parts += [{n: x[n] for n in range(first, count) if n in x} for x in (b.objects, b.classes, b.ends, b.left_out)]
        for mine, part in zip((self.objects, self.classes, self.ends, self.left_out), parts):
            mine.update(part)
        vars(self).update({k: (v.copy() if isinstance(v, (dict, list, set)) else v) for k, v in state.items()})
        self.whole.update((a, b.whole[a]) for a in b.finished[start[-1]:stop[-1]])
        self.p, self.count = end, count
        self.new += end - at - 20 * (count - first)     # (putting them in place again takes time too)
        return got

    def _ptr(self, at, want):
        if at >= self.first:
            if at in self.cuts:
                return self._leave_out(at)
            tag = self.peek16()
            if tag & 0x8000 and tag != 0xFFFF:
                if tag & 0x7FFF not in self.classes:
                    raise Shifted(tag & 0x7FFF, True, want, at)
            elif tag and tag < 0x7FFF:
                if tag not in self.objects and any(i < tag <= i + self.cuts[self.objects[i][1]][1] for i in self.left_out):
                    self.raw(2)                             # something inside a part left out
                    self.objects[tag] = (want[0] if want else "", self.first)
                    return "ref", tag
                if tag not in self.objects or want and self.objects[tag][0] not in want:
                    raise Shifted(tag, False, want, at)
        return super().ptr(want)

    def _leave_out(self, at):
        self.marks.append((at, self.count))
        tag = self.u16()
        if tag == 0xFFFF:
            self.u16()
            name = self.raw(self.u16()).decode("ascii")
            self.classes[self.count] = name
            self.count += 1
        else:
            name = self.classes[tag & 0x7FFF]
        i = self.count
        end, inside, classes = self.cuts[at]
        self.objects[i], self.ends[i], self.left_out[i] = (name, at), end, name
        self.trace.append((at, name, i))
        self.classes.update(classes)
        self.count += 1 + inside
        self.p = end
        return "obj", i


def _run(data, start, cuts, before=None):
    r = Reader(data, cuts, before)
    r.p = start
    try:
        r.ptr()
    except ERRORS as exc:
        return r, None if sheets_read(r) else exc
    finally:
        r.before = None
        r.reach = r.marks[-1][0]                        # the last pointer: a wrong length can take ``p`` far beyond it
    return r, None


def sheets_read(r):
    """The walk got past the last sheet: what comes then (the views' settings, the drafting standard, line fonts) is not
    drawn."""
    return any(key == "sheets_end" for key, _at, _i in r.notes)


def _read_bytes(r, cuts):
    """How much was read: as far as the walk got, without the parts left out."""
    return r.reach - sum(end - at for at, (end, _n, _c) in cuts.items())


class _Search:
    def __init__(self, data, start):
        self.data, self.start, self.left = data, start, WORK * 1000000

    def late(self):
        return self.left < 0

    def _run(self, cuts, before=None):
        r, exc = _run(self.data, self.start, cuts, before)
        self.left -= r.p - r.new + 10000
        return r, exc

    def run(self, cuts, before):
        """The walk with these cuts, the numbers inside the parts left out settled as far as the walk got."""
        return self._settle(*self._run(cuts, before), cuts)

    def _settle(self, r, exc, cuts):
        best, ways = (r, exc, cuts), []
        if not isinstance(exc, Shifted):
            return best
        for n, tried in enumerate(self._explained(r, exc, cuts)):
            r2, exc2 = self._run(tried, r)
            if exc2 is None:
                return r2, None, tried
            if r2.reach > r.reach:
                ways.append((r2.reach, -n, r2, exc2, tried))
            if self.late():
                break
        for _reach, _n, *way in sorted(ways, key=lambda w: w[:2], reverse=True)[:WAYS]:
            got = self._settle(*way)
            if got[1] is None or got[0].reach > best[0].reach:
                best = got
            if best[1] is None or best[0].reach > r.reach + STEP or self.late():
                break
        return best

    def _explained(self, r, exc, cuts):
        """cuts with something more known that would make sense of a number nothing has, the likeliest first."""
        host = next((n for _at, n, i in reversed(r.trace) if i not in r.ends), None)
        shown = host == FOLDER and exc.want is None and exc.is_class
        if exc.is_class:                                        # a class declared inside a part left out
            for i, _name in r.left_out.items():
                at = r.objects[i][1]
                end, inside, classes = cuts[at]
                if i < exc.number <= i + inside:
                    names = self._declared(at, end)
                    before = [names.index(n) for k, n in classes if k < exc.number]
                    after = [names.index(n) for k, n in classes if k > exc.number]
                    for name in names[max(before, default=-1) + 1:min(after, default=len(names))]:
                        if name in exc.want if exc.want else not shown or SHOWN.match(name):
                            yield {**cuts, at: (end, inside, classes + ((exc.number, name),))}
                    return
        places, out = sorted(cuts), []
        at_of = {number: at for at, number in r.marks}
        for number, name in r.classes.items() if exc.is_class else ((i, c) for i, (c, _at) in r.objects.items()):
            at = at_of.get(number, r.objects[number][1] if number in r.objects else None)
            if number < exc.number and at is not None and (name in exc.want if exc.want else not shown or SHOWN.match(name)):
                before = [p for p in places if p < at]
                if before:
                    out.append((exc.number - number, before[-1]))
        for more, at in sorted(out)[:80]:                       # numbers written after a part left out: more objects are in it
            end, inside, classes = cuts[at]
            if inside + more <= (end - at) / 16:
                yield {**cuts, at: (end, inside + more, classes)}

    def _declared(self, at, end):
        """The names of the classes declared between two offsets, in file order."""
        found = re.compile(rb"\xff\xff..(.)\0([a-z]\w{3,60})", re.S).finditer(self.data, at + 6, end)
        return [m.group(2)[:m.group(1)[0]].decode("ascii") for m in found if m.group(1)[0] <= len(m.group(2))]

    def ends(self, r, at, name, inside):
        """Where the item written at ``at`` may end, in file order: where another item of the same list starts, or what comes
        after the list. ``inside``: the classes the list is in, the nearest last."""
        if inside[-1] == "moDrawing_c":
            yield from self._after_sheet(r, at + 6)
            return
        if name == CUT_PART:
            yield from self._cut_part_end(r, at)
            return
        data, folder = self.data, inside[-1] == FOLDER
        low = at + (6 + len(name) if data[at:at + 2] == b"\xff\xff" else 2)
        high = next(self._next_sheets(r, low), min(len(data), low + FAR))
        items = SHEET_ITEMS
        if r.trace and max((a, n) for a, n, _i in r.trace if n in ("moDrSheet", "moDrTemplate"))[1] == "moDrTemplate":
            items = SHEET_ITEMS[1:]                                     # a sheet has one sheet format
        in_view = (inside[-2] if folder and len(inside) > 1 else inside[-1]) in VIEWS
        trial, found = Reader(data, {}), []
        for m in re.compile(rb"[\x80-\xff]").finditer(data, low + 1, high):
            tag = m.start() - 1
            trial.classes = r.classes
            if tag < low or not trial.is_tag(tag):
                continue
            v = struct.unpack_from("<H", data, tag)[0]
            other = data[tag + 6:tag + 6 + data[tag + 4]].decode("ascii") if v == 0xFFFF else r.classes[v & 0x7FFF]
            table = v == 0xFFFF and not in_view and TABLE.match(other)
            if folder and SHOWN.match(other) and self._reads(trial, r, tag):
                found.append(tag)
                n = 1
                while n <= LISTS and tag - 2 * n >= low:                # the last of its list: the next list's length first
                    v = struct.unpack_from("<H", data, tag - 2 * n)[0]
                    if n == 1 and not 0 < v < 2000 or n > 1 and v:
                        break
                    found.append(tag - 2 * n)
                    n += 1
            elif folder and (table or other in (FEATURES if in_view else items) and self._reads(trial, r, tag)):
                rest = 34 + (44 if in_view else 76)                     # the end of the folder (grammar_real.detail_folder)
                if not any(data[tag - 34:tag]):
                    if not in_view:
                        found.append(tag - rest)
                    else:
                        found.append(tag)                               # (its last list holds a sketch of the model)
                    for n in range(1, LISTS + 1) if in_view else ():
                        if any(data[tag - rest - 2 * n:tag - rest - 2 * n + 2]):
                            break
                        found.append(tag - rest - 2 * n)
                yield from [q for q in found if q >= low]
                return                                                  # (the folder can't go on in the next feature)
            elif not folder and (table or other in (FEATURES if in_view else items) and self._reads(trial, r, tag)):
                found.append(tag)
            elif in_view and other in items and other != "moRefPlane_c" and self._reads(trial, r, tag):
                high = tag                                              # the next view: the end of this one is before it
                break
            if len(found) > 40:
                break
        yield from [q for q in found if q >= low]
        if not folder:
            yield from (self._view_ends if in_view else self._sheet_ends)(low, high)

    def _next_sheets(self, r, low):
        """Where the next sheets start."""
        sheet = next((n for n, name in r.classes.items() if name == "moDrSheet"), None)
        tag, high = struct.pack("<H", (sheet or 0) | 0x8000), min(len(self.data), low + FAR)
        q = self.data.find(tag, low, high) if sheet is not None else -1
        while q >= 0:
            if self._reads(Reader(self.data, {}), r, q, 300):
                yield q
            q = self.data.find(tag, q + 1, high)

    def _cut_part_end(self, r, at):
        """Where the whole model of the cut part in a section view ends: at the record of its cutting line."""
        end = self.data.find(b"\xff\xff\1\0\x13\0moCompSectionLine_c", at)
        number = {name: 0x8000 | n for n, name in r.classes.items()}
        if "moCompSectionLine_c" in number and "moUnitComponent_c" in number:
            end = self.data.find(struct.pack("<2H", number["moCompSectionLine_c"], number["moUnitComponent_c"]), at)
        if end >= 0:
            yield end

    def _after_sheet(self, r, low):
        """Where a part of the drawing itself may end: at the next sheet, or what follows the last one."""
        yield from self._next_sheets(r, low)
        end = self.data.find(b"\xff\xff\1\0\x0a\0moRelMgr_c", low)
        if end >= 0:
            yield end

    def _reads(self, trial, r, at, enough=40):
        """An object with everything in it can be read at ``at``, or ``enough`` of it until a number given meanwhile matters."""
        self.left -= 10000 + 20 * len(r.objects)
        trial.classes, trial.objects = dict(r.classes), dict(r.objects)
        trial.trace, trial.p, trial.count, trial.first, trial.owner = [], at, 1 << 20, 0, [i for i in r.objects if i not in r.ends][:3]
        try:
            trial.ptr()
            return True
        except Shifted:
            return trial.p - at > enough
        except ERRORS as exc:
            return str(exc).startswith("no grammar") and (trial.p - at > enough or len(trial.trace) == 0)

    def _view_ends(self, low, high):
        """Where the last part of a view may start: 47 bytes, a text, and its place on the sheet (grammar_real.view_tail)."""
        for m in re.compile(rb"\xff\xfe\xff").finditer(self.data, low + 47, high):
            p = m.end() + 1 + 2 * self.data[m.end()] + 68
            if p + 105 < len(self.data) and self.data[p] < 2:
                *_turn, x, y, _z, scale = struct.unpack_from("<%dd" % (13 if self.data[p] else 4), self.data, p + 1)
                if -20 < x < 20 and -20 < y < 20 and 1e-5 < scale < 1e5:
                    yield m.start() - 47

    def _sheet_ends(self, low, high):
        """Where the last part of a sheet may start: 47 bytes, a text and the paper size (grammar_real.sheet)."""
        for m in re.compile(rb"\xff\xfe\xff").finditer(self.data, low + 47, high):
            p = m.end() + 1 + 2 * self.data[m.end()]
            if p + 103 < len(self.data):
                h, w = struct.unpack_from("<2d", self.data, p + 86)
                if .05 < h < 5 and .05 < w < 5:
                    yield m.start() - 47

    def improve(self, r, exc, cuts, again=0):
        """(walk, error, cuts) of a walk that reads more than r, or None."""
        open_ = [(at, name) for at, name, i in r.trace if i not in r.ends]
        last = max(r.objects, default=0)
        if last and last not in r.ends and (r.objects[last][1], r.objects[last][0]) not in open_:
            open_.append((r.objects[last][1], r.objects[last][0]))                     # a class without a grammar
        had, best, most = _read_bytes(r, cuts), None, 0
        for k in range(len(open_) - 1, 0, -1):                 # the smallest part first
            inside, (at, name) = [n for _at, n in open_[:k]], open_[k]
            if inside[-1] not in LIST_OWNERS and name != CUT_PART or name == "moDrSheet":    # (an empty sheet helps nobody)
                continue
            for end in self.ends(r, at, name, inside):
                tried = {p: c for p, c in cuts.items() if not at <= p < end}
                tried[at] = (end, 2 * len(self._declared(at, end)), ())                # (a class and its first object)
                got = self.run(tried, r)
                if got[1] is not None and again < 2 and end <= got[0].reach < end + 80:    # the next one is not known either
                    got = self.improve(*got, again + 1) or got
                read = _read_bytes(got[0], got[2])
                if read > max(had, most) + 200 or got[1] is None and read > max(had, most):
                    best, most = got, read
                    if got[1] is None:
                        return best
                if best is not None and end > best[0].reach or self.late():
                    break
            if best is not None and most - had > STEP or self.late():
                break
        return best


_FOUND = {}                 # {digest of a stream: its cuts}: a drawing is read several times while it is opened or saved


def walk(data, start=36):
    """walked.walk that goes on after what it does not know. The reader's ``left_out``: {object: its class}."""
    key = hashlib.blake2b(data, digest_size=16).digest()
    r, exc = _run(data, start, _FOUND.get(key, {}))
    if exc is None or key in _FOUND:
        return r, exc
    search, cuts = _Search(data, start), {}
    while exc is not None and not search.late() and len(cuts) < 20:
        got = search.improve(r, exc, cuts)
        if got is None:
            break
        r, exc, cuts = got
    if len(_FOUND) > 50:
        _FOUND.clear()
    _FOUND[key] = cuts
    return r, exc

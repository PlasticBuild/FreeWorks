# SPDX-License-Identifier: LGPL-2.1-or-later
"""What is picked on an end of a boss or cut stays on that end when its end conditions change.

FreeCAD names the face an extrusion starts from "FAC" and the one it ends on "G0;XTR", and their edges in the same way.
Where it starts from depends on the settings: with one direction at the sketch, with two directions at the end of
Direction 1. So the names of the two ends change places when a boss gets a Direction 2, or loses it, and a sketch on its
top went to its bottom without a word. Up To Surface, Up To Next and draft to both sides give other names again.

snaps(doc) notes the block of each boss and cut (AddSubShape) as it is now. now(rec, ...) reads a pick's history (a
record of persistrefs._trail_rec) in the names that the same ends, edges and sides have today.
"""
import re

import FreeCAD as App

KINDS = ("PartDesign::Pad", "PartDesign::Pocket")
SETTINGS = ("SideType", "Type", "Type2", "StartType")

_HEAD = re.compile(r"(g[0-9]+)(v[0-9]+)?;SKT@([0-9a-f]+)")
_STEP = re.compile(r";(:?[A-Z]+)")
_LAST = re.compile(r"([@.])([0-9a-f]+)$")

MOST = 6000         # letters of long texts that are kept in the file with one pick
_noted = {}         # document -> {feature id: Snap}, those of the last look


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


class Snap(object):
    """The block of a boss or cut at one time, and what says which end is which."""

    def __init__(self, feature, tool, number):
        self.feature, self.tool, self.number = feature, tool, number
        turn = -1.0 if feature.Reversed else 1.0
        # (the block is kept in the feature's own coordinates)
        self.along = feature.Placement.Rotation.inverted().multVec(feature.Direction) * turn
        self.way = tuple(str(getattr(feature, name, "")) for name in SETTINGS) + tuple(
            bool(getattr(feature, name, 0)) for name in ("TaperAngle", "TaperAngle2"))
        self.start = None
        sketch = feature.Profile[0] if feature.Profile else None
        if self.way[0] == "One side" and self.way[1].startswith("UpTo") and sketch is not None:
            here = feature.Placement.inverse().multiply(sketch.Placement)
            normal = here.Rotation.multVec(App.Vector(0, 0, 1))
            self.start = here.Base + normal * float(getattr(feature, "StartOffset", 0)), normal
        self._like = None
        self._tables = {}

    def like(self):
        """Two blocks with the same answer call their ends the same. None: the names are new at each rebuild."""
        if self._like is None:
            names = self.tool.ElementReverseMap.values()
            steps = set(tuple(_STEP.findall(n if isinstance(n, str) else n[0])) for n in names)
            self._like = self.way, steps, any("D" in s for s in steps)
        return None if self._like[2] else self._like[:2]

    def sign(self):
        """like() as a short text, "" for None."""
        got = self.like()
        if got is None:
            return ""
        import hashlib
        return hashlib.blake2b(repr((got[0], sorted(got[1]))).encode("utf-8"), digest_size=8).hexdigest()

    def names(self, straight, trails):
        """{the text picktrail has for an element of the block: what it is there}, see _what. straight: without draft."""
        if straight not in self._tables:
            try:
                self._tables[straight] = self._read(straight, trails)
            except Exception as err:
                _fw_log("endnames", err)
                self._tables[straight] = {}
        return self._tables[straight]

    def _read(self, straight, trails):
        t = trails(self.feature, self.tool)
        t.two_ways = not straight
        t.reader = t._read_by(t.reader.hasher, straight)
        out, twice = {}, set()
        for key, text in self._what(t):
            if text in out or key in twice or key in out.values():
                twice.add(key)          # it does not tell which: as if it had no name
                twice.add(out.get(text))
            out[text] = key
        return {text: key for text, key in out.items() if key not in twice}

    def _what(self, t):
        """(what it is, its text): ("side", line), ("corner", line and its end), ("end", 1 or 2, first line of the
        outline) for the face at the end of Direction 1 and the other one, ("rim", 1 or 2, line) for their edges."""
        from . import picktrail
        tool, heads = self.tool, {}

        def head(sub):
            if sub not in heads:
                got = t.of(sub)
                text = got and picktrail._long.get(got[0], got[0])
                heads[sub] = got and (_HEAD.match(text), got[0])
            return heads[sub] or (None, None)
        for solid in tool.Solids:
            ends = []
            for face in solid.Faces:
                name = "Face%d" % tool.findSubShape(face)[1]
                rim = ["Edge%d" % tool.findSubShape(e)[1] for e in face.Edges]
                if any(head(e)[0] is not None and head(e)[0].group(2) for e in rim) or \
                        any(e.isSeam(face) for e in face.Edges):        # (a round side can have a seam without a name)
                    if head(name)[0] is not None:
                        yield ("side", head(name)[0].group(1)), head(name)[1]
                    for e in rim:
                        if head(e)[0] is not None and head(e)[0].group(2) and e not in ends:
                            ends.append(e)
                            yield ("corner", head(e)[0].group(1) + head(e)[0].group(2)), head(e)[1]
                else:
                    ends.append((face, name, rim))
            ends = [x for x in ends if not isinstance(x, str)]
            if len(ends) != 2:
                continue
            if self.start is not None:          # one direction, up to something: the other end is at the sketch
                ends.sort(key=lambda x: -abs((x[0].CenterOfMass - self.start[0]).dot(self.start[1])))
            else:
                ends.sort(key=lambda x: -x[0].CenterOfMass.dot(self.along))
            for n, (_face, name, rim) in enumerate(ends, 1):
                lines = [head(e) for e in rim if head(e)[0] is not None]
                if not lines or head(name)[1] is None:
                    continue
                yield ("end", n, min((m.group(1) for m, _text in lines), key=lambda g: int(g[1:]))), head(name)[1]
                for m, text in lines:
                    yield ("rim", n, m.group(1)), text


class Kept(object):
    """A Snap as a file has it, of the names that one pick needs."""

    def __init__(self, sign, names):
        self._sign, self._names = sign, dict((text, tuple(what)) for text, what in names.items())

    def sign(self):
        return self._sign

    def names(self, _straight, _trails):
        return self._names


def _reached(rec):
    """All texts in rec, with the long ones that picktrail made shorter."""
    from . import picktrail
    out, longs, todo = [], {}, [rec]
    while todo:
        x = todo.pop()
        if isinstance(x, dict):
            todo += list(x) + list(x.values())
        elif isinstance(x, (list, tuple)):
            todo += x
        elif isinstance(x, str):
            out.append(x)
            for short in picktrail._SHORTER.findall(x):
                if short not in longs:
                    longs[short] = picktrail._long.get(short, "")
                    todo.append(longs[short])
    return " ".join(out), longs


def keep(rec, was, drafted, trails, cache):
    """For the file: which ends, edges and sides of which boss or cut the names in rec are, {feature id: [sign, {text:
    what}]}, and under "long" the texts that picktrail made shorter; None when it needs none."""
    from . import picktrail
    text, longs = _reached({k: v for k, v in rec.items() if k != "en"})
    out = {}
    for number, snap in (was or {}).items():
        profile = snap.feature.Profile
        if not profile or "SKT@%s" % _home(profile[0], cache) not in text:
            continue
        own, here = _home(snap.feature, cache), {}
        for name, what in snap.names(not drafted, trails).items():
            for x in sorted({name, picktrail._digest(_tagged(picktrail._long.get(name, name), own))}):
                if re.search(r"(?<![0-9A-Za-z])%s(?![0-9a-f])" % re.escape(x), text):
                    here[x] = list(what)
        if here:
            out[own] = [snap.sign(), here]
    if not out:
        return None
    longs = {a: b for a, b in longs.items() if b}
    if longs and sum(map(len, longs.values())) < MOST:
        out["long"] = longs
    return out


def from_file(kept, doc, cache):
    """What keep() gave, as snaps() has it."""
    from . import picktrail
    key = ("keptends", repr(kept))
    if key not in cache:
        for short, text in kept.get("long", {}).items():
            picktrail._long.setdefault(short, text)
        home = cache.get("home")
        back = home.local if home is not None else {}
        cache[key] = {int(back.get(own, own), 16): Kept(*row) for own, row in kept.items() if own != "long"}
    return cache[key]


def _home(obj, cache):
    """The number that obj has in history names; in a configuration's copy of a part it is the one in the part."""
    home, own = cache.get("home"), "%x" % obj.ID
    return own if home is None else home.ids.get(own, own)


def _tagged(text, own):
    """FreeCAD says in the block that the feature before made it, in the part that this one did."""
    m = _LAST.search(text)
    return text if m is None or m.group(2) == own else text[:m.start()] + m.group(1) + own


def snaps(doc, cache):
    """{feature id: Snap} of all bosses and cuts of doc as they are now. cache: that of one pass of the guard."""
    key = ("ends", doc.Name)
    got = cache.get(key)
    if got is None:
        old, new = _noted.get(doc.Name, {}), {}
        for kind in KINDS:
            for feature in doc.findObjects(kind):
                try:
                    tool = feature.AddSubShape
                    if tool.isNull() or "Invalid" in feature.State:
                        if feature.ID in old:
                            new[feature.ID] = old[feature.ID]
                        continue
                    number = tool.hashCode()
                    was = old.get(feature.ID)
                    new[feature.ID] = was if was is not None and was.number == number and was.feature is feature else \
                        Snap(feature, tool, number)
                except Exception as err:
                    _fw_log("endnames", err)
        if new.keys() == old.keys() and all(new[k] is old[k] for k in new):
            new = old
        got = cache[key] = _noted[doc.Name] = new
    return got


def forget(name):
    _noted.pop(name, None)


def changed(was, today):
    """The features of was whose ends may have other names today: [(their Snap then, now)]."""
    if not was or was is today:
        return []
    return [(old, today[k]) for k, old in was.items()
            if k in today and today[k] is not old and (not old.sign() or old.sign() != today[k].sign())]


def _new_texts(pairs, drafted, t, trails, cache):
    """{text then: text now} for all elements of these blocks. drafted: the pick was read with draft to both sides."""
    from . import picktrail
    key = ("endtexts", tuple((id(a), id(b)) for a, b in pairs), drafted, bool(t.two_ways))
    if key in cache:
        return cache[key]
    out = {}
    for old, new in pairs:
        here = {what: text for text, what in new.names(not t.two_ways, trails).items()}
        own = _home(new.feature, cache)

        def long(text):
            return picktrail._long.get(text, text)
        here = {what: (text, picktrail._digest(_tagged(long(text), own))) for what, text in here.items()}
        if any(a != b for a, b in here.values()):
            part = trails(new.feature, new.feature.Shape)
            part.read("Face")
            part.read("Edge")
            here = {what: a if part.pieces("Edge" if what[0] in ("rim", "corner") else "Face", a) else b
                    for what, (a, b) in here.items()}
        else:
            here = {what: a for what, (a, _b) in here.items()}
        for text, what in old.names(not drafted, trails).items():
            if what in here:
                for x in {text, picktrail._digest(_tagged(long(text), own))}:
                    out[x] = here[what]
    if drafted == bool(t.two_ways) and all(a == b for a, b in out.items()):
        out = {}
    cache[key] = out
    return out


def _reader(texts):
    """A function that gives a trail with all these texts in it replaced, also inside what was made from them."""
    from . import picktrail
    known = {}
    find = re.compile(r"(?<![0-9A-Za-z])(?:%s)(?![0-9a-f])|%s" % (
        "|".join(re.escape(x) for x in sorted(texts, key=len, reverse=True)), picktrail._SHORTER.pattern))

    def one(m):
        return texts.get(m.group(0)) or now(m.group(0))

    def now(text):
        if text in texts:
            return texts[text]
        got = known.get(text)
        if got is None:
            known[text] = text
            full = picktrail._long.get(text, text)
            new = find.sub(one, full) if full != text or not text.startswith("~") else text
            got = known[text] = text if new == full else picktrail._digest(picktrail._in_brackets_sorted(new))
        return got
    now.own = texts
    return now


def reading(was, drafted, doc, t, trails, cache):
    """What gives each text of a record made at the time of was as it is called now, or None when nothing changed."""
    pairs = changed(was, snaps(doc, cache))
    if not pairs:
        return None
    t.read("Face")
    texts = _new_texts(pairs, drafted, t, trails, cache)
    if not texts:
        return None
    key = ("endreader", id(texts))
    if key not in cache:
        cache[key] = _reader(texts), texts
    return cache[key][0]


def now(rec, read, t):
    """rec in the names of today. A pick on a block's own element is told by it alone, also when FreeCAD counts it or
    makes the block with draft to both sides now."""
    new = dict(rec)
    new.pop("en", None)
    for k in ("p", "g"):
        if new.get(k):
            new[k] = read(new[k])
    for k in ("f", "e", "o", "x", "pm", "join"):
        if new.get(k):
            new[k] = [read(x) if isinstance(x, str) else x for x in new[k]]
    if new.get("f"):
        new["f"] = sorted(new["f"])
    if new.get("fm"):
        new["fm"] = {read(x): [read(y) for y in row] for x, row in new["fm"].items()}
    if new.get("half"):
        new["half"] = [[[read(x) for x in own], [read(x) for x in other], at] for own, other, at in new["half"]]
    if rec.get("p") in read.own and rec["k"] != "Vertex":
        t.read(rec["k"])
        pieces = t.pieces(rec["k"], new["p"])
        if pieces:
            _piece, group, weak, _merged = t.of(pieces[0])
            new.update(g=group, w=weak, n=len(t.group(rec["k"], group)), u=rec["u"] or rec["w"])
            new.pop("d", None)
            if t.two_ways:
                new["d"] = True
            halved = bool(rec.get("d")) != bool(t.two_ways) or not t.there(new.get("f") or [])
            sides = t.sides(pieces[0]) if len(pieces) == 1 and new.get("f") and halved else None
            if sides:                   # with draft to both sides the face beside it is only one half of what it was
                new["f"] = sides
                new.pop("fm", None)
    return new

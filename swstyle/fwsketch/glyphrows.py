# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeCAD's nodes for the relations and sizes of the open sketch, read once.

Every read of a node through pivy costs about 40 microseconds, and each look at the pictures of the relations (after a
highlight, a solve, a zoom) took several thousand of them: 0.1 s in a sketch with 475 relations. FreeCAD makes the nodes anew
only when the list of relations changes. Until then the same nodes, and their fields, are handed out again: they are pivy's
own objects, only getChild(), getNumChildren() and getField() answer from here."""
from contextlib import contextmanager

_kept = {"group": None, "parent": None, "rows": (), "nodes": (), "labels": {}}
_now = []           # (view, parent, group) while a repaint runs
filled = {}         # id of a glyph's image node: its node id when fill_marks() had it last


def _fields(node):
    read, known = node.getField, {}

    def field(name):
        name = str(name)
        if name not in known:
            known[name] = read(name)
        return known[name]
    object.__setattr__(node, "getField", field)


def _remember(node, children):
    object.__setattr__(node, "getChild", children.__getitem__)
    object.__setattr__(node, "getNumChildren", children.__len__)


def changed(sep):
    """A node was put into this row, or taken out: its nodes are read again. Whoever does so calls this."""
    kind = type(sep)
    children = [kind.getChild(sep, k) for k in range(kind.getNumChildren(sep))]
    for node in children:
        node.ref()
        _fields(node)
    _kept["nodes"] = list(_kept["nodes"]) + children
    _kept["labels"].pop(id(sep), None)
    _remember(sep, children)


def drop():
    """Lets go of the nodes: the sketch was closed, or FreeCAD made new ones."""
    nodes = _kept["nodes"]
    _kept.update(group=None, parent=None, rows=(), nodes=(), labels={})
    filled.clear()
    for node in nodes:
        node.unref()


def _same(group):
    rows = _kept["rows"]
    if _kept["group"] is None or _kept["group"] != group:
        return False
    n = len(rows)
    # new nodes can't have the address of an old one: the old ones are held here
    return group.getNumChildren() == n and all(group.getChild(i) == rows[i] for i in {0, n // 2, n - 1} if n)


def _read(parent, group):
    drop()
    nodes, rows = [parent, group], []
    for i in range(group.getNumChildren()):
        sep = group.getChild(i)
        rows.append(sep)
        nodes.append(sep)
        if not hasattr(type(sep), "getNumChildren"):
            continue
        children = [sep.getChild(k) for k in range(sep.getNumChildren())]
        for node in children:
            _fields(node)
        nodes.extend(children)
        _remember(sep, children)
    for node in nodes:
        node.ref()
    _remember(group, rows)
    _kept.update(group=group, parent=parent, rows=rows, nodes=nodes)


def find(view):
    """(the node above, FreeCAD's node with one child for each relation) of the sketch open in this view, or (None, None)."""
    if _now and _now[-1][0] is view:
        return _now[-1][1:]
    from pivy import coin
    sa = coin.SoSearchAction()
    sa.setName("ConstraintGroup")
    sa.setInterest(coin.SoSearchAction.FIRST)
    sa.apply(view.getSceneGraph())
    path = sa.getPath()
    if path is None or path.getLength() < 2:
        return None, None
    group = path.getTail()
    if not _same(group):
        _read(path.getNodeFromTail(1), group)
    return _kept["parent"], _kept["group"]


def label_of(sep):
    """The SoDatumLabel in a size's nodes, or None."""
    labels = _kept["labels"]
    if id(sep) not in labels:
        labels[id(sep)] = next((n for n in map(sep.getChild, range(sep.getNumChildren()))
                                if n.getTypeId().getName().getString() == "SoDatumLabel"), None)
    return labels[id(sep)]


@contextmanager
def once(view):
    """During one repaint the nodes are looked for once."""
    try:
        found = find(view)
    except Exception:           # the view is closing
        found = None, None
    _now.append((view,) + tuple(found))
    try:
        yield
    finally:
        _now.pop()

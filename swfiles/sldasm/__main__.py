# SPDX-License-Identifier: LGPL-2.1-or-later
"""python -m sldasm dump FILE | edit SRC DST [mate=NAME:VALUE] [limit=NAME:HI:LO] [move=COMP:X:Y:Z] (SI units)"""

import json
import sys

from . import reader, writer


def _dump(path):
    res = reader.read(path)
    for key, tree in res["assemblies"].items():
        print("== %s (swVersion %s)" % (key, tree["version"]))
        for c in tree["components"]:
            t = [round(c["matrix"][i][3], 6) for i in range(3)]
            print("  %-28s %-4s fixed=%-5s suppressed=%-5s at %s mm" % (c["name"], c["kind"], c["fixed"], c["suppressed"], t))
        for m in tree["mates"]:
            extra = ""
            if m.get("value") is not None:
                extra += " value=%r" % m["value"]
            if m.get("MaximumVariation") is not None:
                extra += " limits=+%r/%r" % (m["MaximumVariation"], m["MinimumVariation"])
            print("  mate %-18s %-11s%s" % (m["name"], m["type"], extra))
            for e in m["entities"]:
                print("      %-30s %-8s %s %s r=%s" % (e["component"], e["ref"], e["point"] and [round(x, 4) for x in e["point"]],
                                                   e["dir"] and [round(x, 4) for x in e["dir"]], e["radius"]))
    for err in res["errors"]:
        print("note:", err)


def main(argv):
    if len(argv) >= 2 and argv[0] == "dump":
        _dump(argv[1])
        return 0
    if len(argv) >= 3 and argv[0] == "edit":
        values, limits, moves = {}, {}, {}
        for a in argv[3:]:
            k, _, v = a.partition("=")
            bits = v.split(":")
            if k == "mate":
                values[bits[0]] = float(bits[1])
            elif k == "limit":
                limits[bits[0]] = (float(bits[1]), float(bits[2]))
            elif k == "move":
                moves[bits[0]] = tuple(float(x) for x in bits[1:4])
        print(json.dumps(writer.edit(argv[1], argv[2], values, limits, moves), indent=1, default=str))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

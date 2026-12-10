# SPDX-License-Identifier: LGPL-2.1-or-later
"""Editable boolean over two independent native pad shapes."""

_STOCK_CORNER_ELEMENT = "FWCombineStockCorner"


def stock_corner_edge(stock, shape, *, independent=False):
    """Identify the full-height straight edge at the stock's lower-left corner."""
    import Part

    bounds = (stock.AddSubShape if independent else stock.Shape).BoundBox
    candidates = []
    for index, edge in enumerate(shape.Edges, 1):
        if len(edge.Vertexes) != 2 or not isinstance(edge.Curve, Part.Line):
            continue
        points = sorted((vertex.Point for vertex in edge.Vertexes), key=lambda point: point.z)
        if all(abs(point.x - bounds.XMin) < 1e-7 and abs(point.y - bounds.YMin) < 1e-7
               and abs(point.z - z) < 1e-7 for point, z in zip(points, (bounds.ZMin, bounds.ZMax), strict=True)):
            candidates.append(f"Edge{index}")
    if len(candidates) != 1:
        raise ValueError("The original Combine stock corner does not identify one vertical edge")
    return candidates[0]


class BodyCombine:
    def __init__(self, feature, tool, operation, *, track_stock_corner=False):
        feature.addProperty("App::PropertyLink", "Tool", "Combine", "Second solid body")
        feature.addProperty("App::PropertyEnumeration", "Operation", "Combine", "Boolean operation")
        feature.Tool = tool
        feature.Operation = ["Add", "Subtract", "Common"]
        feature.Operation = operation
        self._track_stock_corner = track_stock_corner
        feature.Proxy = self

    def execute(self, feature):
        stock, tool = feature.BaseFeature, feature.Tool
        if stock is None or tool is None or stock == tool:
            raise ValueError("Select two separate solid-producing features")
        first, second = stock.Shape, tool.Shape
        if len(first.Solids) != 1 or len(second.Solids) != 1:
            raise ValueError("Combine requires two valid input solids")
        if feature.Operation == "Add":
            result = first.fuse(second)
        elif feature.Operation == "Subtract":
            result = first.cut(second)
        else:
            result = first.common(second)
        result = result.removeSplitter()
        if len(result.Solids) != 1 or not result.isClosed() or not result.isValid():
            raise ValueError("The requested Combine does not produce one valid solid")
        if getattr(self, "_track_stock_corner", False):
            try:
                edge = stock_corner_edge(stock, result)
            except ValueError:
                # A topology edit may remove the dependent edge.
                pass
            else:
                # Replace the generated names only for this edge so the
                # native Fillet's LinkSub follows it through recomputes.
                names = {name: element for name, element in result.ElementMap.items() if element != edge}
                names[_STOCK_CORNER_ELEMENT] = edge
                result.ElementMap = names
        feature.Shape = result

    def dumps(self):
        return {"stock_corner": True} if getattr(self, "_track_stock_corner", False) else None

    def loads(self, state):
        self._track_stock_corner = isinstance(state, dict) and state.get("stock_corner") is True

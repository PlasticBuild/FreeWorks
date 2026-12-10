# SPDX-License-Identifier: LGPL-2.1-or-later
"""The FreeWorks sketch tools in Python, for stock FreeCAD: one place to start them from.

    from fwsketch import tool
    tool.start_line()               # Line (chains, tangent/normal arcs, click-drag, typed length)
    tool.start_centerline()         # Centerline (the Line tool, construction)
    tool.start_midpoint_line()      # Midpoint Line
    tool.start_rectangle()          # Corner Rectangle
    tool.start_center_rectangle()   # Center Rectangle
    tool.start_three_point_corner_rectangle(), tool.start_three_point_center_rectangle(),
    tool.start_parallelogram()
    tool.start_circle()             # Circle
    tool.start_perimeter_circle()   # Perimeter Circle
    tool.start_arc()                # Centerpoint Arc
    tool.start_three_point_arc()    # 3 Point Arc
    tool.start_tangent_arc()        # Tangent Arc
    tool.start_slot()               # Straight Slot
    tool.start_centerpoint_slot()   # Centerpoint Straight Slot
    tool.start_arc_slot()           # Centerpoint Arc Slot
    tool.start_three_point_arc_slot()  # 3 Point Arc Slot
    tool.start_polygon()            # Polygon (U/J sides; inscribed circle per PolygonInscribedCircle)
    tool.start_spline()             # Spline (through the clicked points; double-click or Esc ends)
    tool.start_style_spline()       # Style Spline (a Bezier shaped by its control polygon)
    tool.active()                   # the running tool, or None; .end() stops it
"""

from .toolbase import active, SketchTool  # noqa: F401
from .line import LineTool, MidpointLineTool, start_line, start_centerline, start_midpoint_line  # noqa: F401
from .rectangle import RectangleTool, start_rectangle, start_center_rectangle  # noqa: F401
from .rectangle import (start_three_point_corner_rectangle, start_three_point_center_rectangle,  # noqa: F401
                        start_parallelogram)
from .circle import CircleTool, start_circle, start_perimeter_circle  # noqa: F401
from .arc import ArcTool, TangentArcTool, start_arc, start_three_point_arc, start_tangent_arc  # noqa: F401
from .dimension import DimensionTool, start_dimension  # noqa: F401
from .slot import SlotTool, start_slot, start_centerpoint_slot  # noqa: F401
from .arcslot import ArcSlotTool, start_arc_slot, start_three_point_arc_slot  # noqa: F401
from .polygon import PolygonTool, start_polygon
from .point import PointTool, start_point  # noqa: F401
from .ellipse import EllipseTool, start_ellipse, start_partial_ellipse  # noqa: F401
from .trim import TrimTool, start_trim  # noqa: F401
from .extend import ExtendTool, start_extend  # noqa: F401
from .split import SplitTool, start_split  # noqa: F401
from .spline import SplineTool, start_spline  # noqa: F401
from .stylespline import StyleSplineTool, start_style_spline  # noqa: F401

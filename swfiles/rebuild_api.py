# Rebuild a SolidWorks part as a FreeCAD PartDesign tree from sw_tree_export.py output
# (the feature tree read through SolidWorks' own API), checked against the part's
# exact solid from the SolidWorks Import plugin.
#
# Run inside FreeCAD:  SWA_ARGS="TREE_JSON|REFERENCE_SHAPE|OUT_FCSTD|REPORT_JSON" freecadcmd rebuild_api.py

import json
import math
import re
import os
import sys

import FreeCAD as App
import Part
import Sketcher

try:
    from . import filletguard, kept_tolerances, named_fillet, rebuild as rb
    from .slot_bores import build_slot_bores, selected_slot_profile
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.environ.get("SWA_DIR", "."))
    import filletguard  # noqa: E402
    import kept_tolerances  # noqa: E402
    import named_fillet  # noqa: E402
    import rebuild as rb  # noqa: E402  (shared helpers: variants, mismatch, dress-ups)
    from slot_bores import build_slot_bores, selected_slot_profile

# occtfuzzy r1 (12-18): OpenCascade 8 (FreeCAD 26.3, OCCT 8.0.2) can return a wrong common() volume for two valid solids
# whose faces touch: middle-gear "inner gear boss" vs the stored solid gave 10281.06 mm3 (and 10683.82 the other way
# round) where OCCT 7.8.1 (FreeCAD 1.1.4), every fuzzy common (1e-5 .. 1e-2) and a point sample agree on 10886.54.
# The scores that pick each feature's variant came out wrong, so the tree took other ends (middle-gear 0.15 % on 1.1.4,
# imported body 22.8 % on 26.3). On OCCT 8 the scoring commons use the fuzzy boolean (COMMON_FUZZ, far below a model's
# size, far above OCCT's 1e-7); plain common again if the fuzzy one fails. OCCT 7: unchanged.
# Switch Mod/FreeWorks/SolidWorksFiles FuzzyCommonOcct8 (default on); env FW_FUZZY_COMMON=0/1 overrides.
COMMON_FUZZ = 1e-5
_FUZZY = [None]


def _occt_major():
    try:
        return int(str(Part.OCC_VERSION).split(".")[0])
    except Exception:
        return 0


def fuzzy_common_on():
    if _FUZZY[0] is None:
        env = os.environ.get("FW_FUZZY_COMMON")
        if env in ("0", "1"):
            _FUZZY[0] = env == "1"
        else:
            try:
                on = App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
                    "FuzzyCommonOcct8", True)
            except Exception:
                on = True
            _FUZZY[0] = bool(on) and _occt_major() >= 8
    return _FUZZY[0]


def common_shape(a, b):
    """a.common(b), fuzzy on OpenCascade 8 (see COMMON_FUZZ)."""
    if fuzzy_common_on():
        try:
            got = a.common([b], COMMON_FUZZ)
            if not got.isNull():
                return got
        except Exception:
            pass
    return a.common(b)


def slab_volume(shape, bb, a, b):
    """The volume of shape (bb: its bounding box) between the heights a and b. OpenCASCADE can return nothing, without an
    error, for a slab whose faces lie exactly in faces of the shape (AX-103B Boss-Extrude3: 0 of 17,498 mm3). What lies
    below and above is measured too, and all three must add up to the whole; ValueError when they don't."""
    ends = [bb.ZMin - 1, max(a, bb.ZMin - 1), min(b, bb.ZMax + 1), bb.ZMax + 1]
    parts = [common_shape(shape, Part.makeBox(bb.XLength + 2, bb.YLength + 2, high - low, V(bb.XMin - 1, bb.YMin - 1, low))).Volume
             if high - low > 1e-7 else 0.0 for low, high in zip(ends, ends[1:])]
    if abs(sum(parts) - shape.Volume) > 1e-3 * shape.Volume:
        raise ValueError("the slabs of a solid don't add up")
    return parts[1]


_VALID_SEEN = {}       # (hashCode, ShapeType) -> (the shape itself, kept alive so its TShape cannot be reused; its tolerances)
_VALID_CAP = 300


def _valid_forget():
    """Drop every remembered result (called when a repair changes shapes in place: vtrefine's tolerance guard)."""
    _VALID_SEEN.clear()


def _valid(shape):
    """shape.isValid(), remembered for shapes found valid (sgbudget: shaft gear's 78-tooth bodies cost 0.6 s per
    check and the same unchanged base features were checked again for every variant: 113 checks, 70 s).
    sgbudget r2 (review F1): a hashCode alone can be reused by a NEW shape once the old one is freed (444 of 3000
    fresh shapes on 26.3), so the memo keeps the shape itself alive (its TShape cannot be reused while held) and
    a hit must also be isSame() with the held shape. At most _VALID_CAP shapes are held, then the memo starts
    over. Only True is remembered. Cleared by _valid_forget() when the tolerance guard repairs shapes in place.
    validmemo r3 (merge point finding: hook 0.002 -> 3.753 % on 26.3 with the memo on): OpenCascade changes the
    tolerances of a shape IN PLACE (hook: the same TShape went from max tolerance 1e-4, valid, to 1e-7 or 4.9e-7,
    invalid), so a hit must also have the same min/mean/max tolerance as when it was found valid; with them, hook's
    180 wrong "valid" answers are 0. FW_VALID_MEMO=0 off (on by default again from validmemo r3)."""
    if os.environ.get("FW_VALID_MEMO", "1") == "0":
        return shape.isValid()
    try:
        key = (shape.hashCode(), shape.ShapeType)
        tols = (shape.getTolerance(0), shape.getTolerance(1), shape.getTolerance(2))
        held = _VALID_SEEN.get(key)
        if held is not None and held[1] == tols and held[0].isSame(shape):
            return True
    except Exception:
        return shape.isValid()
    ok = shape.isValid()
    if ok:
        if len(_VALID_SEEN) >= _VALID_CAP:
            _VALID_SEEN.clear()
        _VALID_SEEN[key] = (shape, tols)
    return ok


def common_volume(a, b):
    """abs(volume of a & b), fuzzy on OpenCascade 8."""
    return abs(common_shape(a, b).Volume)


V = App.Vector
TRANSFORMED = ("PartDesign::PolarPattern", "PartDesign::LinearPattern", "PartDesign::Mirrored",
               "PartDesign::MultiTransform", "PartDesign::Scaled")


# swConstraintType_e values (SolidWorks API help, checked on our install)
SW_RELATIONS = {   # swConstraintType_e
    4: "horizontal", 5: "vertical", 6: "tangent", 7: "parallel", 8: "perpendicular",
    9: "coincident", 10: "concentric", 11: "symmetric", 12: "midpoint", 13: "intersection",
    14: "same_length", 17: "fix", 25: "horizontal_points", 26: "vertical_points", 27: "colinear",
    28: "coradial", 42: "merge_points",
}


# Hole Wizard profile sketch dimensions (the hole's section, revolved), as SOLIDWORKS names them
_HOLE_PROFILE_DIMS = ("Thru Hole Depth", "Thru Hole Dia.", "C'Bore Depth", "C'Bore Dia.", "C'Sink Dia.",
                      "C'Sink Angle", "Drill Angle", "Tap Drill Depth", "Tap Drill Dia.", "Tap Depth", "Tap Dia.",
                      "Thread Depth", "Near Side C'Sink Dia.", "Near Side C'Sink Angle", "Far Side C'Sink Dia.",
                      "Far Side C'Sink Angle", "Under Head C'Sink Dia.", "Under Head C'Sink Angle")


def auto_fuzzy_pd_on():
    """Switch Mod/FreeWorks/SolidWorksFiles AutoFuzzyPartDesign (default on); env FW_AUTO_FUZZY_PD=0/1 overrides."""
    env = os.environ.get("FW_AUTO_FUZZY_PD")
    if env in ("0", "1"):
        return env == "1"
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "AutoFuzzyPartDesign", True)
    except Exception:
        return True


class _AutoFuzzyObserver:
    """Gives reader-made PartDesign features FuzzyTolerance -1 (automatic) when FreeCAD made them with 0."""

    def __init__(self, doc):
        self.doc = doc
        self.count = 0

    def slotCreatedObject(self, obj):
        try:
            if obj.Document is not self.doc or "FuzzyTolerance" not in obj.PropertiesList:
                return
            if obj.TypeId.startswith("PartDesign::") and float(obj.FuzzyTolerance) == 0.0:
                obj.FuzzyTolerance = -1.0
                self.count += 1
        except Exception:
            pass


def _points_stop(rebuilder):
    """pointstop r1: the point count over the stored solid's lattice runs one Python inside-test per point and
    did not look at the clock (SyringePart1 tree on 26.3: one feature's count ran 837 s past a 240 s part
    budget). Checked once per lattice slab; past the part budget the count stops and the boolean's own answer
    stands. So does a count that takes POINTS_WAIT seconds, and there is no other one for the part: AX-122A spent all
    its time in one, 250 s, to open as a plain body. Switch Mod/FreeWorks/SolidWorksFiles PointCountStopsAtBudget (FW_POINTS_STOP=0/1)."""
    env = os.environ.get("FW_POINTS_STOP")
    on = env == "1" if env in ("0", "1") else True
    if env not in ("0", "1"):
        try:
            on = App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
                "PointCountStopsAtBudget", True)
        except Exception:
            on = True
    if not on:
        return lambda: False
    import time
    until = time.monotonic() + rebuilder.POINTS_WAIT

    def stop():
        if time.monotonic() > until:
            rebuilder._points_late = True
        return rebuilder.__dict__.get("_points_late", False) or rebuilder.over_budget()
    return stop


def _full_round_on():
    """fullround r1 switch, read here so fullround.py is imported only when it is on (as fullround.enabled())."""
    env = os.environ.get("FW_FULL_ROUND")
    if env in ("0", "1"):
        return env == "1"
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "FullRoundFillet", False)
    except Exception:
        return False


def _syr_switch(env_name, param, default=True):
    """A Mod/FreeWorks/SolidWorksFiles switch (syringe1 speed-ups default on); env 0/1 wins."""
    env = os.environ.get(env_name)
    if env in ("0", "1"):
        return env == "1"
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(param, default)
    except Exception:
        return default


def _hole_profile_sketch(g):
    """True for a Hole Wizard's profile sketch (its dimensions are the hole's own: Thru Hole Depth...)."""
    names = [str(d.get("name", "")).split("@")[0] for d in (g.get("dimensions") or ()) if isinstance(d, dict)]
    return any(n in _HOLE_PROFILE_DIMS for n in names)


def _skip_hole_profile_points():
    """Setting Mod/FreeWorks/SolidWorksFiles HoleSkipProfilePoints (on by default since r135, after clean 113- and
    51-part runs): a hole's parent sketch that is its Hole Wizard profile gives no placement points. Off: every
    parent sketch's points count."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "HoleSkipProfilePoints", True)
    except Exception:
        return False


def _ease_no_sliver():
    """Setting Mod/FreeWorks/SolidWorksFiles FilletEaseNoSliver (on by default since r136, with the r2 fallback, after a
    clean 113-part run): an eased fillet radius is
    kept only when it leaves no edge shorter than the shape's tolerance, so later cuts on it work.
    Off: a valid shape is enough, as before."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "FilletEaseNoSliver", True)
    except Exception:
        return False


def _chamfer_per_edge_flip():
    """Setting Mod/FreeWorks/SolidWorksFiles ChamferPerEdgeFlip (on by default): a "Distance and Angle"
    chamfer on several edges whose edges want different flip directions is built as two chamfers, one for
    each direction (table Chamfer1: one flip is right for one dovetail edge and wrong for the other).
    Off: one chamfer with one flip for all its edges, as before (0.5.4 and earlier).
    On by default since the 26.3 census: knee and table rebuild exact with it, no chamfer part got worse."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "ChamferPerEdgeFlip", True)
    except Exception:
        return False


def _end_on_next(o, side=""):
    """Up To Next: up to all faces of the solid before it, so every part of the profile stops where it first meets
    that solid. FreeCAD's Up To First takes one face ahead for the whole profile, and goes past a hollow solid or
    finds none (pin Extrude2, over the ring's bore). The number of faces is kept on the feature: by it swstyle.upbody
    knows this end, and names the faces again whenever that solid is rebuilt."""
    base = o.BaseFeature
    if base is None or "UpToShape" + side not in o.PropertiesList:
        raise ValueError("no solid to end on")
    faces = tuple("Face%d" % (i + 1) for i in range(len(base.Shape.Faces)))
    o.addProperty("App::PropertyInteger", "FwUpToNext" + side, "Part Design", "Up To Next: the faces in Up To Shape",
                  0, False, True)
    setattr(o, "FwUpToNext" + side, len(faces))
    setattr(o, "Type" + side, "UpToShape")
    setattr(o, "UpToShape" + side, [(base, faces)])


def _is_a(piece, kind):
    """The face or edge is of this kind. One that FreeCAD does not wrap is of none: the point of a ball corner and an
    offset curve raise "undefined curve type"."""
    try:
        return isinstance(piece.Surface if piece.ShapeType == "Face" else piece.Curve, kind)
    except Exception:
        return False


def _file_end_walls_on():
    value = os.environ.get("FW_FILE_END_WALLS")
    if value is not None:
        return value != "0"
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "FileEndWhenWallsStand", True)
    except Exception:
        return True


def refine_tolerance_guard_on():
    """vtrefine r1 switch: Mod/FreeWorks/SolidWorksFiles RefineToleranceGuard (on by default); environment
    FW_REFINE_TOL_GUARD=0/1 wins over it. Off: no check, as before."""
    env = os.environ.get("FW_REFINE_TOL_GUARD")
    if env is not None:
        return env != "0"
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "RefineToleranceGuard", True)
    except Exception:
        return True


def _has_sliver(shape):
    """True when the shape has an edge shorter than its largest vertex tolerance."""
    try:
        tol = max((v.Tolerance for v in shape.Vertexes), default=0.0)
        return any(e.Length < tol for e in shape.Edges)
    except Exception:
        return False


def sketch_placement(to_model):
    r = to_model["rotation"]  # SolidWorks MathTransform rows: sketch x, y, z axes in model space
    u, v, n = V(*r[0:3]), V(*r[3:6]), V(*r[6:9])
    return App.Placement(V(*to_model["origin"]), App.Rotation(u, v, n, "ZXY"))


_SHARED_DEADLINE = [None]     # time.monotonic() value; set by tree_deadline() around a multi-part open
_SHARED_PARTS = {"total": None, "started": 0}   # parts tree_deadline() was told about, rebuilds started


class tree_deadline:
    """Context manager for callers that open many parts at once (an assembly): every feature-tree rebuild
    inside it stops (TreeTimeout -> imported body) once `seconds` have passed in total, so the whole open
    stays under the caller's limit. Nested uses keep the earlier deadline.

        with rebuild_api.tree_deadline(420, parts=11):
            open_native(...)

    Each part gets a share of the time left, so one slow part (a gear) cannot use up the time of the
    parts after it: at most ASM_PART_BUDGET (60 s) and at most the time left / the parts not started
    yet (`parts` = how many part files will be rebuilt; without it, half the time left).
    """

    def __init__(self, seconds, parts=None):
        self.seconds = float(seconds)
        self.parts = int(parts) if parts else None
        self.outer = None
        self.outer_parts = None

    def __enter__(self):
        import time
        self.outer = _SHARED_DEADLINE[0]
        self.outer_parts = dict(_SHARED_PARTS)
        mine = time.monotonic() + self.seconds
        _SHARED_DEADLINE[0] = mine if self.outer is None else min(self.outer, mine)
        if self.outer is None:
            _SHARED_PARTS.update(total=self.parts, started=0)
        return self

    def __exit__(self, *exc):
        _SHARED_DEADLINE[0] = self.outer
        _SHARED_PARTS.clear()
        _SHARED_PARTS.update(self.outer_parts)
        return False


class TreeTimeout(Exception):
    """The feature tree rebuild ran past its time budget: the part opens as an imported body instead."""


def _build_in_window(doc):
    """Makes the FreeCAD window ready for building a tree in this document. Returns the call that puts it back.

    1. A pattern or Mirror being tried stands past the Tip. In the window that is the place under the rollback bar, where
       nothing is rebuilt, so every one of them failed and the part opened as a plain body.
    2. FreeCAD draws the progress bar in its status bar again at every step of every cut. The thousands of trial cuts of
       a tree then took two to three times as long as without a window."""
    hold = sys.modules.get("swstyle.rollbackhold")
    building = getattr(hold, "building", set())
    first = doc.Name not in building
    building.add(doc.Name)
    still = []
    if App.GuiUp:
        try:
            import FreeCADGui as Gui
            from PySide import QtWidgets
            still = [bar for bar in Gui.getMainWindow().statusBar().findChildren(QtWidgets.QProgressBar) if bar.updatesEnabled()]
            for bar in still:
                bar.setUpdatesEnabled(False)
        except Exception:
            pass

    def back():
        if first:
            building.discard(doc.Name)
        for bar in still:
            try:
                bar.setUpdatesEnabled(True)
            except Exception:  # the window was closed
                pass
    return back


def _slow_faces(shape):
    """The shape has a face on which OCC can stay for ever when it meets one that is nearly the same."""
    return any(face.Surface.TypeId not in ("Part::GeomPlane", "Part::GeomCylinder") for face in shape.Faces)


class ApiRebuilder(rb.Rebuilder):
    # Time budgets (seconds). A part inside an assembly must not freeze FreeCAD (food_processor.sldasm
    # hung > 600 s in an extrude's variant search). Past FEATURE_BUDGET (90 s: 1.Piston Mirror1 needs more than 30 s to reach 0 %) a feature keeps the best variant
    # built so far; past TREE_BUDGET the rebuild stops and the part opens as an imported body.
    TREE_BUDGET = float(os.environ.get("FW_TREE_BUDGET", "240"))
    # with the window of import_wait open, where the person sees how far it is and can stop it, a tree may take longer
    WAIT_BUDGET = float(os.environ.get("FW_WAIT_BUDGET", "900"))
    FEATURE_BUDGET = float(os.environ.get("FW_FEATURE_BUDGET", "90"))
    # one variant slower than this (build + recompute + score) ends the search once something has built
    SLOW_VARIANT = float(os.environ.get("FW_SLOW_VARIANT", "30"))
    # inside tree_deadline (an assembly open): the most one part may use, so the gears cannot use up
    # the time of the washers and pins opened after them (food_processor r18: gears/base plate used
    # ~390 of 420 s, the 6 simple parts after them got 0 s and opened imported)
    ASM_PART_BUDGET = float(os.environ.get("FW_ASM_PART_BUDGET", "60"))
    # when the part will open as an imported body whatever comes (see tree_lost)
    LOST_SHARE = 0.20
    LOST_SECONDS = 20.0
    LOST_NEAR = 2.0

    def part_budget(self):
        """Seconds this part's rebuild may use: TREE_BUDGET alone, or inside tree_deadline its share of
        the time left. Fixed when run() starts."""
        b = self.__dict__.get("_part_budget")
        return self.TREE_BUDGET if b is None else b

    def _start_part_budget(self):
        import time
        budget = self.TREE_BUDGET
        shared = _SHARED_DEADLINE[0]
        if shared is not None:
            left = max(shared - time.monotonic(), 0.0)
            total, started = _SHARED_PARTS.get("total"), _SHARED_PARTS.get("started", 0)
            share = left / max(1, total - started) if total else left / 2.0
            budget = min(budget, self.ASM_PART_BUDGET, share)
            _SHARED_PARTS["started"] = started + 1
        elif self.__dict__.get("_wait") is not None:
            budget = max(budget, self.WAIT_BUDGET)
        self._part_budget = budget
        return budget

    def feature_budget(self):
        return min(self.FEATURE_BUDGET, max(self.part_budget() / 2.0, 10.0))

    def over_budget(self):
        import time
        now = time.monotonic()
        t0 = self.__dict__.setdefault("_tree_t0", now)
        shared = _SHARED_DEADLINE[0]
        wait = self.__dict__.get("_wait")
        if wait is not None and wait.look():
            return True
        if self.__dict__.get("_stop_invalid"):
            return True   # vtrefine r2: see _note_validity
        return now - t0 > self.part_budget() or (shared is not None and now > shared)

    # ---- one boolean per variant (food_processor gears: each common() against the stored solid takes
    # seconds). mismatch() and choice_score() used to run their own common() on the same shape.
    def _common(self, shape):
        """Volume of shape & stored solid. Only the last shape is remembered (mismatch and choice_score are
        asked about the same shape back to back); the key holds the volume and bounding box too, since a
        dropped variant's memory can be reused by the next one (a flipped pad has the same volume)."""
        try:
            bb = shape.BoundBox
            key = (shape.hashCode(), round(abs(shape.Volume), 9),
                   tuple(round(x, 7) for x in (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)),
                   len(shape.Faces))
        except Exception:
            return self._checked_common(shape)
        known = self._same_shape_common(shape)
        if known is None and self._lines_first():
            known = self._lined_far(shape)
        if known is not None:
            return known
        hint = self.__dict__.get("_local_hint")
        if hint is not None:
            import time as _time
            t_local = _time.monotonic()
            self._local_miss_t = 0.0
            local = self._local_common(shape, hint)
            t_local = _time.monotonic() - t_local - self.__dict__.get("_local_miss_t", 0.0)
            if self.__dict__.get("_local_ok") is None:
                # r91: the first local score of a search is checked with the full boolean; off for the rest
                # of the search when they differ (or the local one could not be measured)
                t_full = _time.monotonic()
                full = self._checked_common(shape)
                t_full = _time.monotonic() - t_full
                self._local_ok = local is not None and abs(full - local) <= 1e-4 * max(1.0, self.ref_vol)
                if (self._local_ok and t_local > t_full
                        and os.environ.get("FW_LOCAL_WHEN_FASTER", "1") != "0"):
                    # ribspeed r1: off too when the box pieces took longer than the full boolean (gear- caddy
                    # "thin rib": its box spans most of the part; 4.5 s per variant local, 0.8 s full)
                    self._local_ok = False
                    self._local_slow = self.__dict__.get("_local_slow", 0) + 1
                    self._local_slow_now = True
                if not self._local_ok:
                    self.note_local_off = getattr(self, "note_local_off", 0) + 1
                self._common_last = (key, full)
                return full
            if local is not None:
                self._common_last = (key, local)
                return local
        if not self.__dict__.get("_common_on"):
            # only inside one variant's scoring (try_variants): mirror variants of a symmetric part can
            # share volume, box and face count, and a dropped variant's memory is reused, so a cache
            # across variants gave 1.Piston Mirror1 wrong scores in r16/r17
            return self._checked_common(shape)
        last = self.__dict__.get("_common_last")
        if last is not None and last[0] == key:
            return last[1]
        value = self._checked_common(shape)
        self._common_last = (key, value)
        return value

    LOCAL_TYPES = ("PartDesign::Pad", "PartDesign::Pocket", "PartDesign::Revolution", "PartDesign::Groove",
                   "PartDesign::Hole", "PartDesign::AdditivePipe", "PartDesign::SubtractivePipe",
                   "PartDesign::AdditiveLoft", "PartDesign::SubtractiveLoft")

    def _local_hint_for(self, obj):
        """r90: a variant of a Pad, Pocket, Revolution ... changes its base only inside its own tool's box, so its
        common with the stored solid is measured there (as r85 does for trial fillets). Pin Extrude2: 28 variants,
        93 s of full booleans. None when the feature is of another kind, the box is over half the stored box, or
        FW_LOCAL_VARIANTS=0."""
        if os.environ.get("FW_LOCAL_VARIANTS", "1") == "0" or getattr(self, "ref", None) is None:
            return None
        try:
            if getattr(obj, "TypeId", "") not in self.LOCAL_TYPES:
                return None
            base = getattr(obj, "BaseFeature", None)
            tool = getattr(obj, "AddSubShape", None)
            if base is None or tool is None or tool.isNull() or base.Shape.isNull():
                return None
            if self.__dict__.get("_local_ok") is False:
                return None
            grow = max(1e-3, 1e-6 * self.scale)
            rb = self.ref.BoundBox
            boxes = []
            # r98: every placement the tool's box may be in is a candidate; the volume test in _local_common picks
            # the one that holds the change (pin Extrude2 on r95: "local variant score not used" on every variant,
            # 133 s of full booleans, so the holes ran out of time)
            grow0 = grow
            for bb in self._tool_boxes(obj, tool, base.Shape):
                grow = grow0
                if _occt_major() >= 8 and _syr_switch("FW_LOCAL_BOX_MARGIN", "LocalBoxMargin"):
                    # syringe1 (reviewer): 1 um off a round tool, the box sides nearly touch its cylinder and the
                    # stored solid's: OCCT 8 took minutes per piece common (box 5 % of the tool's size bigger: 16 s).
                    # OCCT 8 only, and per box (review C1: on OCCT 7 the margin moved piston male / pin)
                    grow = max(grow0, 0.05 * max(bb.XLength, bb.YLength, bb.ZLength))
                dx, dy, dz = (bb.XLength + 2 * grow, bb.YLength + 2 * grow, bb.ZLength + 2 * grow)
                if dx * dy * dz > 0.5 * max(1e-9, rb.XLength * rb.YLength * rb.ZLength):
                    continue
                boxes.append(Part.makeBox(dx, dy, dz, V(bb.XMin - grow, bb.YMin - grow, bb.ZMin - grow)))
            if not boxes:
                return None
            box = boxes[0] if len(boxes) == 1 else boxes
            base_shape = base.Shape
            saved, self._local_hint = self.__dict__.get("_local_hint"), None
            try:
                base_common = self._common(base_shape)
            finally:
                self._local_hint = saved
            return (base_shape, base_common, box)
        except Exception:
            return None

    def _tool_box(self, obj, tool, base_shape):
        """r91: the box of the variant's tool in body coordinates, or None. Pin Extrude2 on r90: every variant
        scored about the same, so the 1 mm one won (85 %): the tool's box did not hold the change. The box (or
        the tool moved by the feature's placement) must, with the base's box, hold the new shape's box."""
        try:
            sb = obj.Shape.BoundBox
            b0 = base_shape.BoundBox
        except Exception:
            return None
        grow = max(1e-3, 1e-6 * float(getattr(self, "scale", 1.0) or 1.0))

        def holds(tb):
            return (min(tb.XMin, b0.XMin) - grow <= sb.XMin and sb.XMax <= max(tb.XMax, b0.XMax) + grow
                    and min(tb.YMin, b0.YMin) - grow <= sb.YMin and sb.YMax <= max(tb.YMax, b0.YMax) + grow
                    and min(tb.ZMin, b0.ZMin) - grow <= sb.ZMin and sb.ZMax <= max(tb.ZMax, b0.ZMax) + grow)
        cands = [tool.BoundBox]
        try:
            moved = tool.copy()
            moved.Placement = obj.Placement.multiply(tool.Placement)
            cands.append(moved.BoundBox)
        except Exception:
            pass
        for tb in cands:
            if holds(tb):
                return tb
        return None

    def _tool_boxes(self, obj, tool, base_shape):
        """r98: the tool's box as stored, moved by the feature's placement, by the feature's placement alone and
        by its inverse; those that pass _tool_box's bound-box test first. Distinct boxes only."""
        out, rest = [], []
        try:
            sb = obj.Shape.BoundBox
            b0 = base_shape.BoundBox
        except Exception:
            return []
        grow = max(1e-3, 1e-6 * float(getattr(self, "scale", 1.0) or 1.0))

        def holds(tb):
            return (min(tb.XMin, b0.XMin) - grow <= sb.XMin and sb.XMax <= max(tb.XMax, b0.XMax) + grow
                    and min(tb.YMin, b0.YMin) - grow <= sb.YMin and sb.YMax <= max(tb.YMax, b0.YMax) + grow
                    and min(tb.ZMin, b0.ZMin) - grow <= sb.ZMin and sb.ZMax <= max(tb.ZMax, b0.ZMax) + grow)
        cands = [tool.BoundBox]
        for how in ("obj*tool", "obj", "inv*tool"):
            try:
                moved = tool.copy()
                pl = obj.Placement
                if how == "obj*tool":
                    moved.Placement = pl.multiply(tool.Placement)
                elif how == "obj":
                    moved.Placement = pl
                else:
                    moved.Placement = pl.inverse().multiply(tool.Placement)
                cands.append(moved.BoundBox)
            except Exception:
                pass
        seen = []
        for tb in cands:
            key = tuple(round(getattr(tb, k), 6) for k in ("XMin", "YMin", "ZMin", "XMax", "YMax", "ZMax"))
            if key in seen:
                continue
            seen.append(key)
            (out if holds(tb) else rest).append(tb)
        return out + rest

    def _local_common(self, shape, hint):
        """common(shape) = common(base) - common(base in box) + common(shape in box); None if it cannot be measured
        or comes out of range. r98: several candidate boxes: the first that holds the whole change is used (the
        one that worked last in this search is tried first)."""
        base_shape, base_common, box = hint
        if not isinstance(box, list):
            return self._local_common_box(shape, base_shape, base_common, box)
        pref = self.__dict__.get("_local_box_k", 0)
        order = ([pref] if pref < len(box) else []) + [k for k in range(len(box)) if k != pref]
        missed = self.__dict__.get("_local_missed", 0)
        for k in order:
            got = self._local_common_box(shape, base_shape, base_common, box[k])
            if got is not None:
                self._local_box_k = k
                self._local_missed = missed
                return got
        self._local_missed = missed + 1
        return None

    def _piece_common(self, a, b):
        """r105: common volume of two box pieces, also asked with a moved 1 um off every face (as _nudged_common),
        and the larger kept. Where a variant's faces lie on the stored solid's faces OpenCascade's common can lose
        a whole piece (piston male Boss-Extrude2, 692.5 and 699.611 long: the R25 rod on the stored rod, common
        512472 = the base's alone, scored as 67 % extra; full boolean 1872192). FW_PIECE_NUDGE=0: raw only."""
        # syringe1 (reviewer): a sliver piece (a loft's end face lying on the box side, 0.02 mm3) took 83 s per
        # common on OCCT 8 (x3 with the nudges). Its common is at most its own volume, far under the scoring tolerance.
        tiny = 1e-5 * max(1.0, getattr(self, "ref_vol", 1.0))
        if _syr_switch("FW_SLIVER_PIECE", "SliverPieceSkip") and min(abs(a.Volume), abs(b.Volume)) <= tiny:
            self._sliver_pieces = self.__dict__.get("_sliver_pieces", 0) + 1
            return 0.0
        raw = self._occ_common(a, b)
        if os.environ.get("FW_PIECE_NUDGE", "1") == "0":
            return raw
        if os.environ.get("FW_NUDGE_SKIP_FULL", "1") != "0":
            # ribspeed r1: the nudges only raise the common and the result is capped at the smaller piece, so a
            # common that already reaches it is the answer (2 fuzzy commons saved, same value)
            least = min(abs(a.Volume), abs(b.Volume))
            if raw >= least:
                self._nudge_skips = self.__dict__.get("_nudge_skips", 0) + 1
                return least
        best = raw
        try:
            for sign in (1.0, -1.0):
                moved = a.copy()
                d = self.NUDGE * sign
                moved.translate(V(d, 0.7 * d, 0.4 * d))
                best = max(best, self._occ_common(moved, b))
            least = min(abs(a.Volume), abs(b.Volume))
            return min(best, least)
        except Exception:
            return raw

    def _local_common_box(self, shape, base_shape, base_common, box):
        try:
            # ribspeed r1: the stored solid's and the base's pieces in the box, and the base piece's common, are
            # the same for every variant of one search (gear- caddy "thin rib": 9 commons per variant, 5 of them
            # repeats; 93 s for 17 variants). Kept per search (try_variants clears it), keyed on the base and box.
            cache = self.__dict__.get("_local_piece_cache") if os.environ.get("FW_LOCAL_PIECE_CACHE", "1") != "0" else None
            key = None
            if cache is not None:
                bb = box.BoundBox
                key = (base_shape.hashCode(), round(abs(base_shape.Volume), 9),
                       tuple(round(x, 7) for x in (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)))
            hit = cache.get(key) if key is not None else None
            if hit is not None:
                ref_in, base_in = hit[0], hit[1]
                self._local_cache_hits = self.__dict__.get("_local_cache_hits", 0) + 1
            else:
                import time as _time
                t_miss = _time.monotonic()
                ref_in, base_in = self.ref.common(box), base_shape.common(box)
                t_miss = _time.monotonic() - t_miss
            new_in = shape.common(box)
            # r92: the whole change must lie in the box. A Pad, Pocket, Revolution ... only adds or only removes,
            # so that holds exactly when the volume changed inside the box is the volume changed in all (pin
            # Extrude2 on r91: still 1.0 long, the box passed the bound-box test but missed the change)
            tol = (1e-5 * max(1.0, abs(base_shape.Volume), abs(shape.Volume))
                   + 1e-3 * abs(abs(shape.Volume) - abs(base_shape.Volume)))
            if abs((abs(new_in.Volume) - abs(base_in.Volume)) - (abs(shape.Volume) - abs(base_shape.Volume))) > tol:
                self._local_missed = self.__dict__.get("_local_missed", 0) + 1
                return None
            if hit is not None:
                c_base = hit[2]
            else:
                t_c = _time.monotonic()
                c_base = self._piece_common(base_in, ref_in)
                if key is not None:
                    cache[key] = (ref_in, base_in, c_base)
                    # the once-per-search pieces don't count when local and full scoring are timed (_common)
                    self._local_miss_t = self.__dict__.get("_local_miss_t", 0.0) + t_miss + (_time.monotonic() - t_c)
            c_new = self._piece_common(new_in, ref_in)
            common = base_common - c_base + c_new
            least = min(abs(shape.Volume), self.ref_vol)
            if common < -1e-6 * max(1.0, self.ref_vol) or common > least + 5e-3 * max(1.0, self.ref_vol):
                return None
            self._booleans_local = self.__dict__.get("_booleans_local", 0) + 1
            return min(max(common, 0.0), least)
        except Exception:
            return None

    SAME_SHAPE_MEMO = 6

    def _same_shape_common(self, shape):
        """r56: the common volume already measured for this very shape (isSame: the same OpenCascade shape,
        not a look-alike). Most features first ask how far the tip is from the stored solid ("before"); the
        tip is the shape the last feature was scored on, so that boolean was paid twice (base plate, gear-
        caddy: seconds each on the PC)."""
        for s_, value in self.__dict__.get("_same_memo", ()):
            try:
                if shape.isSame(s_):
                    self._booleans_saved = self.__dict__.get("_booleans_saved", 0) + 1
                    return value
            except Exception:
                return None
        return None

    def _remember_common(self, shape, value):
        memo = self.__dict__.setdefault("_same_memo", [])
        memo.insert(0, (shape, value))
        del memo[self.SAME_SHAPE_MEMO:]

    def _checked_common(self, shape):
        """abs(common volume), checked: a common a little larger than either solid is boolean noise where
        faces coincide (SyringePart1 Boss-Extrude3: common 1412.69 mm3 of solids of 1410.71 and 1414.41 mm3).
        Up to 0.5 % of the stored solid it is read as the smaller solid; more than that stays as it is
        (mismatch and choice_score then refuse the shape). The cuts are not used instead: on these shapes
        OpenCascade's cut can run for minutes."""
        self._booleans = self.__dict__.get("_booleans", 0) + 1
        if self._torn(shape):
            lined = self._lined_common(shape)
            self._remember_common(shape, lined or 0.0)
            return lined or 0.0
        if self._lines_first():
            lined = self._lined_far(shape)
            if lined is None and self._is_stored(shape):
                lined = min(abs(shape.Volume), self.ref_vol)
                self._remember_common(shape, lined)
            if lined is not None:
                return lined
        if self.__dict__.get("_coarse_fuzz", 0) >= self.COARSE_FIRST_AFTER:
            # sgcommon r1: the stored solid has already given a wrong 0 that the coarse pair corrected this many
            # times (shaft gear: every later feature's booleans, about 3 s each), so the coarse common is asked first
            # (one common, the pair when that one is out of bounds); when not believed, the usual path follows
            first = self._coarse_fuzz_common(shape, single=True)
            if first is not None:
                self._remember_common(shape, first)
                return first
        common = self._occ_common(shape, self.ref)
        if (common <= 1e-9 * max(1.0, self.ref_vol) or self._near_zero_common(shape, common)) \
                and not self._thin_box_overlap(shape):
            self._empty = self.__dict__.get("_empty", 0) + 1
            if self.__dict__.get("_slow_common") and self._lines_first() and self._lined_common(shape) is None:
                # neither way can measure it, and all that follows asks OCC again: 150 s for one trial round of pipe
                # conector. A shape like that is mostly broken; it counts as sharing nothing
                self._remember_common(shape, common)
                return common
            again = min(abs(shape.Volume), self.ref_vol) if self._is_stored(shape) else self._lined_common(shape)
            if again is None:
                again = self._coarse_fuzz_common(shape)
            common = max(common, again if again is not None else self._nudged_common(shape, common))
        else:
            self._empty = 0
            common = self._believed(shape, common)
        least = min(abs(shape.Volume), self.ref_vol)
        if least < common <= least + 5e-3 * max(1.0, self.ref_vol):
            common = least
        self._remember_common(shape, common)
        return common

    TORN = 0.1                # mm; the corners of a good fillet have up to 0.02

    def _torn(self, shape):
        """True when a corner of the shape is only held together by a wide tolerance: OCC has bridged a tear there and calls it valid. Its
        common volume with the stored solid can then take minutes and more (AX 116 A Fillet1), so it is never asked for."""
        return max((vertex.Tolerance for vertex in shape.Vertexes), default=0.0) > self.TORN

    LINED_AGREE = 3e-3        # share of the stored solid that OCC's common may be away from the one along lines
    AGREED_PER_FEATURE = 4

    def _believed(self, shape, common):
        """OCC's common, or the one along lines where the two are further apart than LINED_AGREE. OCC can answer with a
        wrong volume and no error where faces coincide: the whole solid (AX-103B, every trial of its fillets), or
        anything else (pipe conector: 6.8 % off for 26.0 %, so its mirrored boss and its hole looked wrong).
        Checked until OCC was right AGREED_PER_FEATURE times in one feature; an answer of a whole solid always is."""
        least = min(abs(shape.Volume), self.ref_vol)
        held = self.__dict__.get("_occ_agreed")
        if not held or held[0] != len(self.log):
            held = self._occ_agreed = [len(self.log), 0]
        if held[1] >= self.AGREED_PER_FEATURE and abs(common - least) > 1e-5 * least:
            return common
        lined = self._lined_common(shape)
        if lined is None or abs(lined - common) <= self.LINED_AGREE * self.ref_vol:
            held[1] += 1
            return common
        if not self.__dict__.get("_occ_wrong"):
            self._occ_wrong = True
            self.note("part", "overlap measured along lines", kind="search", common=round(lined, 3),
                      opencascade=round(common, 3))
        return lined

    EMPTY_IN_A_ROW = 3
    SLOW_COMMON = 4.0
    LINED_NEAR = 0.025        # more than part.DETAIL_TOLERANCE, so OCC has the last word on a tree close to that limit

    def _lined_common(self, shape, finer=1):
        """The common volume with the stored solid measured along 40000 lines (overlap.py), to about 0.05 %, in about a
        second. For the solids whose common OCC gives as 0: asking it again with other tolerances and counting points
        took 70 to 90 % of the time of the slowest parts, up to a minute each time. None: the old ways decide."""
        from . import overlap
        try:
            if not shape.BoundBox.intersect(self.ref.BoundBox):
                return None
            return overlap.common(shape, self.ref, self.__dict__.setdefault("_ref_mesh_%d" % finer, []), finer,
                                  self.__dict__.get("_threaded", 0.0))
        except Exception:
            return None

    def _is_stored(self, shape):
        """True when the shape is the stored solid: points inside every face of each lie on the other. A finished part is
        where OCC does worst: on AX132 C one common took 134 s, came out wrong, and the right fillet was thrown away."""
        from . import overlap
        try:
            return overlap.same(shape, self.ref)
        except Exception:
            return False

    def final_mismatch(self, shape):
        """mismatch of the finished solid. One that was measured along lines and lies within 0.15 % of a limit of part.py
        is measured again along four times as many, on finer meshes (AX-103A: 2.008 % off, and 1.99 % in truth). Not
        for the trials before: two of them can only be compared when both are measured alike."""
        import time
        from .part import DETAIL_TOLERANCE, TOLERANCE
        err = self.mismatch(shape)
        if shape is None or not self.ref_vol:
            return err
        if min(abs(err / self.ref_vol - limit) for limit in (TOLERANCE, DETAIL_TOLERANCE)) > 0.0015:
            return err
        start = time.monotonic()
        if self._lined_err(shape) != err or time.monotonic() - start > 3.0:
            return err              # OCC measured it, or the finer meshes take a minute and more (AX-149B)
        finer = self._lined_err(shape, 4)
        return err if finer is None else finer

    def _lined_err(self, shape, finer=1):
        """mismatch of the shape measured along lines, or None."""
        common = self._lined_common(shape, finer)
        if common is None:
            return None
        return max(0.0, abs(shape.Volume) + self.ref_vol - 2 * min(common, abs(shape.Volume), self.ref_vol))

    def _measured_alike(self, shape, err, base, before):
        """(err, before), the mismatch of the shape and of its base, both along lines when OCC could measure the base
        only. The two ways differ by up to 0.09 %, more than a small fillet changes (AX-149B Fillet4: 0.279 % by OCC
        without it, 0.375 % along lines with it, and 0.367 % along lines without it)."""
        if base is None or not before < err < before + 3e-3 * self.ref_vol or self._lined_err(shape) != err:
            return err, before
        lined = self._lined_err(base)
        return err, (before if lined is None else lined)

    def _occ_common(self, a, b):
        """common_volume(a, b); one that takes SLOW_COMMON seconds is remembered for _lines_first."""
        import time
        if b is self.ref and (self.__dict__.get("_common_hangs") or self.__dict__.get("_named_round") and self._free_form(a)):
            # a Fillet on edges that the file names: OCC doesn't come back from some of them (CrutchPart4 Fillet4)
            common = None if self.__dict__.get("_common_hangs") else self._common_in_time(a)
            if common is None:
                self._common_hangs = True
                common = self._lined_common(a)
            if common is not None:
                return common
        start = time.monotonic()
        common = common_volume(a, b)
        if time.monotonic() - start > self.SLOW_COMMON:
            self._slow_common = True
        return common

    @staticmethod
    def _free_form(shape):
        return any(type(face.Surface).__name__ == "BSplineSurface" for face in shape.Faces)

    COMMON_WAIT = 20.0

    def _common_in_time(self, shape):
        """The volume this shape has in common with the stored solid, by OCC in a process of its own, or None when that
        takes too long. With 51 rounds of 1 mm on model mania 2006 it had not come back after four minutes."""
        from . import cut_in_time
        try:
            both = cut_in_time.common(shape, self.ref, self.COMMON_WAIT, COMMON_FUZZ if fuzzy_common_on() else None)
        except Exception:
            both = None
        return None if both is None else abs(both.Volume)

    def _lines_first(self):
        """True when OCC is not the first to be asked for a common volume with the stored solid: its last
        EMPTY_IN_A_ROW answers were 0, or one took SLOW_COMMON seconds (the parts that run out of time spend 10 to
        30 s on each)."""
        return self.__dict__.get("_empty", 0) >= self.EMPTY_IN_A_ROW or self.__dict__.get("_slow_common", False) \
            or self.__dict__.get("_occ_wrong", False)

    def _lined_far(self, shape):
        """_lined_common of a shape that is more than LINED_NEAR away from the stored solid, else None: closer than
        that OCC decides, because whether a chamfer fits can depend on 0.01 %. Not while a boss, a cut or another
        feature of the main shape is built, or a fillet on edges that the file names (_lines_do): its variants are
        measured along the same lines, so what they have in common counts alike for each, and OCC takes 10 s for every
        one (Model mania 2003 ran out of time)."""
        main = self.__dict__.get("_lines_do", False) or self.__dict__.get("_threaded", 0.0)
        if main:
            for held, lined in self.__dict__.get("_near_memo", ()):
                if held.isSame(shape):
                    return lined
        else:
            near = self.__dict__.get("_lined_near")
            if near is not None and near.isSame(shape):
                return None
        lined = self._lined_common(shape)
        if lined is not None and abs(shape.Volume) + self.ref_vol - 2 * lined > self.LINED_NEAR * self.ref_vol:
            self._remember_common(shape, lined)
            return lined
        if main and lined is not None:
            # kept apart from _remember_common: a fillet after it compares with what OCC says of this shape
            self._near_memo = [(shape, lined)] + self.__dict__.get("_near_memo", [])[:self.SAME_SHAPE_MEMO - 1]
            return lined
        self._lined_near = shape
        return None

    THIN_OVERLAP = 0.03
    COARSE_FUZZ = (1e-4, 1e-3)   # mm
    COARSE_FIRST_AFTER = 2

    def _coarse_fuzz_common(self, shape, single=False):
        """sgcommon r1: a common of (nearly) 0 although the boxes overlap, asked again with two coarser fuzzy
        tolerances; believed when both give a common of at least 1e-4 of the smaller solid, no larger than it
        (0.5 % slack) and within 1e-3 of it of each other. shaft gear "tooth copies" (78 teeth on a disc,
        faces coincide with the stored solid's): plain and 1e-5 fuzzy commons 0 on FreeCAD 1.1.4 and 26.3,
        1e-4 and 1e-3 both 15278 mm3 (= the shape minus its cut with the stored solid), about 3 s each; the
        nudge and point count after a 0 took 238 s and the tree ran out of time. None: not believed, the
        nudge runs as before. Switch Mod/FreeWorks/SolidWorksFiles CoarseFuzzCommon (default on); env
        FW_COARSE_FUZZ=0/1."""
        env = os.environ.get("FW_COARSE_FUZZ")
        if env == "0":
            return None
        if env != "1":
            try:
                if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
                        "CoarseFuzzCommon", True):
                    return None
            except Exception:
                pass
        try:
            least = min(abs(shape.Volume), self.ref_vol)
            if least <= 1e-9:
                return None
            got = []
            # sgbudget r1: once the pair has agreed COARSE_FIRST_AFTER times on this stored solid, the first ask is
            # the 1e-4 common alone (same bounds); the pair still decides when it is out of bounds (each common on
            # shaft gear's 78-tooth bodies: about 5 s, 17 pair asks = 179 s)
            if single:
                fuzz = self.COARSE_FUZZ[0]
                self._booleans = self.__dict__.get("_booleans", 0) + 1
                r = shape.common([self.ref], fuzz)
                v = 0.0 if r.isNull() else abs(r.Volume)
                if 1e-4 * least <= v <= 1.005 * least:
                    self._coarse_fuzz = self.__dict__.get("_coarse_fuzz", 0) + 1
                    return min(v, least)
            for fuzz in self.COARSE_FUZZ:
                self._booleans = self.__dict__.get("_booleans", 0) + 1
                r = shape.common([self.ref], fuzz)
                v = 0.0 if r.isNull() else abs(r.Volume)
                if v < 1e-4 * least or v > 1.005 * least:
                    return None
                got.append(v)
            if abs(got[0] - got[1]) > 1e-3 * least:
                return None
            self._coarse_fuzz = self.__dict__.get("_coarse_fuzz", 0) + 1
            if self._coarse_fuzz == 1:
                self.note("part", "overlap measured with coarser tolerance",
                          kind="search", fuzz=list(self.COARSE_FUZZ), common=round(got[0], 3))
            return min(got[0], least)
        except Exception:
            return None

    def _thin_box_overlap(self, shape):
        """zerotrust r1: a common of 0 is believed when the two bounding boxes overlap by less than 3 % of the
        smaller solid: the true common can be no larger, so a nudge or point count cannot change the choice.
        ValveTransparentPart2 Boss-Extrude1: the reversed variant only touches the stored solid's box in a
        0.185 mm slab, and the point count spent 187 s of the 240 s budget on it (part then 98 % off).
        Switch Mod/FreeWorks/SolidWorksFiles ZeroCommonThinOverlap (default on); env FW_ZERO_THIN=0/1."""
        env = os.environ.get("FW_ZERO_THIN")
        if env == "0":
            return False
        if env != "1":
            try:
                if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
                        "ZeroCommonThinOverlap", True):
                    return False
            except Exception:
                pass
        try:
            a, b = shape.BoundBox, self.ref.BoundBox
            dx = min(a.XMax, b.XMax) - max(a.XMin, b.XMin)
            dy = min(a.YMax, b.YMax) - max(a.YMin, b.YMin)
            dz = min(a.ZMax, b.ZMax) - max(a.ZMin, b.ZMin)
            if dx <= 0 or dy <= 0 or dz <= 0:
                return True
            least = min(abs(shape.Volume), self.ref_vol)
            if dx * dy * dz < self.THIN_OVERLAP * least:
                self._thin_zero = self.__dict__.get("_thin_zero", 0) + 1
                return True
        except Exception:
            pass
        return False

    NUDGE = 1e-3  # mm: far above OpenCascade's 1e-7 tolerance, far below a model's size

    def _nudged_common(self, shape, common):
        """r63: a common of 0 although the two solids overlap. saddle.sldprt: Extrude1's 304.8 mm block shares
        its x/z = +-152.4 and y = 0 faces with the stored solid, and OpenCascade's common (fuzzy too) comes
        out 0 mm3, so every variant scored as far off as nothing at all: Extrude2 took the wrong direction
        and Loft1 added nothing. Asked again with the shape moved 1 um off every coincident face; that
        changes the common by at most area x 1 um. Only when the boxes overlap, so one more boolean on the
        rare zero."""
        try:
            sv = abs(shape.Volume)
            if sv <= 1e-9 or not shape.BoundBox.intersect(self.ref.BoundBox):
                return common
            for sign in (1.0, -1.0):
                moved = shape.copy()
                d = self.NUDGE * sign
                moved.translate(V(d, 0.7 * d, 0.4 * d))
                self._booleans = self.__dict__.get("_booleans", 0) + 1
                again = common_volume(moved, self.ref)
                if again > 1e-6 * min(sv, self.ref_vol):
                    self._nudged = self.__dict__.get("_nudged", 0) + 1
                    return self._checked_by_points(shape, again)
            wide = self._wide_nudged_common(shape, sv)
            if wide is not None:
                return wide
            return self._checked_by_points(shape, common)
        except Exception:
            pass
        return common

    NUDGE_WIDE = 0.05  # mm

    def _near_zero_common(self, shape, common):
        """g2-F16: a common under 1e-4 of the smaller solid where the two boxes overlap by more than half of
        it is a failed boolean too (saddle Loft1 from the top face: 12.6 mm3 of 4.98e6, where the loft holds
        the whole stored solid). FW_NUDGE_WIDE=0 off."""
        if os.environ.get("FW_NUDGE_WIDE", "1") == "0" or common <= 0:
            return False
        try:
            least = min(abs(shape.Volume), self.ref_vol)
            if common >= 1e-4 * least:
                return False
            a, b = shape.BoundBox, self.ref.BoundBox
            dx = min(a.XMax, b.XMax) - max(a.XMin, b.XMin)
            dy = min(a.YMax, b.YMax) - max(a.YMin, b.YMin)
            dz = min(a.ZMax, b.ZMax) - max(a.ZMin, b.ZMin)
            return dx > 0 and dy > 0 and dz > 0 and dx * dy * dz > 0.5 * least
        except Exception:
            return False

    def _wide_nudged_common(self, shape, sv):
        """g2-F16: the 1 um nudge left the common at 0 too. saddle Loft1 from Extrude1's top face (the
        right start, exact by itself) scored common 0 raw, fuzzy (1e-2) and nudged 1 um both ways, so the
        loft from the bottom face won (48.97 % after Loft1, 8 % at the end). Moved 0.05 mm both ways the
        common comes out right; the mean of the two cancels the move to first order. Used only when both
        moves give a common and they agree within 2 % of the shape. None: not measured.
        FW_NUDGE_WIDE=0 off."""
        if os.environ.get("FW_NUDGE_WIDE", "1") == "0":
            return None
        got = []
        for sign in (1.0, -1.0):
            moved = shape.copy()
            d = self.NUDGE_WIDE * sign
            moved.translate(V(d, 0.7 * d, 0.4 * d))
            self._booleans = self.__dict__.get("_booleans", 0) + 1
            v = common_volume(moved, self.ref)
            if v <= 1e-6 * min(sv, self.ref_vol) or v > min(sv, self.ref_vol) * 1.005:
                return None
            got.append(v)
        if abs(got[0] - got[1]) > 0.02 * sv:
            return None
        self._nudged_wide = self.__dict__.get("_nudged_wide", 0) + 1
        return min(sum(got) / 2.0, sv, self.ref_vol)

    SAMPLE_CELLS = 40       # lattice cells along the stored solid's longest side
    SAMPLE_POINTS = 6000    # at most this many lattice points in the stored solid's box (inside tests cost ~1 ms)
    SAMPLE_GAP = 0.03       # of the shape's volume: a nudged common further off than this is not used

    def _inside_cache(self):
        """Inside answers of the stored solid on the lattice, for the stored solid now in use (a staged
        reference before a Move/Copy Body is another solid)."""
        held = self.__dict__.get("_ref_inside")
        if not held or held[0] is not self.ref:
            held = self._ref_inside = (self.ref, {})
        return held[1]

    POINTS_WAIT = 30.0      # seconds that one count may take
    POINTS_TRUST = 0.15  # the lattice must count the stored solid's own volume within this share
    # r135: off by default (FW_POINTS_MESH=1 on). On 51 parts it made ValveBluePart1's scoring fast and right, but the
    # tessellation is slow on gear patterns: shaft gear "tooth copies" 211 s -> 459 s (14.6 -> 47.7 %), middle-gear
    # 0.96 -> 12.8 %; CrutchPart1 opened with its tree (2 features not rebuilt)
    POINTS_MESH = os.environ.get("FW_POINTS_MESH", "0") == "1"

    @staticmethod
    def _mesh_inside(solid, xs, ys, zs, tol):
        """r133 (ValveBluePart1): inside answers for a whole lattice at once, by ray parity on the solid's
        triangulation: one ray along z per (x, y) column, the points above an odd number of crossings are inside.
        isInside costs ~5 ms a point on curved solids (the valve: 53670 tests, 276 s of a 292 s open, so the tree ran
        out of time at its third solid). Returns a bool array [x][y][z], or None (then each point is asked): when the
        triangulation's volume is not the solid's within 1 % (open or bad mesh), or numpy is missing."""
        try:
            import numpy as np
            pts, tris = solid.tessellate(tol)
            if not tris:
                return None
            P = np.array([(p.x, p.y, p.z) for p in pts], dtype=float)
            T = np.array(tris, dtype=np.int64)
            a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
            vol = abs(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) / 6.0
            if abs(vol - abs(solid.Volume)) > 0.01 * max(abs(solid.Volume), 1e-12):
                return None
            d = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])
            keep = np.abs(d) > 1e-18
            a, b, c, d = a[keep], b[keep], c[keep], d[keep]
            lo_x = np.minimum(np.minimum(a[:, 0], b[:, 0]), c[:, 0])
            hi_x = np.maximum(np.maximum(a[:, 0], b[:, 0]), c[:, 0])
            lo_y = np.minimum(np.minimum(a[:, 1], b[:, 1]), c[:, 1])
            hi_y = np.maximum(np.maximum(a[:, 1], b[:, 1]), c[:, 1])
            xs, ys, zs = np.asarray(xs, float), np.asarray(ys, float), np.asarray(zs, float)
            out = np.zeros((len(xs), len(ys), len(zs)), dtype=bool)
            # a column a hair off the lattice so a ray never runs exactly along a mesh edge (double crossings)
            jx, jy = 1.3e-7 * (1.0 + abs(xs).max()), 0.7e-7 * (1.0 + abs(ys).max())
            for i, x0 in enumerate(xs):
                x = x0 + jx
                cx = (lo_x <= x) & (hi_x >= x)
                if not cx.any():
                    continue
                ax, bx_, cx_, dx = a[cx], b[cx], c[cx], d[cx]
                ly, hy = lo_y[cx], hi_y[cx]
                for j, y0 in enumerate(ys):
                    y = y0 + jy
                    m = (ly <= y) & (hy >= y)
                    if not m.any():
                        continue
                    A, B, C, D = ax[m], bx_[m], cx_[m], dx[m]
                    u = ((B[:, 0] - x) * (C[:, 1] - y) - (C[:, 0] - x) * (B[:, 1] - y)) / D
                    v = ((C[:, 0] - x) * (A[:, 1] - y) - (A[:, 0] - x) * (C[:, 1] - y)) / D
                    w = 1.0 - u - v
                    hit = (u >= 0) & (v >= 0) & (w >= 0)
                    if not hit.any():
                        continue
                    z = np.sort(u[hit] * A[hit, 2] + v[hit] * B[hit, 2] + w[hit] * C[hit, 2])
                    out[i, j, :] = (np.searchsorted(z, zs) % 2) == 1
            return out
        except Exception:
            return None

    def _ref_lattice(self, rb, h, span):
        """The stored solid's inside answers on the whole lattice (mesh parity), once per stored solid and lattice."""
        held = self.__dict__.get("_ref_mesh")
        key = (id(self.ref), round(h, 12))
        if held is not None and held[0] == key and held[1] is self.ref:
            return held[2]
        ii, jj, kk = span(rb.XMin, rb.XMin, rb.XMax), span(rb.YMin, rb.YMin, rb.YMax), span(rb.ZMin, rb.ZMin, rb.ZMax)
        grid = self._mesh_inside(self.ref, [rb.XMin + (i + 0.5) * h for i in ii], [rb.YMin + (j + 0.5) * h for j in jj],
                                 [rb.ZMin + (k + 0.5) * h for k in kk], max(h / 10.0, 1e-3))
        self._ref_mesh = (key, self.ref, grid)
        return grid

    def _checked_by_mesh(self, shape, common, rb, h, span):
        """_checked_by_points with mesh parity for both solids (same lattice, same rules). None: not usable."""
        import numpy as np
        ref = self._ref_lattice(rb, h, span)
        if ref is None:
            return None
        sb = shape.BoundBox
        ii, jj, kk = span(rb.XMin, sb.XMin, sb.XMax), span(rb.YMin, sb.YMin, sb.YMax), span(rb.ZMin, sb.ZMin, sb.ZMax)
        mine = self._mesh_inside(shape, [rb.XMin + (i + 0.5) * h for i in ii], [rb.YMin + (j + 0.5) * h for j in jj],
                                 [rb.ZMin + (k + 0.5) * h for k in kk], max(h / 10.0, 1e-3))
        if mine is None:
            return None
        n_shape = int(mine.sum())
        # the shape's lattice cells that fall in the stored solid's box (the rest are outside it)
        nx, ny, nz = ref.shape
        sub = np.zeros(mine.shape, dtype=bool)
        xi = [n for n, i in enumerate(ii) if i < nx]
        yj = [n for n, j in enumerate(jj) if j < ny]
        zk = [n for n, k in enumerate(kk) if k < nz]
        if xi and yj and zk:
            sub[np.ix_(xi, yj, zk)] = ref[np.ix_([ii[n] for n in xi], [jj[n] for n in yj], [kk[n] for n in zk])]
        n_both = int((mine & sub).sum())
        counted_ref = float(ref.sum()) * h ** 3
        trusted = abs(counted_ref - self.ref_vol) <= self.POINTS_TRUST * max(self.ref_vol, 1e-9)
        self._points_ok = (self.ref, trusted, counted_ref)
        if n_shape < 50 or not trusted:
            return common
        counted = abs(shape.Volume) * n_both / float(n_shape)
        self._point_checks = self.__dict__.get("_point_checks", 0) + 1
        self._mesh_checks = self.__dict__.get("_mesh_checks", 0) + 1
        if abs(counted - common) > self.SAMPLE_GAP * abs(shape.Volume):
            self._point_used = self.__dict__.get("_point_used", 0) + 1
            return counted
        return common

    def _points_trusted(self, rb, h, span):
        """r69: the point count is used only when the same lattice counts the stored solid itself right. On
        saddle r68 made things worse (27.9 % -> 42.8 %); a stored solid whose booleans all come out 0 may not
        answer inside tests right either. Once per stored solid; the answers fill the same cache."""
        known = self.__dict__.get("_points_ok")
        if known is not None and known[0] is self.ref:
            return known[1]
        inside = self._inside_cache()
        n = 0
        stop = _points_stop(self)
        for i in span(rb.XMin, rb.XMin, rb.XMax):
            if stop():
                return False    # not known in time: the boolean's own answer is used (not cached)
            for j in span(rb.YMin, rb.YMin, rb.YMax):
                for k in span(rb.ZMin, rb.ZMin, rb.ZMax):
                    key = (i, j, k)
                    if key not in inside:
                        p = V(rb.XMin + (i + 0.5) * h, rb.YMin + (j + 0.5) * h, rb.ZMin + (k + 0.5) * h)
                        inside[key] = bool(self.ref.isInside(p, 1e-6, True))
                    n += inside[key]
        counted = n * h ** 3
        ok = abs(counted - self.ref_vol) <= self.POINTS_TRUST * max(self.ref_vol, 1e-9)
        self._points_ok = (self.ref, ok, counted)
        return ok

    def _checked_by_points(self, shape, common):
        """r68: the nudged common, checked against a point count. saddle.sldprt Extrude2: the raw common is 0 both
        ways and the nudged one undercounts the file's (up) direction by about 1e6 mm3 (3.08e6, where slices of
        the stored solid give 4.0-4.3e6), so the reversed variant still won. One fixed lattice over the stored
        solid's box; a point's inside test against the stored solid is kept for the next variant. The common is
        the shape's volume times the share of its lattice points that are also in the stored solid. Only after a
        raw common of 0, so this never runs on a part whose booleans work."""
        try:
            sv = abs(shape.Volume)
            rb, sb = self.ref.BoundBox, shape.BoundBox
            h = max(max(rb.XLength, rb.YLength, rb.ZLength) / float(self.SAMPLE_CELLS),
                    (max(rb.XLength, 1e-9) * max(rb.YLength, 1e-9) * max(rb.ZLength, 1e-9)
                     / float(self.SAMPLE_POINTS)) ** (1 / 3.0))
            if h <= 0:
                return common
            import math
            inside = self._inside_cache()

            def span(lo0, lo, hi):
                return range(max(0, int(math.floor((lo - lo0) / h - 0.5))), int(math.ceil((hi - lo0) / h - 0.5)) + 1)
            if self.POINTS_MESH:
                fast = self._checked_by_mesh(shape, common, rb, h, span)
                if fast is not None:
                    return fast
            n_shape = n_both = 0
            stop = _points_stop(self)
            for i in span(rb.XMin, sb.XMin, sb.XMax):
                x = rb.XMin + (i + 0.5) * h
                if stop():
                    return common
                for j in span(rb.YMin, sb.YMin, sb.YMax):
                    y = rb.YMin + (j + 0.5) * h
                    for k in span(rb.ZMin, sb.ZMin, sb.ZMax):
                        z = rb.ZMin + (k + 0.5) * h
                        p = V(x, y, z)
                        if not shape.isInside(p, 1e-6, True):
                            continue
                        n_shape += 1
                        key = (i, j, k)
                        if key not in inside:
                            inside[key] = bool(self.ref.isInside(p, 1e-6, True))
                        n_both += inside[key]
            if n_shape < 50 or not self._points_trusted(rb, h, span):
                return common
            counted = sv * n_both / float(n_shape)
            self._point_checks = self.__dict__.get("_point_checks", 0) + 1
            if abs(counted - common) > self.SAMPLE_GAP * sv:
                self._point_used = self.__dict__.get("_point_used", 0) + 1
                return counted
        except Exception:
            pass
        return common

    def mismatch(self, shape):
        if self.ref is None:
            return 0.0
        if shape is None or shape.isNull() or abs(shape.Volume) < 1e-12:
            return self.ref_vol
        try:
            err = abs(shape.Volume) + self.ref_vol - 2 * self._common(shape)
            if err >= 0:
                return err
            # coincident faces leave boolean noise: a near-exact match comes out slightly negative. Same
            # tolerance as Rebuilder.mismatch (r16-r18 used 1e-6 and scored 1.Piston's right Mirror1 at
            # 0.002 % as failed, so Mirror1 was dropped as "made the shape worse")
            return 0.0 if err > -1e-3 * max(1.0, self.ref_vol) else float("inf")
        except Exception:
            return float("inf")

    def _choice_score(self, shape, strict=False):
        if self.ref is None:
            return 0.0
        if shape is None or shape.isNull() or abs(shape.Volume) < 1e-12:
            return self.ref_vol
        try:
            common = self._common(shape)
            extra, missing = abs(shape.Volume) - common, self.ref_vol - common
            if min(extra, missing) < -1e-3 * max(1.0, self.ref_vol):
                return float("inf")
            if strict:
                extra = extra if extra > 1e-6 * self.ref_vol else 0.0
                return 50 * max(extra, 0.0) + max(missing, 0.0)
            return 2 * max(extra, 0.0) + max(missing, 0.0)
        except Exception:
            return float("inf")

    def choice_score(self, shape):
        return self._choice_score(shape)

    def _score_floor(self, shape):
        """A lower bound of choice_score (both kinds) from the volume alone: no boolean."""
        if self.ref is None or shape is None or shape.isNull():
            return 0.0
        v = abs(shape.Volume)
        return max(self.ref_vol - v, 0.0) + 2 * max(v - self.ref_vol, 0.0) - 2e-6 * self.ref_vol

    def _shapes(self, g):
        """True when feature g gives the part its main shape: no sketch or plane, no fillet, chamfer or thread."""
        from .part import DETAIL_KINDS
        kind = g.get("kind") or ("sketch" if "sketch" in g else None)
        return not (g.get("suppressed") or kind in ("sketch", "plane") or kind in DETAIL_KINDS
                    or g.get("type") in ("RefPlane", "ProfileFeature", "SweepThread")
                    or kind is None and str(g.get("type")).endswith("Folder"))

    def tree_lost(self, f):
        """Why the part will open as an imported body whatever the features from f on do, or "".

        part.py keeps a tree within 0.5 % of the file's body, or within 2 % when only fillets, chamfers and threads are
        missing. So the time still to be spent is lost in three cases:
        - Only fillets, chamfers and threads are left and they can't close the gap (_detail_reach).
        - A feature that makes the main shape could not be built. The rest gets LOST_SECONDS more, no matter how many
          features are left: a small part still finishes, where a later feature may cover what is missing. While the
          solid is within LOST_NEAR % the part has all its time (AX.106 C: Loft2 makes what Loft1 did not).
          At a Shell it ends at once: that is one call that nothing can stop (model mania 2006: 7 minutes and more).
        - Any feature failed in a part that part.py only keeps when every face matches (saddle)."""
        import time
        if os.environ.get("FW_TREE_LOST", "1") == "0" or self.ref is None or self.ref.isNull():
            return ""
        features = self.tree["features"]
        at = next(i for i, g in enumerate(features) if g is f)
        known = ("Shell", "Dome", "HoleWzd", "Sweep", "SweepCut", "ExtruThin", "CutThin", "ExtrusionThin", "MirrorSolid")
        if any(row.get("status") in ("failed", "not rebuilt") for row in self.log) and (
                any(row.get("stock_boundary") for row in self.log) or any("end_cap_owner" in g for g in features)):
            return "a feature is missing in a part that must come out exactly"
        missing = {g["name"] for g in features[:at] if self._shapes(g) and g["name"] not in self.made
                   and (g.get("kind") or g.get("type") in known)}
        from .part import DETAIL_KINDS
        missing &= {row.get("feature") for row in self.log if row.get("status") in ("failed", "not rebuilt")
                    and str(row.get("kind", "")).lower() not in DETAIL_KINDS}
        if missing and not self.__dict__.get("_lost_budget") and not self.__dict__.get("_near"):
            self._lost_budget = self.part_budget()
            self._part_budget = min(self._lost_budget, time.monotonic() - self._tree_t0 + self.LOST_SECONDS)
        if missing and "Shell" in (f.get("type"), (f.get("kind") or "").title()) and not self.__dict__.get("_near"):
            return "a feature is missing before the Shell"      # FreeCAD can take minutes over one Shell of a wrong solid
        if self.made and not any(self._shapes(g) for g in features[at:]):
            from .part import DETAIL_TOLERANCE
            off = self.mismatch(self.tip_shape()) / self.ref_vol
            if self._detail_reach(features[at:]) + DETAIL_TOLERANCE < off < float("inf"):
                return "%.0f %% off with only fillets, chamfers and threads left" % (100 * off)
        return ""

    def _detail_reach(self, features):
        """The share of the volume that these fillets and chamfers change at most: the largest of them along every edge
        of the solid, at 0.5 r^2 (0.21 r^2 for a round square corner, more for a sharper one). In the parts that open as
        a tree they change a quarter of that at most. LOST_SHARE when a thread is left or the file gives no size."""
        largest = 0.0
        for f in features:
            if f.get("suppressed") or not f.get("kind"):
                continue
            size = f.get("radius") or f.get("distance")
            if f["kind"] not in ("fillet", "chamfer") or not size:
                return self.LOST_SHARE
            lengths = [1000.0 * d["system_value"] for d in f.get("dimensions") or ()
                       if d.get("type") == 2 and d.get("system_value")]
            steep = math.tan(min(f.get("angle") or 0.0, 1.4))
            largest = max([largest, size, size * steep] + lengths)
        return 0.5 * largest ** 2 * sum(edge.Length for edge in self.tip_shape().Edges) / self.ref_vol

    def projected_overrun(self, f):
        """Give up early when the solid features built so far show the whole tree cannot finish in time
        (food_processor: gear- caddy has ~65 solid features at 5-7 s per variant; it used its whole 240 s
        and the shared assembly deadline, and 8 simple parts behind it never got to build). After at
        least 4 solid features and 20 s: average time per solid feature x the ones left, against the time
        left (own budget or the shared deadline, whichever is sooner). Returns the reason, or ""."""
        import time
        lost = self.tree_lost(f)
        if lost:
            return lost
        now = time.monotonic()
        t0 = self.__dict__.setdefault("_tree_t0", now)
        solids = [g for g in self.tree["features"] if not g.get("suppressed")
                  and (g.get("kind") or ("sketch" if "sketch" in g else None)) not in ("sketch", "plane", None)
                  and g.get("type") not in ("RefPlane", "ProfileFeature")]
        names = [g.get("name") for g in solids]
        if f.get("name") not in names:
            return ""
        done = names.index(f["name"])
        spent = now - t0
        if done < 4 or spent < 20.0 or os.environ.get("FW_TREE_PROJECT", "1") == "0":
            return ""
        left = self.part_budget() - spent
        shared = _SHARED_DEADLINE[0]
        if shared is not None:
            left = min(left, shared - now)
        # r46: the cost of each solid feature built so far, not the elapsed time / count. One early
        # variant search (gear- caddy "gear caddy shape" 52 variants in 11 s, base plate "bottom boss"
        # 183 variants in 46 s) made the average say 690 s / 432 s were needed, and both parts gave up
        # at feature 4-5 of 35-80 with most of their 240 s unused. The upper-middle cost (60th percentile)
        # stands for the typical feature; at least 8 features measured, and the give-up needs 2x the time left.
        times = sorted(getattr(self, "_solid_times", ()))
        if len(times) < 8:
            return ""
        per = times[min(len(times) - 1, int(0.6 * len(times)))]
        need = per * (len(names) - done)
        if need > 2.0 * max(left, 0.0):
            return "feature tree rebuild would need about %.0f s more (%.0f s left, %d of %d solid features done)" % (
                need, max(left, 0.0), done, len(names))
        return ""

    def _additive_lost(self, obj, shape):
        """Why an additive loft or sweep result cannot be what SOLIDWORKS made: less material than before it (ValveTransparentPart2 Loft3 went 859 -> 527 mm3 and every later boss
        failed with "Null shape"). None when it is fine."""
        if obj.TypeId not in ("PartDesign::AdditiveLoft", "PartDesign::AdditivePipe"):
            return None
        try:
            base = getattr(obj, "BaseFeature", None)
            if base is not None and base.Shape.Solids:
                drop = base.Shape.Volume - shape.Volume
                if drop > 1e-6 * max(self.ref_vol, 1.0):
                    return "an added loft or sweep took %.4g mm3 away" % drop
        except Exception as exc:
            return "the solid cannot be checked (%s)" % str(exc)[:80]
        return None

    def try_variants(self, name, make, variants, tie=1e-9):
        """As Rebuilder.try_variants (each variant built on the same Tip and removed, the lowest
        choice_score wins, the earliest wins a tie (scores within tie of the lowest), the winner built again), with three savings:
        one boolean per variant (shared by mismatch and choice_score); a variant whose volume alone
        shows it cannot beat the best so far skips the boolean; and time budgets (FEATURE_BUDGET once
        one variant has built, TREE_BUDGET / tree_deadline for the whole rebuild -> TreeTimeout)."""
        import time
        self.__dict__.setdefault("_tree_t0", time.monotonic())
        if self.over_budget():
            raise TreeTimeout("feature tree rebuild passed its time budget at %s" % name)
        pinned = self.__dict__.get("_pinned_variant", {}).get(name)
        if pinned is not None:
            try:
                if any(v == pinned for v in variants):
                    variants = [pinned]     # r111: the candidate face's winner, built again
            except Exception:
                pass
        start = time.monotonic()
        # r108: the time already spent on this feature by earlier searches (an extrude searches several times:
        # directions, end face check, up-to overshoot). clamp Extrude2: passes at 18, 28, 44, 64, 77 and 198 s,
        # 239 s in all, so the tree budget ran out inside it and nothing after it was built (104 % against 48 %)
        cap_total = os.environ.get("FW_FEATURE_TOTAL", "1") != "0"
        spent_before = self.__dict__.setdefault("_feature_spent", {}).get(name, 0.0) if cap_total else 0.0
        base_tip = self.body.Tip
        self._variant_common = {}
        self._local_piece_cache = {}
        self.variant_errors = []
        results = []
        stopped = pruned = 0
        best = float("inf")
        best_var = None
        trace = os.environ.get("FW_TREE_TRACE")
        slow = None
        kept = None  # r46: the last variant, kept in place when it is the winner (no drop and rebuild)
        kept_slow = False
        self._searching = len(variants) > 1  # one variant is the winner: build it finished (Refine on)
        upto_redo = self.__dict__.pop("_upto_redo", False)
        pruned_pre = []
        self._local_ok = None          # r91: local scores checked against a full boolean once per search
        self._local_slow_now = False
        self._local_missed = 0
        self._local_box_k = 0
        exact_hit = False   # sgbudget r1: a floor-first length matched the stored solid exactly
        for i, var in enumerate(variants):
            spent = time.monotonic() - start + spent_before
            if exact_hit:
                stopped += 1
                self.variant_errors.append("%s: not tried, a floor-first length matched exactly" % (var,))
                continue
            if self.over_budget() or (results and any(r[1] < float("inf") for r in results)
                                      and spent > self.feature_budget()
                                      and not self.__dict__.get("_no_feature_cap")):
                stopped += 1
                self.variant_errors.append("%s: variant search stopped after %.0f s" % (var, spent))
                continue
            if slow is not None:
                # one variant already took SLOW_VARIANT seconds to build and score: on this shape every
                # other variant is likely as slow, or worse (food_processor: a recompute that does not
                # come back). Keep what was tried.
                stopped += 1
                self.variant_errors.append("%s: skipped, a variant took %.0f s" % (var, slow))
                continue
            pre = self.__dict__.get("_pre_floor")
            if pre is not None and best < float("inf"):
                try:
                    floor = pre(var)
                except Exception:
                    floor = 0.0
                if (floor >= best + tie and upto_redo and best_var is not None
                        and not isinstance(var[2], str) and not isinstance(best_var[2], str)
                        and var[:2] == best_var[:2] and tuple(var[3:]) == tuple(best_var[3:])
                        and var[2] < best_var[2] - 1e-9):
                    floor = 0.0  # uptofloor: a length shorter than the best so far is what the up-to check reads
                if floor >= best + tie:
                    # FW_DEPTH_PAST_STORED: a boss whose length runs past the stored solid adds at least
                    # that much material the file does not have; no build can beat the best so far
                    pruned += 1
                    pruned_pre.append(var)
                    self.variant_errors.append("%s: cannot beat the best so far (runs past the stored solid)" % (var,))
                    results.append((float("inf"), float("inf"), var))
                    continue
            if trace:
                sys.stderr.write("[tree %.1fs]   %s variant %s\n" % (time.monotonic() - self._tree_t0, name, var))
                sys.stderr.flush()
            one = time.monotonic()
            before = set(o.Name for o in self.doc.Objects)
            err = score = float("inf")
            try:
                obj = make(var)
                if (self._searching and getattr(obj, "Refine", False)
                        and os.environ.get("FW_SEARCH_REFINE") != "1"):
                    # r81: every variant is scored by volume only, so Refine (a face merge that is slow on lofts and
                    # long bodies) waits for the winner, as r46 did for circular patterns (pin Mirror1: about 92 s)
                    obj.Refine = False
                    self.__dict__.setdefault("_refine_after", set()).add(obj.Name)
                if self.recompute_ok(obj):
                    self._unrefine_if_loose(name, obj)
                    shape = obj.Shape
                    lost = self._additive_lost(obj, shape)
                    if lost:
                        self.variant_errors.append("%s: %s" % (var, lost))
                    elif self._score_floor(shape) >= best + tie:
                        pruned += 1
                        self.variant_errors.append("%s: cannot beat the best so far (volume)" % (var,))
                    else:
                        self._common_on, self._common_last = True, None
                        self._local_hint = self._local_hint_for(obj) if len(variants) > 1 else None
                        try:
                            score = self.choice_score(shape)
                            err = self.mismatch(shape)
                            if pre is not None and self.__dict__.get("_pre_floor") is not None:
                                # the floor must never be above a real score: when it is (a boolean that went
                                # wrong under the sketch), no more variants are skipped on it in this search
                                try:
                                    if pre(var) > score + 1e-6 * abs(score) + 2e-6 * self.ref_vol:
                                        self._pre_floor = None
                                        self.note(name, "score floor off", kind="search",
                                                  why="a built variant scored under its floor")
                                except Exception:
                                    pass
                            ff = self.__dict__.get("_floor_exact")
                            if (ff and ff[0] == name and any(x in ff[1] for x in var if isinstance(x, float))
                                    and err < float("inf") and self.pct(err) <= self.FLOOR_EXACT_PCT):
                                exact_hit = True
                            if self._local_hint is not None and self._local_ok is False and not getattr(
                                    self, "_local_off_noted", None) == name:
                                self._local_off_noted = name
                                self.note(name, "local variant scores off", kind="search",
                                          why="slower than the full boolean" if self.__dict__.get("_local_slow_now")
                                          else "the first one differed from the full boolean")
                            missed = self.__dict__.get("_local_missed", 0)
                            if missed and getattr(self, "_local_missed_noted", None) != name:
                                self._local_missed_noted = name
                                self.note(name, "local variant score not used", kind="search",
                                          why="the change lies outside the tool's box")
                            if self._common_last is not None:
                                # r94: every scored variant's volume and common, kept for the feature (the up-to
                                # overshoot check reads the shorter ones without building them again)
                                try:
                                    self.__dict__.setdefault("_seen_vc", {})[(name, var)] = (
                                        abs(shape.Volume), self._common_last[1])
                                except TypeError:
                                    pass   # r99: a variant holding lists (pattern seeds) is not a key: not kept
                            if self._common_last is not None and self._local_hint is None:
                                self.__dict__.setdefault("_variant_common", {})[id(var)] = (
                                    abs(shape.Volume), self._common_last[1])
                        finally:
                            self._common_on, self._common_last = False, None
                            self._local_hint = None
                        if score < best:
                            best_var = var
                        best = min(best, score)
                else:
                    self.variant_errors.append("%s: %s" % (var, self.status_text(obj)))
            except Exception as exc:
                self.variant_errors.append("%s: %s" % (var, str(exc)[:150]))
            prior = [r[0] for r in results if r[1] < float("inf")]
            took = time.monotonic() - one
            # r74: a slow variant that built stops the search (below), so it is as good as the last one: when it
            # wins it stays in place too (shaft gear "tooth copies": one 65-tooth pattern took 102 s and the winner
            # was then built again, 203 s of the part's 240 s)
            stops = (took > self.SLOW_VARIANT and (err < float("inf") or any(r[1] < float("inf") for r in results))
                     and not self.__dict__.get("_no_feature_cap"))
            if ((i == len(variants) - 1 or stops) and err < float("inf") and not self.over_budget()
                    and (not prior or score < min(prior) - tie)):
                kept, kept_before = obj, before  # it alone wins (an earlier one within tie would win the tie)
                kept_slow = stops
            else:
                self._drop_new(before, base_tip)
            results.append((score, err, var))
            if (took > self.SLOW_VARIANT and any(r[1] < float("inf") for r in results)
                    and not self.__dict__.get("_no_feature_cap")):
                slow = took
        self._searching = False
        if cap_total:
            self._feature_spent[name] = spent_before + (time.monotonic() - start)
        if stopped or pruned:
            self.note(name, "variant search", tried=len(results), of=len(variants), pruned=pruned,
                      stopped=stopped, seconds=round(time.monotonic() - start, 1))
        ok = [r for r in results if r[1] < float("inf")]
        if self.over_budget() and not (ok and os.environ.get("FW_KEEP_AT_BUDGET", "1") != "0"):
            if kept is not None:
                self._drop_new(kept_before, base_tip)
            raise TreeTimeout("feature tree rebuild passed its time budget at %s" % name)
        if self.over_budget():
            # r108: the budget ran out inside this search but a variant built: it is kept (the best so far) and
            # the next feature stops the tree, as before
            self.note(name, "kept at the time budget", kind="search", tried=len(results))
        if not ok:
            return None, float("inf"), variants[0] if variants else None
        low = min(r[0] for r in ok)
        _s, err, var = next(r for r in ok if r[0] <= low + tie)  # earliest variant wins a tie
        if upto_redo and pruned_pre and not isinstance(var[2], str):
            short = [v for v in pruned_pre if not isinstance(v[2], str) and v[2] < var[2] - 1e-9
                     and v[:2] == var[:2] and tuple(v[3:]) == tuple(var[3:])]
            if short:
                # uptofloor: the up-to check reads every shorter length's score; one was skipped, so the
                # search runs again as before depthprune (no floor), with the time it had before this one
                if kept is not None:
                    self._drop_new(kept_before, base_tip)
                if cap_total:
                    self._feature_spent[name] = spent_before
                self.note(name, "score floor redone", kind="search", why="a shorter length than the winner was skipped",
                          winner=var[2], skipped=sorted(v[2] for v in short))
                self._pre_floor = None
                return self.try_variants(name, make, variants, tie)
        if kept is not None and var is results[-1][2]:
            obj = kept
            if obj.Name in self.__dict__.get("_refine_after", ()) and not kept_slow:
                obj.Refine = True  # searched without Refine (r46): the kept winner gets it back
            # r74: a slow winner keeps Refine off (merging the faces of a 65-tooth pattern is another long recompute)
            if self.body.Tip != obj:
                self.body.Tip = obj
            self.recompute_ok(obj)
            self._unrefine_if_invalid(name, obj)
            return obj, err, var
        obj = make(var)
        if self.body.Tip != obj:  # Body.newObject leaves the Tip alone for some features (Mirrored)
            self.body.Tip = obj
        self.recompute_ok(obj)
        self._unrefine_if_invalid(name, obj)
        # r56: the winner built again is the same solid (Refine only merges faces): its common volume is
        # known from the search, so the next feature's "before" needs no boolean
        won = self.__dict__.get("_variant_common", {}).get(id(var))
        try:
            if won is not None and abs(abs(obj.Shape.Volume) - won[0]) <= 1e-9 * max(1.0, won[0]):
                self._remember_common(obj.Shape, won[1])
        except Exception:
            pass
        return obj, err, var

    def note(self, feature, status, **kw):
        """Rebuilder.note, also for a rebuilder made without __init__ (tests and helpers such as follow_pad_cap
        called on ApiRebuilder.__new__): it starts its own log instead of failing with "no attribute 'log'"."""
        if "log" not in self.__dict__:
            self.log = []
        if status == "rebuilt" and kw.get("mismatch") is not None:
            self._near = kw["mismatch"] <= self.LOST_NEAR
            if self._near and self.__dict__.get("_lost_budget"):      # see tree_lost
                self._part_budget, self._lost_budget = self._lost_budget, None
        return super().note(feature, status, **kw)

    def __init__(self, tree, ref, *, document=None):
        self.tree = tree
        terminal = tree["features"][-1] if tree["features"] else {}
        self.composed_body_stages = {}
        if terminal.get("kind") == "uniform_scale" and "selected_body_roles" in terminal:
            from .body_transform import composed_references

            ref, self.composed_body_stages = composed_references(ref,tree["features"][-3:])
        elif terminal.get("kind") in ("move_copy_body","uniform_scale","body_mirror"):
            from .body_transform import seed_reference

            self.body_transform_reference = ref
            ref = seed_reference(ref,terminal)
        if terminal.get("kind")=="delete_patch":
            from .delete_patch import delete_face, face_name, seed_plate, seed_reference

            if tree.get("native_rollback_tip"):
                self.delete_patch_face = terminal["patch_expected"]
                ref = seed_plate(ref, terminal["patch_candidates"])
                selected = ref.getElement(face_name(ref, self.delete_patch_face))
                self.body_transform_reference = delete_face(ref, selected, terminal["delete_face_mode"])
            else:
                self.body_transform_reference = ref
                ref,self.delete_patch_face = seed_reference(ref,terminal)
        ref = self._stage_references(tree, ref)
        self.ref = ref
        self.ref_vol = 0.0 if ref.isNull() else abs(ref.Volume)
        self.scale = 0.0 if ref.isNull() else ref.BoundBox.DiagonalLength
        self.made = {}
        self.log = []
        self.doc = App.newDocument("SWImport") if document is None else document
        self.body = self.doc.addObject("PartDesign::Body", "Body")
        self.body.Label = os.path.splitext(tree.get("source", "Part"))[0]
        if not ref.isNull() and len(ref.Solids) > 1 and "AllowCompound" in self.body.PropertiesList:
            # SOLIDWORKS kept separate bodies (ValveBluePart1: 3 solid bodies). A single-solid Body keeps one
            # piece when a feature leaves several: Cut-Extrude24 left 0.77 of 404 mm3 in faces-r24.
            self.body.AllowCompound = True
            self.log.append({"feature": self.body.Label, "status": "several bodies allowed",
                             "bodies": len(ref.Solids)})
        if self._multibody_flow(tree) and "AllowCompound" in self.body.PropertiesList and not self.body.AllowCompound:
            self.body.AllowCompound = True
            self.log.append({"feature": self.body.Label, "status": "several bodies allowed",
                             "reason": "new body, Move/Copy Body or Combine in the tree"})
        self.last_sketch = None
        # Sketches whose contours SolidWorks used separately ("Sketch1<3>" in a feature's parents)
        self.contour_sketches = set(p.split("<")[0] for f in tree["features"] for p in f.get("parents", []) if "<" in p)
        # the file reader names the reused sketch directly and marks the feature instead
        self.contour_sketches |= set(f["native_shared_sketch"] for f in tree["features"] if f.get("native_shared_sketch"))
        self.regions = {}  # sketch name -> atomic region faces (sketch coordinates)

    # -------------------------------------------------------------- sketches
    def build_sketch(self, f):
        s = f["sketch"]
        sk = self.body.newObject("Sketcher::SketchObject", "Sketch")
        sk.Label = f["name"]
        sk.MapMode = "Deactivated"
        native_hole = next(((style, role, f'native_{style}_{role}') for style in ('counterbore', 'countersink')
                            for role in ('position', 'section', 'derived') if f'native_{style}_{role}' in s), None)
        if "to_model" in s and not ("center_cut_diameter" in s or "drill_points" in s or native_hole):
            sk.Placement = sketch_placement(s["to_model"])
        if native_hole:
            from . import counterbore_profile

            style, role, record = native_hole
            if style == 'countersink':
                from . import countersink_profile

                section_builder, group = countersink_profile.build_section, countersink_profile.GROUP
            else:
                section_builder, group = counterbore_profile.build_section, 'Native Counterbore'
            parents = [self.made[name] for name in f['parents']]
            if role == 'position':
                counterbore_profile.attach_position(sk, *parents, s[record])
            elif role == 'section':
                section_builder(sk, *parents, s[record])
            else:
                counterbore_profile.derive_position(sk, *parents, group=group)
            counterbore_profile.bind_native_id(sk, f['native_object_id'], group=group)
        elif "center_cut_diameter" in s:
            from .center_cut_profile import attach_center_cut

            attach_center_cut(sk,self.made[f["parents"][0]],s["center_cut_diameter"])
        elif "drill_points" in s:
            from .drilled_hole_profile import attach_positions

            attach_positions(sk,self.made[f["parents"][0]],s["drill_points"])
        elif "slot_bores" in s:
            build_slot_bores(sk, s["slot_bores"])
            if "lateral_curves" in s:
                from .lateral_profile import add_lateral_geometry
                add_lateral_geometry(sk, s["lateral_curves"])
        else:
            index = {}
            infer_more = False
            stored_tangents = False
            from .twin_segments import later
            twins = later(s["segments"])
            if twins:
                self.note(f["name"], "%d sketch segment(s) drawn twice, the second made construction" % len(twins))
            for seg in s["segments"]:
                g = self.segment(seg)
                if g is None:
                    continue
                index[seg["index"]] = sk.addGeometry(g, bool(seg.get("construction")) or seg["index"] in twins)
                if seg.get("construction") and seg.get("construction_by_count"):
                    # r89: construction only by the reader's count rule (paddle Sketch1: the line that closes the
                    # outline); sketch_regions also tries it as a boundary
                    self.__dict__.setdefault("_maybe_solid", {}).setdefault(sk.Name, []).append(index[seg["index"]])
            if "native_tube_profile" in s:
                from .native_tube_profile import install
                install(sk, s["native_tube_profile"], index)
            elif "native_hex_pattern" in s:
                from .native_standoff_profile import install
                install(sk, s["native_hex_pattern"], index)
            elif "native_camera_board" in s:
                from .native_camera_board_profile import install
                install(sk, s["native_camera_board"], index)
            elif "native_bearing_profile" in s:
                from .native_bearing_profile import install
                install(sk, s["native_bearing_profile"], index)
            elif "native_shared_line_joins" in s:
                sk.addConstraint([Sketcher.Constraint("Coincident", index[a], 2, index[b], 1)
                                  for a, b in s["native_shared_line_joins"]])
            elif "converted_cap_source" in s or "converted_cap_issue" in s:
                pass  # External geometry is bound after attachment, without inferred constraints.
            elif "native_obround_drivers" in s:
                self.native_obround_constraints(sk, s, index)
            elif "native_d_profile_drivers" in s:
                from .native_d_profile_constraints import install

                if not install(sk, s, index):
                    self.auto_relations(sk)
            else:
                self.auto_relations(sk)
                if not s.get("relations"):
                    self.infer_tangents(sk)
                    infer_more = True
                else:
                    stored_tangents = True
            from . import stored_dimensions

            self.api_relations(sk, stored_dimensions.without_mirrored(s), index)
            if stored_tangents:
                # r42: the stored edge-to-edge Tangent of a line-arc joint conflicts with the joint's
                # Coincident and is refused; the joint still gets its endpoint Tangent
                self.infer_tangents(sk)
            if s.get("native_circle_center_on_origin"):
                circle, = index.values()
                sk.addConstraint(Sketcher.Constraint("Coincident", circle, 3, -1, 1))
            if s.get("native_combine_stock_origin"):
                edge, terminal = next((edge, point)
                                      for edge in index.values() for point in (1, 2)
                                      if sk.getPoint(edge, point).Length < 1e-8)
                sk.addConstraint(Sketcher.Constraint("Coincident", edge, terminal, -1, 1))
            self.native_circle_dimension(sk, s, index)
            self.native_rectangle_dimensions(sk, s, index)
            if "native_unconsumed_dimension" in s:
                self.native_unconsumed_dimension(sk, s["native_unconsumed_dimension"], index)
            if s.get("native_text_dimensions"):
                self.native_text_dimensions(sk, s["native_text_dimensions"], index)
            self.native_slot_dimensions(sk, s, index)
            if "native_yoke_slot_dimensions" in s:
                from .yoke_slot_profile import add_dimensions

                add_dimensions(sk, *s["native_yoke_slot_dimensions"])
            if (infer_more or stored_tangents) and "rim_proof" not in s and "slot_driver" not in s:
                # (rim_link and signed_slot give these two kinds of sketch a fixed set of constraints of their own)
                stored_dimensions.add(self, sk, s, index)
            if infer_more:
                # after the file's own dimensions, so a dimension SOLIDWORKS drives is never lost to an inferred
                # relation that would make it redundant (the relation is refused instead)
                driver = s.get("slot_driver") or {}
                # A driven wall may pass through the origin without being anchored there.
                driven = driver.get("verified_cap") is True and "width" in driver and not s.get("relations")
                self.infer_relations(sk, infer_origin_midpoint=not driven)
        datum_support = s.get("native_wrap_support", s.get("native_plane_support"))
        if datum_support is not None:
            sk.AttachmentSupport = (self.made[datum_support], [""])
            sk.MapMode = "ObjectXY"
        top_support = s.get("native_pad_top_support", s.get("native_grid_support"))
        if top_support is not None:
            support = self.made[top_support]
            placement = sk.Placement
            height = placement.Base.z
            faces = [f"Face{i}" for i, face in enumerate(support.Shape.Faces, 1)
                     if isinstance(face.Surface, Part.Plane) and abs(face.BoundBox.ZMin - height) < 1e-7
                     and abs(face.BoundBox.ZMax - height) < 1e-7]
            target, = faces
            sk.AttachmentSupport = (support, [target])
            sk.MapMode = "FlatFace"
            self.doc.recompute()
            sk.AttachmentOffset = sk.Placement.inverse().multiply(placement)
            if "native_concentric_rim_radius" in s:
                radius = s["native_concentric_rim_radius"]
                rim, = [i for i, edge in enumerate(support.Shape.Edges, 1)
                        if isinstance(edge.Curve, Part.Circle) and edge.isClosed()
                        and abs(edge.Curve.Radius - radius) < 1e-7
                        and (edge.Curve.Center - placement.Base).Length < 1e-7]
                sk.addExternal(support.Name, f"Edge{rim}")
                circle, = index.values()
                sk.addConstraint(Sketcher.Constraint("Coincident", circle, 3, -3, 3))
                if sk.solve() != 0 or not sk.FullyConstrained:
                    raise ValueError("The circular sketch lost its concentric attachment to the Pad rim")
        if (datum_support is None and top_support is None and not native_hole and "to_model" in s
                and not ("center_cut_diameter" in s or "drill_points" in s or s.get("face_plane_search"))
                and not any(self.plane_feature(p) for p in f.get("parents", []))):
            if not self.follow_pad_cap(sk):
                self.follow_mirrored_face(sk)
        else:
            if (datum_support is None and top_support is None and not native_hole and "to_model" in s
                    and not ("center_cut_diameter" in s or "drill_points" in s or s.get("face_plane_search"))
                    and self.plane_side(sk)):
                return self._sketch_done(f, sk)
            skipped = ("datum or plane support" if datum_support is not None else
                       "pad top support" if top_support is not None else
                       "hole sketch" if native_hole or "center_cut_diameter" in s or "drill_points" in s else
                       "no stored placement" if "to_model" not in s else
                       "face search" if s.get("face_plane_search") else
                       "on reference plane %s" % next((p for p in f.get("parents", []) if self.plane_feature(p)), "?"))
            self.note(f["name"], "sketch placed, not attached", reason="not checked: " + skipped)
        if "slot_driver" in s:
            from . import signed_slot
            signed_slot.install(sk,s["slot_driver"])
        if 'rim_proof' in s or 'rim_issue' in s:
            from . import rim_link
            rim_link.install(sk,s.get('rim_proof'),self.made)
        elif "converted_cap_source" in s or "converted_cap_issue" in s:
            sk.Document.recompute()
            from . import converted_cap_link
            converted_cap_link.install(sk, self.made.get(s.get("converted_cap_source")), self.body.Tip)
        if os.environ.get("FW_FOLLOW_MIDPOINTS") == "1":
            # off by default (r19b): the mid-length relation is a guess (not decoded from the file), and the
            # bound circle changes with the Pad, so the first-Pad depth writer no longer sees "only the Pad
            # changed" (8020-bushing / 8020-angle padstretch A refused since r14)
            self.follow_midpoints(sk)
        self._sketch_done(f, sk)

    def _sketch_done(self, f, sk):
        sk.Visibility = False
        self.made[f["name"]] = sk
        self.last_sketch = sk
        n = len(sk.Constraints)
        self.note(f["name"], "rebuilt", kind="sketch", geometry=sk.GeometryCount, constraints=n)

    def plane_side(self, sk, tol=1e-6):
        """A sketch on a reference plane whose stored origin lies on the wrong side of the model origin
        (ValveBluePart1: Sketch23/25/28/36 on Plane6/8/9 are stored at y = +6/+9/+6/+8 while the stem they
        build is at y = -6/-9/-6/-8, so Boss-Extrude7, the stem bore and Loft3 were built in the wrong place).
        The sketch moves to the mirror position along its normal only when none of its profile lies on the
        stored solid where it is and all of it lies on the stored solid there. Anything unclear: no change."""
        if self.ref.isNull():
            return False
        geos = [g for i, g in enumerate(sk.Geometry) if not sk.getConstruction(i)]
        if not geos or len(geos) > 40:
            return False
        placement = App.Placement(sk.Placement)
        n = placement.Rotation.multVec(V(0, 0, 1))
        d = placement.Base.dot(n)
        if abs(d) < 1e-7:
            return False
        flipped = App.Placement(placement.Base - n * (2 * d), placement.Rotation)
        bb = self.ref.BoundBox
        span = [V(x, y, z).dot(n) for x in (bb.XMin, bb.XMax) for y in (bb.YMin, bb.YMax) for z in (bb.ZMin, bb.ZMax)]
        lo, hi = min(span) - tol, max(span) + tol
        if lo <= d <= hi or not lo <= -d <= hi:
            return False        # only a plane outside the stored solid whose mirror position is inside it

        def on_ref(where):
            try:
                for g in geos:
                    e = g.toShape()
                    a, b = e.FirstParameter, e.LastParameter
                    for t in (0.0, 0.37, 0.71):
                        p = where.multVec(e.valueAt(a + t * (b - a)))
                        if self.ref.distToShape(Part.Vertex(p))[0] > tol:
                            return False
                return True
            except Exception:
                return None

        here = on_ref(placement)
        if here is not False or on_ref(flipped) is not True:
            return False
        sk.Placement = flipped
        self.note(sk.Label, "sketch placed, not attached",
                  reason="stored offset on the wrong side: profile lies on the stored solid only at %.6g along the normal"
                  % -d, moved_from=[round(c, 6) for c in placement.Base], moved_to=[round(c, 6) for c in flipped.Base])
        return True

    def plane_feature(self, name):
        """True when `name` is a reference plane of the tree (a sketch on it does not hang on a face)."""
        for g in self.tree["features"]:
            if g.get("name") == name:
                return g.get("type") == "RefPlane" or g.get("kind") == "plane"
        return False

    def _cap_block(self, ext, placement):
        """Why follow_pad_cap cannot tie a sketch to this Pad/Pocket although the sketch lies in the
        plane of its far face (or "" when the sketch is not there, or nothing blocks it). For the log only."""
        try:
            profile = ext.Profile[0] if isinstance(ext.Profile, tuple) and ext.Profile else ext.Profile
            if profile is None or getattr(profile, "TypeId", "") != "Sketcher::SketchObject":
                return ""
            local = profile.Placement.inverse().multiply(placement)
            if abs(abs(local.Rotation.multVec(V(0, 0, 1)).z) - 1.0) > 1e-9:
                return ""
            pocket = ext.TypeId == "PartDesign::Pocket"
            sign = (1.0 if ext.Reversed else -1.0) if pocket else (-1.0 if ext.Reversed else 1.0)
            length = ext.Length.Value
            kind = str(ext.Type)
            if ext.Midplane:
                on = abs(abs(local.Base.z) - length / 2) < 1e-6
            elif kind == "TwoLengths":
                length2 = ext.Length2.Value
                on = abs(local.Base.z - sign * length) < 1e-6 or abs(local.Base.z + sign * length2) < 1e-6
            else:
                on = abs(local.Base.z - sign * length) < 1e-6
            if not on:
                return ""
            if pocket:
                return "pocket floor"
            if kind != "Length" or ext.Midplane:
                return "pad type %s%s" % (kind, " midplane" if ext.Midplane else "")
            if getattr(ext, "UseCustomVector", False) or getattr(ext, "ReferenceAxis", None) is not None:
                return "custom direction"
            if abs(getattr(getattr(ext, "Offset", 0.0), "Value", getattr(ext, "Offset", 0.0)) or 0.0) > 1e-12:
                return "offset"
            return ""
        except Exception as exc:
            return "check failed: %s" % str(exc)[:80]

    def follow_pad_cap(self, sk):
        """A sketch drawn on the far face of an earlier blind Pad moves with that face in SOLIDWORKS when the Pad's
        depth changes. The file stores only the sketch's position, so it is attached to the Pad's own profile
        sketch with its height bound to the Pad's Length: editing the depth then carries the sketch and the
        features on it, as SOLIDWORKS does. The placement is unchanged; anything unclear leaves it fixed."""
        placement = App.Placement(sk.Placement)
        found = []
        why = {}    # extrudes whose cap (or floor) the sketch is on, and why it was not attached there
        for pad in self.body.Group:
            if pad.TypeId in ("PartDesign::Pad", "PartDesign::Pocket"):
                reason = self._cap_block(pad, placement)
                if reason:
                    why[pad.Label] = reason
            if pad.TypeId != "PartDesign::Pad" or str(pad.Type) != "Length" or pad.Midplane:
                continue
            if getattr(pad, "UseCustomVector", False) or getattr(pad, "ReferenceAxis", None) is not None:
                continue
            if abs(getattr(getattr(pad, "Offset", 0.0), "Value", getattr(pad, "Offset", 0.0)) or 0.0) > 1e-12:
                continue
            profile = pad.Profile[0] if isinstance(pad.Profile, tuple) and pad.Profile else pad.Profile
            if profile is None or getattr(profile, "TypeId", "") != "Sketcher::SketchObject":
                continue
            local = profile.Placement.inverse().multiply(placement)
            if abs(abs(local.Rotation.multVec(V(0, 0, 1)).z) - 1.0) > 1e-9:
                continue
            sign = -1.0 if pad.Reversed else 1.0
            if abs(local.Base.z - sign * pad.Length.Value) > 1e-6:
                continue
            found.append((pad, profile, local, sign))
        if len(found) != 1:
            self.note(sk.Label, "sketch placed, not attached",
                      reason=("on the caps of %d pads" % len(found)) if found else
                      ("see candidates" if why else "not on the cap or floor of any earlier Pad/Pocket"),
                      **({"candidates": why} if why else {}))
            return False
        pad, profile, local, sign = found[0]
        try:
            sk.AttachmentSupport = (profile, [""])
            sk.MapMode = "ObjectXY"
            sk.AttachmentOffset = local
            sk.setExpression("AttachmentOffset.Base.z", ("-" if sign < 0 else "") + f"{pad.Name}.Length")
            self.doc.recompute()
            moved = sk.Placement
            if (moved.Base - placement.Base).Length > 1e-7 or not moved.Rotation.isSame(placement.Rotation, 1e-9):
                raise ValueError("the attached sketch moved")
        except Exception as exc:
            self.note(sk.Label, "sketch placed, not attached", reason="attach failed: %s" % str(exc)[:120])
            try:
                sk.setExpression("AttachmentOffset.Base.z", None)
            except Exception:
                pass
            sk.MapMode = "Deactivated"
            sk.AttachmentSupport = None
            sk.Placement = placement
            return False
        self.note(sk.Label, "sketch attached", to=pad.Label, length_expression=pad.Name + ".Length")
        return True

    def follow_mirrored_face(self, sk):
        """A sketch on a face that a Mirror copied (crankshaft Sketch5 sits on the mirror image of the face
        Sketch2 sits on) moves when the mirror plane moves in SOLIDWORKS. When the mirror plane follows a
        pad (follow_pad_cap) and an earlier sketch lies in the mirrored plane, the sketch's position along
        the axis is bound to 2 * plane - that sketch. Axis-aligned planes only; anything unclear: no change."""
        placement = App.Placement(sk.Placement)
        n = placement.Rotation.multVec(V(0, 0, 1))
        axes = [k for k, a in enumerate((V(1, 0, 0), V(0, 1, 0), V(0, 0, 1))) if abs(abs(n.dot(a)) - 1) < 1e-9]
        if len(axes) != 1:
            return False
        k = axes[0]
        comp = "xyz"[k]
        here = placement.Base[k]
        hits = []
        for m in self.body.Group:
            if m.TypeId != "PartDesign::Mirrored":
                continue
            plane = m.MirrorPlane[0] if isinstance(m.MirrorPlane, tuple) and m.MirrorPlane else None
            if plane is None or str(getattr(plane, "MapMode", "Deactivated")) == "Deactivated":
                continue
            pn = plane.Placement.Rotation.multVec(V(0, 0, 1))
            if abs(abs(pn[k]) - 1) > 1e-9:
                continue
            mid = plane.Placement.Base[k]
            for other in self.body.Group:
                if other is sk or other.TypeId != "Sketcher::SketchObject":
                    continue
                on = other.Placement.Rotation.multVec(V(0, 0, 1))
                if abs(abs(on[k]) - 1) > 1e-9:
                    continue
                if abs(2 * mid - other.Placement.Base[k] - here) < 1e-6 and abs(other.Placement.Base[k] - here) > 1e-6:
                    hits.append((plane, other))
        if len(hits) != 1:
            return False
        plane, other = hits[0]
        try:
            sk.setExpression("Placement.Base.%s" % comp, "2 * %s.Placement.Base.%s - %s.Placement.Base.%s"
                             % (plane.Name, comp, other.Name, comp))
            self.doc.recompute()
            if (sk.Placement.Base - placement.Base).Length > 1e-7:
                raise ValueError("the sketch moved")
        except Exception as exc:
            try:
                sk.setExpression("Placement.Base.%s" % comp, None)
            except Exception:
                pass
            sk.Placement = placement
            self.note(sk.Label, "sketch placed, not attached", reason="mirror follow failed: %s" % str(exc)[:120])
            return False
        self.note(sk.Label, "sketch attached", to="mirror of %s about %s" % (other.Label, plane.Label))
        return True

    def follow_midpoints(self, sk):
        """A circle centred half way along an earlier blind Pad, in a sketch whose plane contains the Pad's
        direction (8020-angle: the cross holes sit at mid-length, SOLIDWORKS keeps them there when the depth
        changes), gets that coordinate bound to the Pad's Length / 2. Exactly one Pad must fit; the circle's
        place does not change now; anything unclear: no change."""
        try:
            import Sketcher
        except Exception:
            return 0
        made = 0
        rot = sk.Placement.Rotation
        dirs = (rot.multVec(V(1, 0, 0)), rot.multVec(V(0, 1, 0)))
        for gi, g in enumerate(sk.Geometry):
            if type(g).__name__ != "Circle" or sk.getConstruction(gi):
                continue
            c = sk.Placement.multVec(g.Center)
            fits = []
            for pad in self.body.Group:
                if pad.TypeId != "PartDesign::Pad" or str(pad.Type) != "Length" or pad.Midplane:
                    continue
                profile = pad.Profile[0] if isinstance(pad.Profile, tuple) and pad.Profile else pad.Profile
                if profile is None or getattr(profile, "TypeId", "") != "Sketcher::SketchObject":
                    continue
                if getattr(pad, "UseCustomVector", False):
                    continue
                n = profile.Placement.Rotation.multVec(V(0, 0, 1)) * (-1.0 if pad.Reversed else 1.0)
                h0 = profile.Placement.Base.dot(n)
                if abs(c.dot(n) - (h0 + pad.Length.Value / 2)) > 1e-6:
                    continue
                for axis, d in enumerate(dirs):
                    s = d.dot(n)
                    if abs(abs(s) - 1) < 1e-9:
                        t0 = (h0 - sk.Placement.Base.dot(n)) / s
                        fits.append((pad, axis, s, t0))
            if len(fits) != 1:
                continue
            pad, axis, s, t0 = fits[0]
            kind = ("DistanceX", "DistanceY")[axis]
            value = (g.Center.x, g.Center.y)[axis]
            # lengths carry units in FreeCAD expressions: a bare number plus a Length is a unit error
            # (r14 wrote "0 + Feature.Length / 2", which broke 8020-angle/8020-bushing)
            half = "%s%s.Length / 2" % ("" if s > 0 else "-", pad.Name)
            expr = half if abs(t0) < 1e-9 else "%.12g mm %s %s.Length / 2" % (t0, "+" if s > 0 else "-", pad.Name)
            existing = [i for i, con in enumerate(sk.Constraints) if con.Type == kind and
                        ((con.First == -1 and con.Second == gi and con.SecondPos == 3) or
                         (con.First == gi and con.FirstPos == 3 and con.Second in (-2000, -1)))]
            added = None
            try:
                if existing:
                    sk.setExpression("Constraints[%d]" % existing[0], expr)
                else:
                    added = sk.addConstraint(Sketcher.Constraint(kind, -1, 1, gi, 3, value))
                    sk.setExpression("Constraints[%d]" % added, expr)
                self.doc.recompute()
                moved = sk.Placement.multVec(sk.Geometry[gi].Center)
                state = " ".join(str(x) for x in getattr(sk, "State", []))
                if "Invalid" in state or "Error" in state:
                    raise ValueError("the expression did not evaluate (%s)" % state)
                if sk.solve() != 0 or (moved - c).Length > 1e-6:
                    raise ValueError("the circle moved or the sketch does not solve")
            except Exception as exc:
                try:
                    if added is not None:
                        sk.delConstraint(added)
                    elif existing:
                        sk.setExpression("Constraints[%d]" % existing[0], None)
                except Exception:
                    pass
                self.doc.recompute()
                self.note(sk.Label, "midpoint not bound", error=str(exc)[:120])
                continue
            made += 1
            self.note(sk.Label, "circle kept at mid-length", pad=pad.Label, expression=expr)
        return made

    def native_unconsumed_dimension(self, sketch, record, index):
        segment, role, position = record["attachment"]
        edge = index[segment]
        dimension_type = {"x": "DistanceX", "y": "DistanceY", "distance": "Distance"}[record["axis"]]
        signed = record["value"]
        before = self.geometry_points(sketch)
        helper = None
        alignment = None
        constraint = None
        try:
            if role == "line":
                args = (edge, position, edge, 3-position, signed)
            else:
                ellipse = before[1][edge]
                angle = 0.0 if role == "major" else math.pi/2
                line = Part.LineSegment(ellipse.value(angle), ellipse.value(angle+math.pi))
                helper = sketch.addGeometry(line, True)
                alignment = sketch.addConstraint(
                    Sketcher.Constraint("InternalAlignment:Ellipse" + role.title() + "Diameter", helper, edge)
                )
                selected = ellipse.value(angle + (position-1)*math.pi)
                axis = sketch.Geometry[helper]
                end = 1 if (axis.StartPoint-selected).Length < (axis.EndPoint-selected).Length else 2
                if record.get("full_axis"):
                    args = ((helper, signed) if dimension_type == "Distance"
                            else (helper, 3-end, helper, end, signed))
                else:
                    args = (edge, 3, helper, end, signed)
            constraint = sketch.addConstraint(Sketcher.Constraint(dimension_type, *args))
            if not record["driving"]:
                sketch.setDriving(constraint, False)
            if sketch.solve() == 0:
                solved = self.geometry_points(sketch)
                points = solved[0][:len(before[0])] if helper is not None else solved[0]
                if self.same_points(before, (points, solved[1])) and (
                        helper is None or all((ellipse.value(angle)-solved[1][edge].value(angle)).Length < 1e-7
                                              for angle in (0., math.pi/2))):
                    sketch.renameConstraint(constraint, record["name"])
                    return
        except (ValueError, RuntimeError):
            pass
        if constraint is not None:
            sketch.delConstraint(constraint)
        if alignment is not None:
            sketch.delConstraint(alignment)
        if helper is not None:
            sketch.delGeometry(helper)
        sketch.Geometry = before[1]
        sketch.solve()
        self.note(sketch.Label, "dimension not rebuilt", kind="sketch", name=record["name"])

    def native_text_dimensions(self, sk, records, index):
        """0.5.1 (sldtree.sketch_dim_axes, NativeSketchDimImport): position dimensions and circle sizes matched from
        the geometry (older files keep only their text). Each is kept only when the sketch solves, no point moves and
        no radius changes; it is then named as in SOLIDWORKS (D3)."""
        def point(p):
            if p == "origin":
                return -1, 1
            geo = index.get(p[0])
            return (None, None) if geo is None else (geo, int(p[1]))
        for r in records:
            try:
                kind, value = r["kind"], float(r["value"])
                if kind == "Coincident":
                    (ga, pa), (gb, pb) = point(r["a"]), point(r["b"])
                    if ga is None or gb is None:
                        continue
                    constraint = Sketcher.Constraint(kind, ga, pa, gb, pb)
                elif kind in ("DistanceX", "DistanceY"):
                    (ga, pa), (gb, pb) = point(r["a"]), point(r["b"])
                    if ga is None or gb is None:
                        continue
                    constraint = Sketcher.Constraint(kind, ga, pa, gb, pb, value)
                else:
                    geo = index.get(r["a"][0])
                    if geo is None or not hasattr(sk.Geometry[geo], "Radius"):
                        continue
                    constraint = Sketcher.Constraint(kind, geo, value)
            except (KeyError, TypeError, ValueError, IndexError):
                continue
            before = self.geometry_points(sk)
            radii = [getattr(g, "Radius", None) for g in before[1]]
            try:
                identifier = sk.addConstraint(constraint)
            except Exception:
                self.note(sk.Label, "dimension not rebuilt", kind="sketch", name=r.get("name"))
                continue
            try:
                if (identifier >= 0 and sk.solve() == 0 and self.same_points(before, self.geometry_points(sk))
                        and all(a is None or abs(a - getattr(g, "Radius", a)) < 1e-7
                                for a, g in zip(radii, sk.Geometry))):
                    if r.get("name"):
                        sk.renameConstraint(identifier, r["name"])
                    continue
            except Exception:
                pass
            if identifier >= 0:
                sk.delConstraint(identifier)
            sk.Geometry = before[1]
            sk.solve()
            self.note(sk.Label, "dimension not rebuilt", kind="sketch", name=r.get("name"))

    @staticmethod
    def native_obround_constraints(sk, sketch, index):
        for (a, a_end), (b, b_end) in sketch["native_shared_endpoints"]:
            sk.addConstraint(Sketcher.Constraint("Coincident", index[a], a_end, index[b], b_end))
        for name, kind, segment, amount in sketch["native_obround_drivers"]:
            geo = index[segment]
            if kind == "Distance":
                constraint = Sketcher.Constraint("Distance", geo, 1, geo, 2, amount)
            else:
                constraint = Sketcher.Constraint(kind, geo, amount)
            sk.renameConstraint(sk.addConstraint(constraint), name)
        if sk.solve() != 0:
            raise ValueError("The original obround sketch constraints could not be solved")

    def native_circle_dimension(self, sk, sketch, index):
        drivers = sketch.get("native_circle_drivers")
        if drivers is None and "native_patch_radii" in sketch:
            drivers = [(name, segment, "Radius", amount) for name, segment, amount in sketch["native_patch_radii"]]
        if drivers is not None:
            for name, segment, kind, amount in drivers:
                curve = sk.Geometry[index[segment]]
                factor = 2 if kind == "Diameter" else 1
                if not isinstance(curve, Part.Circle) or abs(curve.Radius * factor - amount) > 1e-7:
                    raise ValueError("The native driving dimension no longer identifies its sketch circle")
                constraint = sk.addConstraint(Sketcher.Constraint(kind, index[segment], amount))
                sk.renameConstraint(constraint, name)
            if sk.solve() != 0:
                raise ValueError("The native driving circle dimensions could not be restored")
            return
        if len(index) != 1:
            return
        dimensions = [dim for dim in sketch.get("dimensions", []) if type(dim.get("driving")) is bool]
        if len(dimensions) != 1:
            return
        dimension = dimensions[0]
        segment_id, = index.values()
        curve = sk.Geometry[segment_id]
        if not isinstance(curve, Part.Circle):
            return
        amount = dimension["system_value"] * 1000
        kind = "Radius"
        if abs(curve.Radius - amount) > 1e-7:
            if not dimension.get("text", "").startswith("<MOD-DIAM>") or abs(2 * curve.Radius - amount) > 1e-7:
                return
            kind = "Diameter"

        before = self.geometry_points(sk)
        try:
            constraint_id = sk.addConstraint(Sketcher.Constraint(kind, segment_id, amount))
        except Exception:
            return
        try:
            if not dimension["driving"]:
                sk.setDriving(constraint_id, False)
            if sk.solve() == 0 and self.same_points(before, self.geometry_points(sk)):
                sk.renameConstraint(constraint_id, dimension["name"].split("@", 1)[0])
                return
        except Exception:
            pass
        sk.delConstraint(constraint_id)
        sk.Geometry = before[1]
        sk.solve()

    def native_rectangle_dimensions(self, sk, sketch, index):
        if len(index) != 4 or any(sk.getConstruction(i) for i in index.values()):
            return
        observed = [dim for dim in sketch.get("dimensions", ()) if dim.get("axis") in ("x", "y")]
        single_length = (len(observed) == 1 and observed[0].get("measure") == "Distance"
                         and "rectangle_equal_edges" in sketch and sketch.get("corner_on_origin"))
        if not single_length and sorted(dim["axis"] for dim in observed) != ["x", "y"]:
            return
        lines = {}
        for segment_id in index.values():
            edge = sk.Geometry[segment_id]
            if not isinstance(edge, Part.LineSegment):
                return
            delta = edge.EndPoint - edge.StartPoint
            if abs(delta.y) < 1e-8 and abs(delta.x) > 1e-8:
                lines.setdefault("x", []).append((segment_id, delta.x))
            elif abs(delta.x) < 1e-8 and abs(delta.y) > 1e-8:
                lines.setdefault("y", []).append((segment_id, delta.y))
            else:
                return

        for dim in observed:
            candidates = lines.get(dim["axis"], ())
            length = dim["system_value"] * 1000
            if len(candidates) != 2 or any(abs(abs(value) - length) > 1e-7 for _segment, value in candidates):
                return

        anchor = sketch.get("rectangle_anchor", {})
        if anchor.get("kind") == "external_vertex":
            from .body_transform import rotation_vertex_name

            stock = self.made[anchor["source"]]
            vertex = rotation_vertex_name(stock, anchor["point_mm"])
            width, = [dim for dim in observed if dim["axis"] == "x"]
            native_edge, first, last = width["edge_points"]
            point = (first, last)[width["point_ids"].index(anchor["point"])]
            sk.addExternal(stock.Name, vertex)
            sk.addConstraint(Sketcher.Constraint("Coincident", index[native_edge], point, -3, 1))
        elif anchor.get("kind") == "origin" and "endpoint" in anchor:
            segment, terminal = anchor["endpoint"]
            sk.addConstraint(Sketcher.Constraint("Coincident", index[segment], terminal, -1, 1))
        elif sketch.get("corner_on_origin"):
            segment, _ = lines["x"][0]
            edge = sk.Geometry[segment]
            for terminal, point in ((1, edge.StartPoint), (2, edge.EndPoint)):
                if point.Length < 1e-8:
                    sk.addConstraint(Sketcher.Constraint("Coincident", segment, terminal, -1, 1))
                    break

        for dim in observed:
            axis = dim["axis"]
            if "edge_points" in dim:
                edge, first, last = dim["edge_points"]
                segment = index[edge]
                delta = sk.getPoint(segment, last) - sk.getPoint(segment, first)
                length = delta.x if axis == "x" else delta.y
            else:
                segment, length = lines[axis][0]
                first, last = 1, 2
            before = self.geometry_points(sk)
            if single_length:
                constraint = Sketcher.Constraint("Distance", segment, first, segment, last, abs(length))
            else:
                constraint = Sketcher.Constraint("Distance" + axis.upper(), segment, first, segment, last, length)
            identifier = sk.addConstraint(constraint)
            if identifier < 0:
                continue
            try:
                if not dim["driving"]:
                    sk.setDriving(identifier, False)
                if sk.solve() == 0 and self.same_points(before, self.geometry_points(sk)):
                    sk.renameConstraint(identifier, dim["name"].split("@", 1)[0])
                    continue
            except Exception:
                pass
            sk.delConstraint(identifier)
            sk.Geometry = before[1]
            sk.solve()

        if "rectangle_equal_edges" in sketch:
            left, bottom = sketch["rectangle_equal_edges"]
            sk.addConstraint(Sketcher.Constraint("Equal", index[left], index[bottom]))

    def _slot_constraint(self, sketch, constraint, name=None):
        before = self.geometry_points(sketch)
        radii = [g.Radius for g in before[1] if hasattr(g, "Radius")]
        try:
            identifier = sketch.addConstraint(constraint)
        except Exception:
            return False
        if identifier < 0:
            return False
        try:
            if (sketch.solve() == 0 and self.same_points(before, self.geometry_points(sketch))
                    and all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(
                        radii, (g.Radius for g in sketch.Geometry if hasattr(g, "Radius")), strict=True))):
                if name:
                    sketch.renameConstraint(identifier, name)
                return True
        except Exception:
            pass
        sketch.delConstraint(identifier)
        sketch.Geometry = before[1]
        sketch.solve()
        return False

    def native_slot_dimensions(self, sketch, data, index):
        for slot in data.get("slots", ()):
            if not all(source in index for source in slot["boundary"]):
                continue
            cycle = [index[source] for source in slot["boundary"]]
            rails = [i for i in cycle if isinstance(sketch.Geometry[i], Part.LineSegment)]
            arcs = [i for i in cycle if isinstance(sketch.Geometry[i], Part.ArcOfCircle)]
            if len(rails) != 2 or len(arcs) != 2:
                continue
            for left, right in zip(cycle, cycle[1:]+cycle[:1], strict=True):
                self._slot_tangent(sketch, left, right)
            axis = index.get(slot["axis"])
            dimension_rail = rails[0]
            if axis is not None:
                spine = sketch.Geometry[axis]
                ends = (spine.StartPoint, spine.EndPoint)
                old_direction = [(i,c.Type) for i,c in enumerate(sketch.Constraints)
                                 if c.First == axis and c.Type in {"Horizontal", "Vertical"}]
                if len(old_direction) == 1:
                    sketch.delConstraint(old_direction[0][0])
                first_attachment = sketch.ConstraintCount
                for terminal, endpoint in enumerate(ends, 1):
                    center = min(arcs, key=lambda i: (sketch.Geometry[i].Center-endpoint).Length)
                    if not self._slot_constraint(
                            sketch, Sketcher.Constraint("Coincident", axis, terminal, center, 3)):
                        break
                if sketch.ConstraintCount == first_attachment + 2:
                    dimension_rail = axis
                else:
                    for identifier in range(sketch.ConstraintCount-1, first_attachment-1, -1):
                        sketch.delConstraint(identifier)
                    sketch.solve()
                    if len(old_direction) == 1:
                        self._slot_constraint(sketch, Sketcher.Constraint(old_direction[0][1], axis))
            if slot.get("origin_midpoint"):
                self._slot_constraint(sketch, Sketcher.Constraint("Symmetric", arcs[0], 3, arcs[1], 3, -1, 1))
            for role, native in slot["dimensions"].items():
                amount = native["system_value"]*1000
                if role == "overall":
                    if axis is not None and dimension_rail == axis:
                        self._slot_length(sketch, axis, arcs, amount, native["name"])
                elif role == "span":
                    self._slot_constraint(sketch, Sketcher.Constraint("Distance", dimension_rail, amount), native["name"])
                elif role in {"radius", "diameter"}:
                    self._slot_constraint(sketch, Sketcher.Constraint(role.capitalize(), arcs[0], amount), native["name"])

    def _slot_length(self, sketch, axis, arcs, amount, name):
        first, second = (sketch.Geometry[i] for i in arcs)
        direction = second.Center - first.Center
        direction.normalize()
        extent = sketch.addGeometry(Part.LineSegment(first.Center - direction*first.Radius,
                                                      second.Center + direction*second.Radius), True)
        constraints = [Sketcher.Constraint("PointOnObject", extent, terminal, reference)
                       for terminal, arc in enumerate(arcs, 1) for reference in (axis, arc)]
        accepted = all(self._slot_constraint(sketch, relation) for relation in constraints)
        if not accepted or not self._slot_constraint(sketch, Sketcher.Constraint("Distance", extent, amount), name):
            sketch.delGeometry(extent)
            sketch.solve()

    def infer_tangents(self, sk):
        """SOLIDWORKS adds a Tangent relation where a line runs smoothly into an arc, or one arc into another
        (a slot end, a rounded corner, a sketch fillet). The 2025 files' relations are not read, and
        auto_relations only joins the ends. Each such smooth joint's Coincident becomes an endpoint Tangent, kept
        only if the sketch does not move (as _slot_tangent does). A joint between two lines is left alone."""
        joints = []
        for c in sk.Constraints:
            if c.Type != "Coincident" or c.First < 0 or c.Second < 0 or c.FirstPos not in (1, 2) \
                    or c.SecondPos not in (1, 2):
                continue
            joints.append((c.First, c.Second))
        made = 0
        for a, b in joints:
            try:
                ga, gb = sk.Geometry[a], sk.Geometry[b]
                if sk.getConstruction(a) or sk.getConstruction(b):
                    continue
                if not any(isinstance(g, Part.ArcOfCircle) for g in (ga, gb)):
                    continue
                if any(c.Type == "Tangent" and {c.First, c.Second} == {a, b} for c in sk.Constraints):
                    continue                # already tangent (a stored relation that was kept)
                if not all(isinstance(g, (Part.LineSegment, Part.ArcOfCircle)) for g in (ga, gb)):
                    continue
                shared = [p for p in (ga.StartPoint, ga.EndPoint)
                          if (p - gb.StartPoint).Length < 1e-6 or (p - gb.EndPoint).Length < 1e-6]
                if len(shared) != 1:
                    continue
                p = shared[0]

                def direction(g):
                    if isinstance(g, Part.LineSegment):
                        d = g.EndPoint - g.StartPoint
                    else:
                        r = p - g.Center
                        d = V(-r.y, r.x, 0)
                    return d.normalize() if d.Length > 1e-12 else None
                da, db = direction(ga), direction(gb)
                if da is None or db is None or abs(da.cross(db).z) > 1e-7:
                    continue
                self._slot_tangent(sk, a, b)
                if any(c.Type == "Tangent" and {c.First, c.Second} == {a, b} for c in sk.Constraints):
                    made += 1
            except Exception:
                continue
        return made

    def infer_relations(self, sk, tol=1e-7, *, infer_origin_midpoint=True):
        """More of SOLIDWORKS' automatic relations, read off the exact geometry (the 2025 files' own relations
        are not decoded): Perpendicular where two lines meet at a right angle (not an already horizontal +
        vertical pair), Concentric arcs/circles, Equal radius between arcs of the same radius (sketch fillets,
        slot ends), and Midpoint where a line end or the sketch origin sits on another line's middle. Each is
        added only when exact within tol, and kept only when the sketch solves without moving, with no
        redundant or conflicting constraint (_slot_constraint)."""
        geo = list(sk.Geometry)
        live = [i for i in range(len(geo)) if not sk.getConstruction(i)]
        lines = [i for i in live if isinstance(geo[i], Part.LineSegment)]
        rounds = [i for i in live if isinstance(geo[i], (Part.Circle, Part.ArcOfCircle))]
        axis = {}
        for c in sk.Constraints:
            if c.Type in ("Horizontal", "Vertical") and c.First >= 0:
                axis[c.First] = c.Type
        joined = set()
        for c in sk.Constraints:
            if c.Type in ("Coincident", "Tangent") and c.First >= 0 and c.Second >= 0:
                joined.add(frozenset((c.First, c.Second)))
        made = {"perpendicular": 0, "concentric": 0, "equal": 0, "midpoint": 0}

        def add(kind, con):
            if self._slot_constraint(sk, con):
                made[kind] += 1
        # perpendicular corners
        for k, a in enumerate(lines):
            for b in lines[k + 1:]:
                if frozenset((a, b)) not in joined or {axis.get(a), axis.get(b)} == {"Horizontal", "Vertical"}:
                    continue
                da, db = geo[a].EndPoint - geo[a].StartPoint, geo[b].EndPoint - geo[b].StartPoint
                if da.Length < tol or db.Length < tol:
                    continue
                if abs(da.dot(db)) <= tol * da.Length * db.Length:
                    add("perpendicular", Sketcher.Constraint("Perpendicular", a, b))
        # concentric, then equal radius between arcs
        def centre(i):
            return geo[i].Center
        done = set()
        for k, a in enumerate(rounds):
            for b in rounds[k + 1:]:
                if (centre(a) - centre(b)).Length <= tol and b not in done:
                    add("concentric", Sketcher.Constraint("Coincident", a, 3, b, 3))
                    done.add(b)
        arcs = [i for i in rounds if isinstance(geo[i], Part.ArcOfCircle)]
        groups = {}
        for i in arcs:
            key = next((r for r in groups if abs(r - geo[i].Radius) <= tol), geo[i].Radius)
            groups.setdefault(key, []).append(i)
        for members in groups.values():
            for other in members[1:]:
                if (centre(members[0]) - centre(other)).Length <= tol:
                    continue    # concentric and same radius: one arc continues the other
                add("equal", Sketcher.Constraint("Equal", members[0], other))
        # midpoints: a line end, or the origin, at another line's middle (not one of its ends)
        for a in lines:
            m = (geo[a].StartPoint + geo[a].EndPoint) * 0.5
            if (geo[a].EndPoint - geo[a].StartPoint).Length <= tol:
                continue
            if m.Length <= tol:
                if not infer_origin_midpoint:
                    continue
                add("midpoint", Sketcher.Constraint("Symmetric", a, 1, a, 2, -1, 1))
                continue
            for b in lines:
                if b == a:
                    continue
                for pos, q in ((1, geo[b].StartPoint), (2, geo[b].EndPoint)):
                    if (q - m).Length <= tol:
                        add("midpoint", Sketcher.Constraint("Symmetric", a, 1, a, 2, b, pos))
        return made

    def _slot_tangent(self, sketch, left, right):
        first, second = sketch.Geometry[left], sketch.Geometry[right]
        points = [(i,j) for i,a in enumerate((first.StartPoint,first.EndPoint),1)
                  for j,b in enumerate((second.StartPoint,second.EndPoint),1) if (a-b).Length < 1e-6]
        if len(points) != 1:
            return
        first_pos, second_pos = points[0]
        operands = {(left,first_pos), (right,second_pos)}
        old = [i for i,c in enumerate(sketch.Constraints) if c.Type == "Coincident"
               and {(c.First,c.FirstPos), (c.Second,c.SecondPos)} == operands]
        if len(old) != 1:
            return
        sketch.delConstraint(old[0])
        if not self._slot_constraint(sketch, Sketcher.Constraint("Tangent", left,first_pos,right,second_pos)):
            sketch.addConstraint(Sketcher.Constraint("Coincident", left,first_pos,right,second_pos))
            sketch.solve()

    @staticmethod
    def segment(seg):
        k = seg["kind"]
        p = lambda a: V(a[0], a[1], 0)  # noqa: E731  sketch coordinates (z = 0)
        try:
            if k == "line":
                return Part.LineSegment(p(seg["start"]), p(seg["end"]))
            if k == "arc":
                c = p(seg["center"])
                if seg.get("full_circle"):
                    return Part.Circle(c, V(0, 0, 1), seg["radius"])
                a, b = p(seg["start"]), p(seg["end"])
                if seg.get("direction", 1) < 0:
                    a, b = b, a
                a0 = math.atan2(a.y - c.y, a.x - c.x)
                a1 = math.atan2(b.y - c.y, b.x - c.x)
                while a1 <= a0:
                    a1 += 2 * math.pi
                return Part.ArcOfCircle(Part.Circle(c, V(0, 0, 1), seg["radius"]), a0, a1)
            if k == "ellipse":
                c, M, m = p(seg["center"]), p(seg["major"]), p(seg["minor"])
                e = Part.Ellipse(M, m, c)
                a = e.parameter(p(seg["start"]))
                b = e.parameter(p(seg["end"]))
                if abs(a - b) < 1e-9:
                    return e
                while b <= a:
                    b += 2 * math.pi
                return Part.ArcOfEllipse(e, a, b)
            if k == "spline":
                pts = [p(q) for q in seg["through_points"]]
                if len(pts) < 2:
                    return None
                bs = Part.BSplineCurve()
                bs.interpolate(pts)
                return bs
        except Exception:
            return None
        return None

    def api_relations(self, sk, s, index):
        """SOLIDWORKS sketch relations as FreeCAD constraints. Each relation is
        {"sw_type": swConstraintType_e number (or "type": name), "entities": [...]}; an entity is
          - an int: a whole segment (its "index" in s["segments"]),
          - [segment, pos] or {"segment": i, "pos": p}: a point of it, p = "start"/1, "end"/2, "center"/3,
          - {"point": i}: a point of s["points"] that lies on a segment end or centre,
          - "origin" (or -1 in the point forms): the sketch origin.
        A relation that cannot be expressed, or that would move the sketch, is left out (as before)."""
        cons = self.relation_constraints(sk, s, index)
        # Two lines drawn on one another get the same relation twice (vertical, for example). While one relation too
        # many is in the sketch, FreeCAD refuses every relation of the file.
        while cons and sk.solve() == -2 and sk.RedundantConstraints:
            sk.delConstraint(max(sk.RedundantConstraints) - 1)
        for c in cons:
            before = self.geometry_points(sk)
            try:
                k = sk.addConstraint(c)
            except Exception:
                continue
            try:
                ok = sk.solve() == 0 and self.same_points(before, self.geometry_points(sk))
            except Exception:
                ok = False
            if not ok:                      # a relation read wrongly would move the sketch
                sk.delConstraint(k)
                sk.Geometry = before[1]
                sk.solve()
        # Drop any constraint that leaves the sketch conflicting
        while sk.solve() not in (0,) and sk.ConstraintCount:
            sk.delConstraint(sk.ConstraintCount - 1)

    POS = {"start": 1, "end": 2, "center": 3, "centre": 3, "mid": 3, 1: 1, 2: 2, 3: 3}

    def _relation_entity(self, sk, s, index, e):
        """("seg", geo) for a whole segment, ("pt", geo, pos) for a point, None if unknown."""
        if e == "origin":
            return ("pt", -1, 1)
        if isinstance(e, bool):
            return None
        if isinstance(e, int):
            g = index.get(e)
            return ("seg", g) if g is not None else None
        seg = pos = None
        if isinstance(e, (list, tuple)) and len(e) == 2:
            seg, pos = e
        elif isinstance(e, dict) and "segment" in e:
            seg, pos = e["segment"], e.get("pos")
        elif isinstance(e, dict) and "point" in e:
            pts = {p.get("index"): p.get("at") for p in s.get("points") or ()}
            at = pts.get(e["point"])
            if at is None:
                return None
            q = V(at[0], at[1], 0)
            if q.Length < 1e-9:
                return ("pt", -1, 1)
            for geo in index.values():
                for k in (1, 2, 3):
                    try:
                        if (sk.getPoint(geo, k) - q).Length < 1e-7:
                            return ("pt", geo, k)
                    except Exception:
                        continue
            return None
        if seg in (-1, "origin"):
            return ("pt", -1, 1)
        geo = index.get(seg)
        k = self.POS.get(pos)
        if geo is None or k is None:
            return None
        if k in (1, 2):
            # SOLIDWORKS' start/end of an arc need not be FreeCAD's (FreeCAD arcs run counter-clockwise):
            # take the FreeCAD end that sits where the file's end point is
            data = next((g for g in s.get("segments") or () if g.get("index") == seg), None)
            want = data.get("start" if k == 1 else "end") if data else None
            if want is not None:
                q = V(want[0], want[1], 0)
                try:
                    if (sk.getPoint(geo, k) - q).Length > 1e-7 and (sk.getPoint(geo, 3 - k) - q).Length <= 1e-7:
                        k = 3 - k
                except Exception:
                    pass
        return ("pt", geo, k)

    def relation_constraints(self, sk, s, index):
        out = []
        for r in s.get("relations", []) or ():
            t = SW_RELATIONS.get(r.get("sw_type"), r.get("type") or "other")
            ents = [self._relation_entity(sk, s, index, e) for e in r.get("entities", [])]
            if any(e is None for e in ents) or not ents:
                continue
            segs = [e[1] for e in ents if e[0] == "seg"]
            pts = [e[1:] for e in ents if e[0] == "pt"]
            C = Sketcher.Constraint
            try:
                if t in ("horizontal", "vertical", "horizontal_points", "vertical_points"):
                    kind = "Horizontal" if t.startswith("horizontal") else "Vertical"
                    if len(segs) == 1 and not pts:
                        out.append(C(kind, segs[0]))
                    elif len(pts) == 2 and not segs:
                        out.append(C(kind, pts[0][0], pts[0][1], pts[1][0], pts[1][1]))
                elif t in ("coincident", "merge_points"):
                    if len(pts) == 2:
                        out.append(C("Coincident", pts[0][0], pts[0][1], pts[1][0], pts[1][1]))
                    elif len(pts) == 1 and len(segs) == 1:
                        out.append(C("PointOnObject", pts[0][0], pts[0][1], segs[0]))
                elif t == "tangent" and len(segs) == 2:
                    out.append(C("Tangent", segs[0], segs[1]))
                elif t == "parallel" and len(segs) == 2:
                    out.append(C("Parallel", segs[0], segs[1]))
                elif t == "perpendicular" and len(segs) == 2:
                    out.append(C("Perpendicular", segs[0], segs[1]))
                elif t == "colinear" and len(segs) == 2:
                    # FreeCAD has no collinear: parallel, and one end of the second on the first
                    out.append(C("Parallel", segs[0], segs[1]))
                    out.append(C("PointOnObject", segs[1], 1, segs[0]))
                elif t in ("same_length", "equal_radius") and len(segs) == 2:
                    out.append(C("Equal", segs[0], segs[1]))
                elif t in ("concentric", "coradial"):
                    centres = [(g, 3) for g in segs] + pts
                    if len(centres) == 2:
                        out.append(C("Coincident", centres[0][0], centres[0][1], centres[1][0], centres[1][1]))
                        if t == "coradial" and len(segs) == 2:
                            out.append(C("Equal", segs[0], segs[1]))
                elif t == "midpoint" and len(pts) == 1 and len(segs) == 1:
                    out.append(C("Symmetric", segs[0], 1, segs[0], 2, pts[0][0], pts[0][1]))
                elif t == "symmetric" and len(pts) == 2 and len(segs) == 1:
                    out.append(C("Symmetric", pts[0][0], pts[0][1], pts[1][0], pts[1][1], segs[0]))
                elif t == "symmetric" and len(segs) == 3:
                    out.extend(self._symmetric_curves(sk, *segs))
                elif t == "intersection" and len(pts) == 1 and len(segs) == 2:
                    out.append(C("PointOnObject", pts[0][0], pts[0][1], segs[0]))
                    out.append(C("PointOnObject", pts[0][0], pts[0][1], segs[1]))
                elif t == "on_edge" and len(pts) == 1 and len(segs) == 1:
                    out.append(C("PointOnObject", pts[0][0], pts[0][1], segs[0]))
                elif t == "fix":
                    out.extend(C("Block", g) for g in segs)
            except Exception:
                continue
        return out

    @staticmethod
    def _symmetric_curves(sk, a, b, axis):
        """Two whole curves symmetric about a line: their centres and equal radii, or the ends that mirror each other."""
        line, one, two = sk.Geometry[axis], sk.Geometry[a], sk.Geometry[b]
        way = line.EndPoint - line.StartPoint
        def mirrored(p):
            foot = line.StartPoint + way * ((p - line.StartPoint).dot(way) / way.dot(way))
            return foot * 2 - p
        C = Sketcher.Constraint
        if hasattr(one, "Radius") and hasattr(two, "Radius"):
            return [C("Symmetric", a, 3, b, 3, axis), C("Equal", a, b)]
        return [C("Symmetric", a, i, b, k, axis) for i in (1, 2) for k in (1, 2)
                if (mirrored(sk.getPoint(a, i)) - sk.getPoint(b, k)).Length < 1e-6]

    # ------------------------------------------------------ sketch regions
    # SolidWorks extrudes the regions a sketch encloses: lines may end on a circle without
    # trimming it, and a feature may use only some contours ("Sketch1<3>"). The file does not
    # say which ones, so the regions are found here and chosen against the exact solid.
    @staticmethod
    def profile_edges(sk):
        return [g.toShape() for i, g in enumerate(sk.Geometry) if not sk.getConstruction(i)]

    def _closed_loops_only(self, sk):
        """r110: the sketch is closed contours only, each closed on its own: every end point is shared by exactly
        two edges (full circles have none). Only then does r107 take every region: robotlink2 Sketch1 (a slot
        outline and two circles) is; 6.Lower block Boss-Extrude3 and pillar Cut-Extrude1 (lines ending on other
        edges, regions chosen by r105: 0.0 %) are not (r107: 69.9 % and 8.3 %).
        r112: a line end that touches a circle or arc TANGENTLY counts as joined (robotlink2: the slot lines
        y = +-10 end on the r10 circles with no shared vertex; r110 sent it back to 30.8 %). pillar's lines cross
        its circle (not tangent) and Lower block has three edges at a point: both still choose."""
        ends = {}
        lines, rounds = [], []
        try:
            for e in self.profile_edges(sk):
                vs = list(e.Vertexes)
                curve = type(getattr(e, "Curve", None)).__name__
                if curve == "Circle":
                    rounds.append(e)
                if len(vs) < 2:
                    continue          # a full circle or ellipse
                if curve in ("Line", "LineSegment"):
                    lines.append((vs[0].Point, vs[1].Point))
                for v in vs:
                    p = v.Point
                    key = (round(p.x, 5), round(p.y, 5), round(p.z, 5))
                    ends[key] = ends.get(key, 0) + 1
        except Exception:
            return False
        loose = {k for k, n in ends.items() if n != 2}
        if loose and os.environ.get("FW_ALL_REGIONS_TANGENT", "1") != "0":
            for p0, p1 in lines:
                for p, q in ((p0, p1), (p1, p0)):
                    key = (round(p.x, 5), round(p.y, 5), round(p.z, 5))
                    if key not in loose or ends.get(key) != 1:
                        continue
                    d = q - p
                    for c in rounds:
                        try:
                            cen, r = c.Curve.Center, float(c.Curve.Radius)
                            rad = p - cen
                            if abs(rad.Length - r) > 1e-6 * max(1.0, r):
                                continue
                            if abs(rad.dot(d)) <= 1e-6 * max(rad.Length * d.Length, 1e-12):
                                loose.discard(key)      # tangent touch: joined
                                break
                        except Exception:
                            continue
        return not loose

    def face_ok(self, sk):
        """True if FreeCAD can use the sketch as it is: closed wires that do not cross."""
        wires = [Part.Wire(es) for es in Part.sortEdges(self.profile_edges(sk))]
        if not wires or not all(w.isClosed() for w in wires):
            return False
        for i in range(len(wires)):
            for j in range(i + 1, len(wires)):
                if wires[i].distToShape(wires[j])[0] < 1e-7:
                    return False
        return True

    def sketch_regions(self, sk):
        kept = (sk.Name, sk.ID)  # a sketch made after a trial copy was deleted gets its name again (AX108B Sketch15)
        if kept in self.regions:
            return self.regions[kept]
        edges = self.profile_edges(sk)
        maybe = self.__dict__.get("_maybe_solid", {}).get(sk.Name, ())
        if maybe and os.environ.get("FW_MAYBE_SOLID", "1") != "0":
            # r89: lines the reader made construction only by its count rule bound regions too (paddle: the big
            # outline had no region without (-7, 18)-(-0.06, 30.02); 72.8 %). A region they split off is kept only
            # when the stored solid has material there (choose_regions), and kept neighbours are fused again.
            edges = edges + [sk.Geometry[i].toShape() for i in maybe if i < len(sk.Geometry)]
        faces = []
        if edges:
            bb = Part.Compound(edges).BoundBox
            m = 0.1 * bb.DiagonalLength + 1.0
            x0, y0, x1, y1 = bb.XMin - m, bb.YMin - m, bb.XMax + m, bb.YMax + m
            frame = Part.makePolygon([V(x0, y0, 0), V(x1, y0, 0), V(x1, y1, 0), V(x0, y1, 0), V(x0, y0, 0)])
            try:
                split, _ = Part.Face(frame).generalFuse(edges)
                faces = [fc for fc in split.Faces if fc.distToShape(frame)[0] > 1e-7]
            except Exception:
                faces = []
        self.regions[kept] = faces
        return faces

    @staticmethod
    def _empty_by_mistake(shape, col, got):
        """True when shape & col came out empty although a vertex of shape lies inside col: OpenCascade 8 returns
        such wrong empty commons where faces coincide (saddle: the base plate under its own sketch's prism)."""
        if got > 1e-9:
            return False
        try:
            solids = col.Solids or [col]
            for v in shape.Vertexes[:400]:
                if any(c.isInside(v.Point, 1e-6, False) for c in solids):
                    return True
        except Exception:
            return True
        return False

    def _floor_order(self, variants, tie):
        """Likeliest first (FW_DEPTH_FLOOR_ORDER): variants sorted by their score floor, so the best is
        usually built first and the floor skips the rest. Only where the tie is exact (no up-to ends): there the
        earliest-wins rule only ever picks between identical shapes, which _same_cut_variants already took
        out, so the order cannot change the winner. The floors are kept for try_variants."""
        pre = self.__dict__.get("_pre_floor")
        if pre is None or len(variants) < 3 or tie > 1e-9 or os.environ.get("FW_DEPTH_FLOOR_ORDER", "1") == "0":
            return variants
        floors = {}
        for v in variants:
            try:
                floors[v] = pre(v)
            except Exception:
                floors[v] = 0.0
        self._pre_floor = lambda v: floors[v] if v in floors else pre(v)
        return sorted(variants, key=lambda v: floors[v])

    def _boss_past_floor(self, f, sk):
        """For a boss search: a lower bound of a variant's score before it is built (FW_DEPTH_PAST_STORED).

        The score counts material the file lacks twice. A straight boss of profile area A over [a, b] along the
        sketch normal adds A x (b - a) of material, of which at most the stored solid's material inside the
        profile's prism over [a, b] is in the file; the rest is extra whatever the tip holds. The stored
        solid's column under the profile is cut once per search, each variant's slab of it is one small
        boolean. try_variants skips a variant whose floor cannot beat the best so far. Tapers and up-to ends
        get no floor (0). Sketches whose regions are chosen per variant use the smallest region's area and
        every region's column, which only lowers the floor."""
        if os.environ.get("FW_DEPTH_PAST_STORED", "1") == "0" or self.ref is None:
            return None
        if f.get("end") in ("up_to_surface", "through_next") and os.environ.get("FW_UPTO_OVERSHOOT", "1") != "0":
            # depthprune r2 (F1): the up-to check after the search reads the score of every shorter length the
            # search tried; a length skipped here would change what it keeps (clamp Extrude2 ended on 4.0, not 6.0).
            # uptofloor (FW_UPTO_FLOOR_REDO): the floor stays on, and try_variants runs the whole search again
            # without it when it skipped a length shorter than the winner
            if os.environ.get("FW_UPTO_FLOOR_REDO", "1") == "0":
                return None
            self._upto_redo = True
        try:
            inv = sk.Placement.inverse()
            refl = self.ref.transformed(inv.toMatrix())
            zb = refl.BoundBox
            lo, hi = zb.ZMin - 1.0, zb.ZMax + 1.0
            if self.needs_regions(sk):
                faces = list(self.sketch_regions(sk))
                area = min(fc.Area for fc in faces) if faces else 0.0
            else:
                wires = [Part.Wire(es) for es in Part.sortEdges(self.profile_edges(sk))]
                faces = Part.makeFace(wires, "Part::FaceMakerBullseye").Faces
                area = sum(fc.Area for fc in faces)
            if not area > 0:
                return None
            col = Part.Compound([fc.extrude(V(0, 0, hi - lo)).translated(V(0, 0, lo)) for fc in faces])
            refcol = common_shape(refl, col)
            if self._empty_by_mistake(refl, col, refcol.Volume):
                return None
            bb = refcol.BoundBox if refcol.Volume > 1e-12 else None
            tip = self.tip_shape()
            if tip is None or tip.isNull() or abs(tip.Volume) < 1e-12:
                tip_vol = c_tip = 0.0
                tip = None
            else:
                tip_vol = abs(tip.Volume)
                c_tip = min(self._checked_common(tip), tip_vol, self.ref_vol)
            # FW_DEPTH_FLOOR_TIGHT: what the tip already covers under the sketch adds neither extra nor common
            # (r.b.1 rib: the loose floor sat ~0.1 % under every length's score, so none was skipped)
            ucol = gain = None
            if os.environ.get("FW_DEPTH_FLOOR_TIGHT", "1") != "0":
                tipl = tip.transformed(inv.toMatrix()) if tip is not None else None
                tipcol = common_shape(tipl, col) if tipl is not None else None
                if tipl is not None and self._empty_by_mistake(tipl, col, tipcol.Volume):
                    return None
                if tipcol is not None and tipcol.Volume > 1e-12:
                    if refcol.Volume > 1e-12 and _slow_faces(refcol) and _slow_faces(tipcol):
                        # two shells of nearly equal cones: OCC never came back from the fuse (SyringePart1
                        # Boss-Extrude3). Without it in time, the loose floor below serves
                        from .cut_in_time import joined
                        ucol, gain = joined(refcol, tipcol, 10) or (None, None)
                    else:
                        ucol = refcol.fuse(tipcol) if refcol.Volume > 1e-12 else tipcol
                        gain = refcol.cut(tipcol) if refcol.Volume > 1e-12 else None
                else:
                    ucol, gain = refcol, refcol
                ubb = ucol.BoundBox if ucol is not None and ucol.Volume > 1e-12 else None
        except Exception:
            return None

        def floor(var):
            cut, rev, mode, start = var[:4]
            if cut or (len(var) > 4 and var[4]) or (isinstance(mode, str) and mode.startswith(("up_to", "through_all"))) \
                    or mode in ("two_up_to_first", "two_up_to_next"):
                # a Pad "through all" is not a length FreeCAD runs out to (table Extrude2): no floor
                return 0.0
            a, b = self.interval(cut, rev, mode, f)
            shift = start if b > 0 else -start
            a, b = a + shift, b + shift
            if ucol is not None:
                covered = added = 0.0
                if ubb is not None and b > ubb.ZMin and a < ubb.ZMax:
                    covered = slab_volume(ucol, ubb, a, b)
                    added = slab_volume(gain, ubb, a, b) if gain is not None and gain.Volume > 1e-12 else 0.0
                extra = (tip_vol - c_tip) + max(area * (b - a) - covered, 0.0)
                missing = max(self.ref_vol - c_tip - added, 0.0)
                return (2.0 * extra + missing) * (1 - 1e-6) - 2e-6 * self.ref_vol
            inside = 0.0
            if bb is not None and b > bb.ZMin and a < bb.ZMax:
                inside = slab_volume(refcol, bb, a, b)
            # extra: the boss's own material outside the stored solid, or the tip's, whichever is more;
            # missing: the most the boss can add to the common is the stored solid's column slab
            extra = max(area * (b - a) - inside, tip_vol - c_tip, 0.0)
            missing = max(self.ref_vol - c_tip - inside, 0.0)
            return (2.0 * extra + missing) * (1 - 1e-6) - 2e-6 * self.ref_vol
        return floor

    def _cut_floor(self, f, sk):
        """For a cut search: a lower bound of a variant's score before it is built (FW_DEPTH_PAST_STORED).

        A Pocket keeps the tip outside its prism. With T the tip and S the stored solid inside the column
        under every sketch region, a variant over [a, b] can at most remove the slab of T outside S (extra
        it takes away) and removes at least, when the profile is the whole sketch, the slab of T inside S
        (material it wrongly takes). One boolean pair per search, two small slab booleans per variant."""
        if os.environ.get("FW_DEPTH_PAST_STORED", "1") == "0" or self.ref is None:
            return None
        try:
            tip = self.tip_shape()
            faces = list(self.sketch_regions(sk))
            if tip is None or tip.isNull() or not faces:
                return None
            exact = not self.needs_regions(sk)
            if exact:
                wires = [Part.Wire(es) for es in Part.sortEdges(self.profile_edges(sk))]
                faces = Part.makeFace(wires, "Part::FaceMakerBullseye").Faces or faces
            inv = sk.Placement.inverse()
            tipl = tip.transformed(inv.toMatrix())
            zb = tipl.BoundBox
            lo, hi = zb.ZMin - 1.0, zb.ZMax + 1.0
            col = Part.Compound([fc.extrude(V(0, 0, hi - lo)).translated(V(0, 0, lo)) for fc in faces])
            tcol = common_shape(tipl, col)
            if self._empty_by_mistake(tipl, col, tcol.Volume):
                return None
            trcol = common_shape(tcol, self.ref.transformed(inv.toMatrix())) if tcol.Volume > 1e-12 else None
            tip_vol = abs(tip.Volume)
            c_tip = min(self._checked_common(tip), tip_vol, self.ref_vol)
            bb = tcol.BoundBox if tcol.Volume > 1e-12 else None
        except Exception:
            return None

        def slab_vol(shape, a, b):
            if shape is None or bb is None or b <= bb.ZMin or a >= bb.ZMax:
                return 0.0
            return slab_volume(shape, bb, a, b)

        def floor(var):
            cut, rev, mode, start = var[:4]
            if not cut or (len(var) > 4 and var[4]) or (isinstance(mode, str) and mode.startswith("up_to")) \
                    or mode in ("two_up_to_first", "two_up_to_next"):
                return 0.0
            a, b = self.interval(cut, rev, mode, f)
            shift = start if b > 0 else -start
            a, b = a + shift, b + shift
            t_in, tr_in = slab_vol(tcol, a, b), slab_vol(trcol, a, b)
            extra = max(tip_vol - c_tip - max(t_in - tr_in, 0.0), 0.0)
            missing = max(self.ref_vol - c_tip + (tr_in if exact else 0.0), 0.0)
            return (2.0 * extra + missing) * (1 - 1e-6) - 2e-6 * self.ref_vol
        return floor

    def _same_cut_variants(self, f, sk, variants):
        """Drop cut variants that remove exactly the material an earlier one removes (FW_DEPTH_SAME_CUT).

        A Pocket only takes away tip material inside its profile's prism. All the sketch's regions together
        cover any profile the variants use, so the tip's material inside that footprint (one boolean per
        search) cut by each variant's slab along the sketch normal tells which variants remove the same
        material: depths that end in the same gap between material layers, and every depth the way with no
        material at all. Those build the same shape and score the same; the earliest wins a tie anyway, so
        only the earliest of each is built. Up-to ends and tapers are always kept."""
        if os.environ.get("FW_DEPTH_SAME_CUT", "1") == "0" or len(variants) < 2:
            return variants
        if not all(v[0] for v in variants):
            return variants
        try:
            tip = self.tip_shape()
            faces = list(self.sketch_regions(sk))
            if tip is None or not faces or tip.isNull():
                return variants
            inv = sk.Placement.inverse()
            tipl = tip.transformed(inv.toMatrix())
            bb = Part.Compound(faces).BoundBox
            zb = tipl.BoundBox
            lo, hi = zb.ZMin - 1.0, zb.ZMax + 1.0
            foot = Part.makeBox(bb.XLength + 2e-3, bb.YLength + 2e-3, hi - lo, V(bb.XMin - 1e-3, bb.YMin - 1e-3, lo))
            regs = Part.Compound([fc.extrude(V(0, 0, hi - lo)).translated(V(0, 0, lo)) for fc in faces])
            mat = common_shape(common_shape(tipl, foot), regs) if len(faces) > 1 else common_shape(tipl, regs)
            vol0 = mat.Volume
            # ends that lie on a flat face of that material leave coplanar faces whose booleans differ by a
            # hair from a cut ending in the gap: such variants always stay (base plate "air hole": 5.36 to the
            # floor vs through all)
            levels = [fc.Surface.Position.z for fc in mat.Faces
                      if type(fc.Surface).__name__ == "Plane" and abs(abs(fc.Surface.Axis.z) - 1) < 1e-9]
        except Exception:
            return variants
        tol = 1e-9 * max(self.ref_vol, 1.0)
        out, seen, dropped = [], {}, 0
        for var in variants:
            cut, rev, mode, start = var[:4]
            key = None
            if not (len(var) > 4 and var[4]) and not (isinstance(mode, str) and mode.startswith("up_to")) \
                    and mode not in ("two_up_to_first", "two_up_to_next"):
                try:
                    a, b = self.interval(cut, rev, mode, f)
                    shift = start if b > 0 else -start
                    a, b = a + shift, b + shift
                    if any(abs(e - z) < 1e-6 for e in (a, b) for z in levels):
                        raise ValueError("ends on a face")
                    a, b = max(a, lo), min(b, hi)
                    if vol0 <= tol:
                        # no material found under the sketch: OpenCascade 8 can return a wrong empty common,
                        # so nothing is merged on it
                        raise ValueError("no material")
                    if b <= a:
                        key = ("none",)
                    else:
                        piece = common_shape(mat, Part.makeBox(bb.XLength + 2, bb.YLength + 2, b - a,
                                                        V(bb.XMin - 1, bb.YMin - 1, a)))
                        v = piece.Volume
                        if v <= tol:
                            raise ValueError("empty piece")   # a wrong empty common must not merge variants
                        else:
                            pb = piece.BoundBox
                            key = (round(v / tol), round(piece.Area, 6), round(pb.ZMin, 6), round(pb.ZMax, 6),
                                   round(pb.XMin, 6), round(pb.XMax, 6), round(pb.YMin, 6), round(pb.YMax, 6))
                except Exception:
                    key = None
            if key is not None and key in seen:
                dropped += 1
                continue
            if key is not None:
                seen[key] = var
            out.append(var)
        if dropped:
            self.__dict__.setdefault("same_cut_skipped", {})[f["name"]] = dropped
            if os.environ.get("FW_TREE_TRACE"):
                print("SAMECUT %s %d -> %d" % (f["name"], len(variants), len(out)), flush=True)
        return out

    def needs_regions(self, sk):
        return sk.Label in self.contour_sketches or not self.face_ok(sk)

    def interval(self, cut, rev, mode, f):
        """Where the extrusion lies along the sketch normal, as FreeCAD builds it."""
        big = 2 * self.scale
        if isinstance(mode, tuple):     # ("two", second length): a second side read off the exact shape
            mode, f = mode[0], {**f, "depth2": mode[1]}
        if isinstance(mode, float):
            a, b = 0.0, mode
        elif mode == "mid_plane":
            a, b = -f["depth"] / 2, f["depth"] / 2
        elif mode == "two":
            a, b = -f.get("depth2", f["depth"]), f["depth"]
        elif mode in ("through_all", "up_to_next"):
            a, b = 0.0, big
        elif mode == "blind_then_through_all":
            a, b = -big, f["depth"]
        elif mode == "through_all_then_blind":
            a, b = -f["depth2"], big
        elif mode in ("two_up_to_first", "two_up_to_next"):     # the second side stops at the solid before it
            a, b = 0.0, f["depth"]
        elif mode == "through_all_both":
            a, b = -big, big
        elif mode == "up_to_offset":
            a, b = 0.0, f["end_length"]
        elif mode == "up_to_named" and f.get("_named_reach"):
            a, b = 0.0, abs(f["_named_reach"])
        elif mode in ("up_to_first", "up_to_face", "up_to_curved", "up_to_named", "up_to_sheet") or (
                isinstance(mode, str) and mode.startswith("up_to_plane:")):  # stops at a face (r114: a plane) ahead
            a, b = 0.0, big
        else:
            a, b = 0.0, f["depth"]
        if mode not in ("mid_plane", "through_all_both") and rev != cut:  # a Pocket goes against the normal
            a, b = -b, -a
        return a, b

    def prism(self, sk, face, a, b):
        p = face.extrude(V(0, 0, b - a))
        p.translate(V(0, 0, a))
        p.Placement = sk.Placement.multiply(p.Placement)
        return p

    def choose_regions(self, sk, cut, a, b):
        """Regions that add material the exact solid has (boss) or remove material it lacks (cut)."""
        tip = self.tip_shape()
        keep = []
        for fc in self.sketch_regions(sk):
            pr = self.prism(sk, fc, a, b)
            if cut:
                if tip is None:
                    continue
                gone = pr.common(tip)
                # removing it lowers the mismatch when under half of it is material SolidWorks kept
                if gone.Volume > 1e-9 and common_volume(gone, self.ref) < 0.5 * gone.Volume:
                    keep.append(fc)
            else:
                new = pr.cut(tip) if tip is not None else pr
                if new.Volume > 1e-9 and common_volume(new, self.ref) >= 0.75 * new.Volume:
                    keep.append(fc)
        return keep

    @staticmethod
    def edge_geometry(e):
        """A sketch geometry for a planar edge in sketch coordinates."""
        c = e.Curve
        a, b = e.FirstParameter, e.LastParameter
        p0, pm, p1 = e.valueAt(a), e.valueAt((a + b) / 2), e.valueAt(b)
        if isinstance(c, Part.Line):
            return Part.LineSegment(p0, p1)
        if isinstance(c, Part.Circle):
            if e.isClosed():
                return Part.Circle(c.Center, V(0, 0, 1), c.Radius)
            # always counter-clockwise about +z, which is how Sketcher stores arcs
            ccw = (pm - p0).cross(p1 - pm).z > 0
            s, t = (p0, p1) if ccw else (p1, p0)
            a0 = math.atan2(s.y - c.Center.y, s.x - c.Center.x)
            a1 = math.atan2(t.y - c.Center.y, t.x - c.Center.x)
            while a1 <= a0:
                a1 += 2 * math.pi
            return Part.ArcOfCircle(Part.Circle(c.Center, V(0, 0, 1), c.Radius), a0, a1)
        bs = e.Curve.toBSpline(a, b) if not isinstance(c, Part.BSplineCurve) else c.copy()
        if isinstance(c, Part.BSplineCurve):
            bs.segment(a, b)
        return bs

    def profile_sketch(self, sk, faces, label, shift=0.0):
        """A new sketch on sk's plane (moved shift along its normal) holding the outline of the given region faces."""
        shape = faces[0] if len(faces) == 1 else faces[0].fuse(faces[1:]).removeSplitter()
        p = self.body.newObject("Sketcher::SketchObject", "Sketch")
        p.Label = label
        p.MapMode = "Deactivated"
        n = sk.Placement.Rotation.multVec(V(0, 0, 1))
        p.Placement = App.Placement(sk.Placement.Base + n * shift, sk.Placement.Rotation)
        if str(getattr(sk, "MapMode", "Deactivated")) != "Deactivated":
            # the region copy rides on the sketch it was cut from, so it follows it (a sketch on a Pad's cap)
            p.AttachmentSupport = (sk, [""])
            p.MapMode = "ObjectXY"
            p.AttachmentOffset = App.Placement(V(0, 0, shift), App.Rotation())
        for fc in shape.Faces:
            for w in fc.Wires:
                for e in w.Edges:
                    p.addGeometry(self.edge_geometry(e), False)
        self.auto_relations(p)
        p.Visibility = False
        return p

    def region_profile(self, f, sk, cut, a, b, shift=0.0):
        """The profile to extrude: sk itself, or a sketch of the regions SolidWorks used.

        shift is a start offset along the sketch normal (SolidWorks "From: Offset")."""
        if not shift and not self.needs_regions(sk):
            return sk
        if (self.needs_regions(sk) and sk.Label not in self.contour_sketches
                and not self.__dict__.get("_maybe_solid", {}).get(sk.Name)   # r89's guessed lines: regions chosen
                and os.environ.get("FW_ALL_REGIONS", "1") != "0"
                and (self._closed_loops_only(sk) or os.environ.get("FW_ALL_REGIONS_LOOPS") == "0")):
            # r107: no contour of this sketch is picked anywhere in the file, so SOLIDWORKS extrudes every closed
            # region (robotlink2 Sketch1: a slot outline with two full circles at its ends; the region test kept
            # only the right circle because a later slot cut takes most of the left part away, 30.8 % missing)
            faces = list(self.sketch_regions(sk))
            if not faces:
                raise RuntimeError("no closed region in %s" % sk.Label)
        elif self.needs_regions(sk):
            faces = self.choose_regions(sk, cut, a + shift, b + shift)
            if not faces and sk.Label in self.contour_sketches and self.face_ok(sk):
                # The sketch is fine as it is; it is only flagged because a later feature reuses one of its
                # contours. Later cuts can take most of this feature away (ValveTransparentPart2
                # Boss-Extrude15: a 1.2 mm plug, then a 2.03 bore through it), so the 75 % test says no region
                # fits; use the whole sketch and let the variant scoring decide.
                faces = list(self.sketch_regions(sk))
            if not faces:
                raise RuntimeError("no sketch region of %s fits the file's shape" % sk.Label)
        else:
            wires = [Part.Wire(es) for es in Part.sortEdges(self.profile_edges(sk))]
            faces = Part.makeFace(wires, "Part::FaceMakerBullseye").Faces
        label = "%s (%s)" % (sk.Label, f["name"]) + (" offset %g" % shift if shift else "")
        from .picked_areas import outline       # areas that touch: 1.SLDPRT's first cut, 10 mm3 instead of its half
        profile = self.profile_sketch(sk, outline(faces), label, shift)
        if not shift:                   # picked_areas.link may put the feature back on sk
            self.__dict__.setdefault("_region_copies", {})[profile.Name] = (profile.Label, sk, list(faces))
        return profile

    @staticmethod
    def set_extent(o, cut, mode, f, big):
        """Extent of a Pad/Pocket; FreeCAD 1.1 has SideType, older versions Midplane/TwoLengths."""
        sides = "SideType" in o.PropertiesList
        if isinstance(mode, tuple):
            mode, f = mode[0], {**f, "depth2": mode[1]}
        if isinstance(mode, float):
            o.Length = mode
        elif mode == "mid_plane":
            if sides:
                o.SideType = "Symmetric"
            else:
                o.Midplane = True
            o.Length = f["depth"]
        elif mode == "up_to_next":
            _end_on_next(o)
        elif mode == "two":
            if sides:
                o.SideType = "Two sides"
                o.Type = "Length"
                o.Type2 = "Length"
            else:
                o.Type = [t for t in o.getEnumerationsOfProperty("Type") if "TwoLengths" in t][0]
            o.Length = f["depth"]
            o.Length2 = f.get("depth2", f["depth"])
        elif mode == "up_to_first":
            o.Type = "UpToFirst"
        elif mode == "up_to_named":
            _end_on_named(o, f["_named_end"], big)
        elif mode == "up_to_sheet":
            _end_on_sheet(o, f["_named_sheet"])
        elif mode == "up_to_offset":
            from .offset_end import attach
            attach(o, cut, f)
        elif isinstance(mode, str) and mode.startswith("up_to_plane:"):
            # r114: up to a slanted flat face of the stored solid, taken as its whole plane (arm left Boss-Extrude1:
            # SOLIDWORKS stops on the arm's slanted end face; FreeCAD's up-to-face found no single face ahead, and the
            # best length left a 1.9 % wedge past the face)
            vals = [float(x) for x in mode.split(":", 1)[1].split(",")]
            at, n = V(*vals[:3]), V(*vals[3:6])
            _end_on_patch(o, Part.Plane(at, n).toShape(-big, big, -big, big), "plane")
        elif mode in ("up_to_face", "up_to_curved"):
            # r101: up_to_curved: the first ROUND face ahead (piston male Boss-Extrude2: up to Boss-Extrude1's outer
            # R47.5 cylinder; the first face ahead stopped it short, 10.1 % missing)
            found = _first_face_ahead(o, cut, big, curved_only=(mode == "up_to_curved"))
            if found is None:
                raise ValueError("no face of the body lies ahead of the profile")
            face, hits = found
            o.Type = "UpToFace"
            o.UpToFace = (o.BaseFeature, [face])
            if not o.recompute(True) or o.Shape.isNull():
                # the face has a hole the profile crosses: extrude up to its surface instead
                _end_on_patch(o, _surface_patch(o.BaseFeature.Shape.getElement(face), hits), "surface")
        elif mode == "two_up_to_first":
            if not sides:
                raise ValueError("An up-to-next second side requires two-sided Pad/Pocket support")
            o.SideType = "Two sides"
            o.Type = "Length"
            o.Length = f["depth"]
            o.Type2 = "UpToFirst"
        elif mode == "two_up_to_next":
            if not sides:
                raise ValueError("An up-to-next second side requires two-sided Pad/Pocket support")
            o.SideType = "Two sides"
            o.Type = "Length"
            o.Length = f["depth"]
            _end_on_next(o, "2")
        elif mode == "blind_then_through_all":
            if not sides or not cut:
                raise ValueError("Through All on the second side requires two-sided Pocket support")
            o.SideType = "Two sides"
            o.Type = "Length"
            o.Length = f["depth"]
            o.Type2 = "ThroughAll"
        elif mode == "through_all_then_blind":
            if not sides or not cut:
                raise ValueError("A through-all cut with a blind second side requires two-sided Pocket support")
            o.SideType = "Two sides"
            o.Type = "ThroughAll"
            o.Type2 = "Length"
            o.Length2 = f["depth2"]
        elif mode in ("through_all", "through_all_both"):
            reach = None if cut else _boss_reach(o)
            if reach is not None:
                # r67: a boss "through all" stops where the body before it ends (table Extrude2, an apron on the
                # Right plane, went 4 part-diagonals both ways: 21.2 % -> 37.1 %)
                ahead, back = reach
                if o.Reversed:
                    ahead, back = back, ahead
                least = 1e-3
                if mode == "through_all":
                    o.Length = max(ahead, least)
                    return
                if sides:
                    o.SideType = "Two sides"
                    o.Type = "Length"
                    o.Type2 = "Length"
                else:
                    o.Type = [t for t in o.getEnumerationsOfProperty("Type") if "TwoLengths" in t][0]
                o.Length = max(ahead, least)
                o.Length2 = max(back, least)
                return
            if cut:
                o.Type = "ThroughAll"
            else:
                o.Length = big
            if mode == "through_all_both":
                if sides:
                    o.SideType = "Symmetric"
                else:
                    o.Midplane = True
                if not cut:
                    o.Length = 2 * big
        else:
            o.Length = f["depth"]

    def _named_end(self, f, sk):
        """(stored face, distance to it) for an extrusion whose end face the file names (sldtree/end_face.py), or
        None. The distance runs along the sketch normal and is None when the face is not parallel to the sketch."""
        if not f.get("end_face") or os.environ.get("FW_NAMED_END", "1") == "0":
            return None
        try:
            from . import named_face
            faces = named_face.stored(self.tree.get("source_path"), f["end_face"])
        except Exception as exc:
            self.note(f["name"], "named end face failed", error="%s: %s" % (type(exc).__name__, exc))
            return None
        if not faces:
            return None
        surface, normal = faces[0].Surface, sk.Placement.Rotation.multVec(V(0, 0, 1))
        if type(surface).__name__ == "Plane" and surface.Axis.cross(normal).Length < 1e-9:
            return faces[0], (surface.Position - sk.Placement.Base).dot(normal)
        return faces[0], None

    @staticmethod
    def geometry_points(sk):
        pts = []
        for g in sk.Geometry:
            for a in ("StartPoint", "EndPoint", "Center"):
                if hasattr(g, a):
                    try:
                        pts.append(getattr(g, a))
                    except Exception:
                        pass
        return pts, [g.copy() for g in sk.Geometry]

    @staticmethod
    def same_points(a, b, tol=1e-5):
        return len(a[0]) == len(b[0]) and all((p - q).Length < tol for p, q in zip(a[0], b[0]))

    # -------------------------------------------------------------- features
    def run(self):
        # pdfuzzy r1: FreeCAD 26.3 changed PartDesign FuzzyTolerance's default from -1 (automatic fuzzy, 1.1.4)
        # to 0 (no fuzzy). Some SOLIDWORKS parts then cut wrongly (hook Cut-Extrude4: 48283.873 vs 49119.818).
        # While this part rebuilds, new PartDesign features that still say 0 get -1, the 1.1.4 behaviour.
        self._with_thread()
        obs = _AutoFuzzyObserver(self.doc) if auto_fuzzy_pd_on() else None
        if obs is not None:
            App.addDocumentObserver(obs)
        window_back = _build_in_window(self.doc)
        if _SHARED_DEADLINE[0] is None:
            from . import import_wait
            self._wait = import_wait.CURRENT[0]
        opening = getattr(self._swstyle("multishell"), "OPENING", [0])
        opening[0] += 1
        try:
            return self._run_body()
        finally:
            opening[0] -= 1
            self._lines_do = False        # the finished part is measured by OCC again
            window_back()
            if obs is not None:
                try:
                    App.removeDocumentObserver(obs)
                except Exception:
                    pass

    def _run_body(self):
        import time
        self._tree_t0 = time.monotonic()
        self._feature_spent = {}  # r108: per-feature search time, for this run
        budget = self._start_part_budget()
        trace = os.environ.get("FW_TREE_TRACE")
        if trace:
            sys.stderr.write("[tree 0.0s] %s: budget %.0f s (part %s of %s)\n" % (
                self.tree.get("source", "?"), budget, _SHARED_PARTS.get("started", "-"),
                _SHARED_PARTS.get("total") or "?"))
            sys.stderr.flush()
        hole_sketches = []
        for number, f in enumerate(self.tree["features"], 1):
            if self.__dict__.get("_wait") is not None:
                self._wait.step(f.get("name") or "", number, len(self.tree["features"]))
            if trace:
                # FW_TREE_TRACE=1: one line per feature, flushed, so a hang shows the part and the feature
                sys.stderr.write("[tree %.1fs] %s: %s\n" % (time.monotonic() - self._tree_t0,
                                                           self.tree.get("source", "?"), f.get("name")))
                sys.stderr.flush()
            if f.get("suppressed"):
                if f.get("saved_configuration_suppression"):
                    try:
                        self.a_suppressed_cut(f)
                    except Exception as exc:
                        self.note(f["name"], "failed", kind="cut", error=str(exc)[:200])
                    continue
                self.note(f["name"], "skipped (suppressed in the file)")
                continue
            kind = f.get("kind") or ("sketch" if "sketch" in f else None)
            if f["type"] in ("BaseBody", "MBimport", "ImportedBody"):
                kind = "imported"
            elif f["type"] == "MirrorSolid" and kind != "body_mirror":
                kind = "MirrorSolid"
            elif f["type"] in ("ExtruThin", "CutThin", "ExtrusionThin"):
                kind = "thin"
            elif f["type"] == "HoleWzd":
                kind = "hole"
            elif f["type"] in ("Sweep", "SweepCut"):
                kind = "sweep"
            elif f["type"] == "SweepThread":
                kind = "thread"
            elif f.get("face_search") and f["type"] in ("Shell", "Dome") and not f.get("native_cylinder_shell"):
                kind = f["type"]  # sw2025-features: faces are searched, see a_Shell / a_Dome
            fn = getattr(self, "a_" + str(kind), None)
            if fn is None and self.flat_pattern_sketch(f):
                # the Flat-Pattern's Bend-Lines sketch: SOLIDWORKS keeps it (and the Flat-Pattern) suppressed
                # while the part is folded
                self.note(f["name"], "in flat pattern", kind="bend lines")
                continue
            if fn is None and self.hole_owned_sketch(f):
                # a Hole Wizard's own position/profile sketch with no frame of its own: the Hole rebuilds from the
                # file's cavity and makes its own placement sketch, so this one is accounted for by the Hole
                hole_sketches.append((len(self.log), f))
                continue
            if fn is None and self.unused_unread_sketch(f):
                self.a_sketch_placeholder(f)
                continue
            if fn is None:
                if f["type"] not in ("CommentsFolder", "FavoriteFolder", "HistoryFolder", "SelectionSetFolder",
                                     "SensorFolder", "DocsFolder", "DetailCabinet", "SurfaceBodyFolder",
                                     "SolidBodyFolder", "EnvFolder", "InkMarkupFolder", "EqnFolder",
                                     "MaterialFolder", "OriginProfileFeature", "MateReferenceGroupFolder",
                                     "Attribute", "BlockFolder", "LiveSectionFolder", "MarkerHolder"):
                    self.note(f["name"], "not rebuilt", kind=f["type"])
                continue
            if not getattr(self, "timed_out", None) and kind not in ("sketch", "plane", None):
                late = self.projected_overrun(f)
                if late:
                    self.timed_out = f["name"]
                    self.note(f["name"], "not rebuilt", kind=kind, error=late)
                    continue
            if self.over_budget() or getattr(self, "timed_out", None):
                # out of time: the rest is not built; the part does not match, so it opens imported
                self.timed_out = self.timed_out if getattr(self, "timed_out", None) else f["name"]
                self.note(f["name"], "not rebuilt", kind=kind, error="feature tree rebuild out of time")
                continue
            t_feat = time.monotonic()
            b_feat = self.__dict__.get("_booleans", 0)
            rows_before = len(self.log)
            self._lines_do = self._shapes(f) and os.environ.get("FW_LINES_NEAR") != "0"
            if kind not in ("sketch", "plane", None) and os.environ.get("FW_INVALID_UNREFINE", "1") != "0":
                # r122: the solid this feature starts from must be valid (hook Fillet2: Cut-Extrude4's Refine
                # broke the solid only after it was built and checked; every fillet trial then failed)
                try:
                    tip = self.tip_shape()
                    if tip is not None and not tip.isNull() and not tip.isValid():
                        self._final_unrefine(before=f["name"])
                except Exception:
                    pass
            try:
                fn(f)
            except TreeTimeout as exc:
                self.timed_out = f["name"]
                self.note(f["name"], "failed", kind=kind, error=str(exc)[:200])
            except Exception as exc:
                # r52: some OCC errors have no text (clamp Cut-Extrude4 was "failed" with no reason)
                self.note(f["name"], "failed", kind=kind, error=(str(exc) or type(exc).__name__)[:200])
            self._waiting_fillet(f["name"])
            if f.get("picked_areas"):
                from . import picked_areas
                picked_areas.tidy(self)
            if f.get("type") == "SMBaseFlange" and f["name"] in self.made:
                self.tag_sheet_metal(f)
            if f.get("merge") is False and f["name"] in self.made:
                try:
                    self.start_new_body(f)
                except Exception as exc:
                    self.note(f["name"], "new body not split", error=str(exc)[:200])
            else:
                self._keep_apart(f)
                self._pattern_apart(f)
                self._keep_pieces(f)
            if kind not in ("sketch", "plane", None):
                self.__dict__.setdefault("_solid_times", []).append(time.monotonic() - t_feat)
                if os.environ.get("FW_INVALID_UNREFINE", "1") != "0" and f["name"] not in self.made:
                    # r122: the feature did not build and the solid is now invalid: a refined feature before it broke
                    # (a recompute during this feature's trials re-attached a sketch: hook Cut-Extrude4 before
                    # Fillet2). Refine off there, then the feature once more on the valid solid.
                    try:
                        tip = self.tip_shape()
                        if (tip is not None and not tip.isNull() and not tip.isValid()
                                and self._final_unrefine(before=f["name"])):
                            del self.log[rows_before:]
                            self.note(f["name"], "built again", kind="check", why="the solid it stood on was not valid")
                            try:
                                fn(f)
                            except Exception as exc:
                                self.note(f["name"], "failed", kind=kind, error=(str(exc) or type(exc).__name__)[:200])
                    except Exception:
                        pass
                self._refine_tolerance_guard(f)
                if os.environ.get("FW_VALID_LOG", "1") != "0":
                    self._note_validity(f)
            # r56: where the time goes (Run B gave only totals for the parts that ran out of time)
            for row in reversed(self.log[rows_before:]):
                if row.get("feature") == f["name"]:
                    row.setdefault("seconds", round(time.monotonic() - t_feat, 2))
                    row.setdefault("booleans", self.__dict__.get("_booleans", 0) - b_feat)
                    break
        self._waiting_fillet()
        if os.environ.get("FW_INVALID_UNREFINE", "1") != "0":
            self._final_unrefine()
        if self.__dict__.get("_stale_hits"):
            self.note("Part", "stale features touched again", kind="check", times=self._stale_hits,
                      features=sorted(self.__dict__.get("_stale_seen", ())))
        for at, f in reversed(hole_sketches):
            holes = self.sketch_holes(f["name"])
            done = all(h in self.made for h in holes)
            row = dict(feature=f["name"], status="in hole" if done else "not rebuilt", kind="hole sketch",
                       hole=", ".join(holes))
            self.log.insert(at, row)
        self.mark_tree_helpers()
        if os.environ.get("FW_DIFF_REPORT") == "1":
            try:
                self.diff_report()
            except Exception as exc:
                self.note("Part", "diff report failed", error=str(exc)[:200])
        if self.tree.get("configurations_2025"):
            try:
                self.apply_configurations_2025(self.tree["configurations_2025"])
            except Exception as exc:
                self.note("Equations", "not applied", error=("%s: %s" % (type(exc).__name__, exc))[:200])
        if self.composed_body_stages and (self.composed_body_stages.keys() - self.made.keys()
                or any(row["status"] in ("failed","not rebuilt","deferred") for row in self.log)):
            raise ValueError("The complete Mirror, selected Move and Scale feature tree did not rebuild")

    DIFF_PIECES = 6

    def diff_report(self):
        """r100 (FW_DIFF_REPORT=1, off by default; extra booleans at the end): where the rebuilt part and the stored
        solid differ. The pieces of rebuilt - stored ("extra") and stored - rebuilt ("missing"), the biggest
        DIFF_PIECES of each, with volume (% of the stored), centre, box, and the LAST feature in tree order whose
        tool overlaps the piece (the base Pad overlaps everything, so the biggest overlap would always name it).
        FW_DIFF_BREP=<folder>: both solids written there as .brep. For the parts with no failing feature that are
        still off (pillar, piston male, baseplate, robotsupport, ...)."""
        tip = self.tip_shape()
        ref = self.ref
        if tip is None or ref is None:
            return
        out = os.environ.get("FW_DIFF_BREP")
        if out:
            try:
                base = os.path.join(out, re.sub(r"[^A-Za-z0-9_.-]", "_", str(self.tree.get("source", "part"))))
                tip.exportBrep(base + ".rebuilt.brep")
                ref.exportBrep(base + ".stored.brep")
            except Exception as exc:
                self.note("Part", "diff breps not written", error=str(exc)[:200])
        tools = []
        for g in self.tree["features"]:
            o = self.made.get(g.get("name"))
            try:
                t = _tool_of(o)
                if t is not None and t.Volume > 0:
                    tools.append((g["name"], t))
            except Exception:
                continue
        floor = 1e-4 * self.ref_vol

        def pieces(shape):
            rows = []
            for sol in sorted(shape.Solids, key=lambda x: -abs(x.Volume))[:self.DIFF_PIECES]:
                v = abs(sol.Volume)
                if v < floor:
                    continue
                c, bb = sol.CenterOfMass, sol.BoundBox
                blame = None
                for name, t in reversed(tools):
                    try:
                        if not t.BoundBox.intersect(bb):
                            continue
                        if abs(t.common(sol).Volume) > 1e-3 * v:
                            blame = name
                            break
                    except Exception:
                        continue
                rows.append({"volume_pct": self.pct(v), "centre": [round(c.x, 3), round(c.y, 3), round(c.z, 3)],
                             "box": [round(x, 3) for x in (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)],
                             "last_tool_over_it": blame})
            return rows
        self.note("Part", "diff report", extra=pieces(tip.cut(ref)), missing=pieces(ref.cut(tip)),
                  mismatch=self.pct(self.mismatch(tip)))

    HELPER_TYPES = ("PartDesign::Plane", "PartDesign::Line", "Sketcher::SketchObject")

    # ------------------------------------------- r49: 2025 global variables, equations and configurations
    @staticmethod
    def _variable_alias(name):
        alias = re.sub(r"[^A-Za-z0-9_]", "_", name.replace("\u00ad", ""))
        if not alias or not (alias[0].isalpha() or alias[0] == "_"):
            alias = "gv_" + alias
        return alias

    @staticmethod
    def _cell_text(value):
        """A SOLIDWORKS value ("55", "1mm", "6deg", "0.8") as sheet contents: plain numbers stay numbers
        (the document's mm), a number with a unit becomes an expression."""
        text = str(value).strip()
        m = re.match(r"^([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(mm|in|deg|°)?$", text)
        if not m:
            return None
        if not m.group(2):
            return m.group(1)
        unit = {"°": "deg"}.get(m.group(2), m.group(2))
        return "=%s %s" % (m.group(1), unit)

    def _dimension_value(self, obj, path):
        try:
            if path.startswith("Constraints."):
                return float(obj.getDatum(path.split(".", 1)[1]).Value)
            v = getattr(obj, path)
            return float(getattr(v, "Value", v))
        except Exception:
            return None

    def _sketch_dimension(self, sk, dim, label):
        """("Constraints.<dim>", factor) for a sketch dimension: the constraint the rebuild named after
        SOLIDWORKS' dimension, else a Diameter/Radius on the one circle of that size (SyringePart1
        D1@Sketch3 = "Barrel Diameter": the circle is in the sketch, its dimension is not)."""
        try:
            names = [c.Name for c in sk.Constraints]
        except Exception:
            return None
        if dim in names:
            c = sk.Constraints[names.index(dim)]
            rec = self._tree_dimension("%s@%s" % (dim, label))
            diam = rec is not None and str(rec.get("text", "")).startswith("<MOD-DIAM>")
            return "Constraints." + dim, (0.5 if c.Type == "Radius" and diam else 1.0)
        rec = self._tree_dimension("%s@%s" % (dim, label))
        if rec is None:
            return None
        text = str(rec.get("text", ""))
        m = re.match(r"^(<MOD-DIAM>|R)?\s*([-+]?\d+(?:\.\d*)?)$", text)
        if not m or not m.group(1):
            return None
        size = float(m.group(2))
        radius = size / 2 if m.group(1) == "<MOD-DIAM>" else size
        hits = [i for i, g in enumerate(sk.Geometry)
                if isinstance(g, Part.Circle) and not sk.getConstruction(i) and abs(g.Radius - radius) < 1e-6]
        if len(hits) != 1:
            return None
        if any(c.Type in ("Radius", "Diameter") and c.First == hits[0] for c in sk.Constraints):
            return None
        kind = "Diameter" if m.group(1) == "<MOD-DIAM>" else "Radius"
        before = [(v.Point.x, v.Point.y) for v in sk.Shape.Vertexes]
        cid = sk.addConstraint(Sketcher.Constraint(kind, hits[0], size if kind == "Diameter" else radius))
        if sk.solve() != 0 or any(abs(a[0] - b.Point.x) > 1e-7 or abs(a[1] - b.Point.y) > 1e-7
                                  for a, b in zip(before, sk.Shape.Vertexes)):
            sk.delConstraint(cid)
            sk.solve()
            return None
        sk.renameConstraint(cid, dim)
        return "Constraints." + dim, 1.0

    def _tree_dimension(self, full):
        label = full.split("@", 1)[1]
        rec = next((g for g in self.tree["features"] if g.get("name") == label), None)
        dims = (rec or {}).get("dimensions") or ((rec or {}).get("sketch") or {}).get("dimensions") or []
        return next((d for d in dims if d.get("name") == full), None)

    FEATURE_DIMENSIONS = {"PartDesign::Pad": ("Length",), "PartDesign::Pocket": ("Length",),
                          "PartDesign::Thickness": ("Value",), "PartDesign::Fillet": ("Radius",),
                          "PartDesign::Chamfer": ("Size",), "PartDesign::Revolution": ("Angle",),
                          "PartDesign::Groove": ("Angle",)}

    def _dimension_target(self, name):
        dim, _sep, label = name.partition("@")
        obj = self.made.get(label)
        if obj is None or not dim:
            return None
        if obj.TypeId == "Sketcher::SketchObject":
            return self._sketch_dimension(obj, dim, label)
        props = self.FEATURE_DIMENSIONS.get(obj.TypeId, ())
        m = re.match(r"^D(\d+)$", dim)
        if m and 0 < int(m.group(1)) <= len(props):
            return props[int(m.group(1)) - 1], 1.0
        return None

    # ---- sheet metal (Sheet-Metal settings row, Base Flange, Flat-Pattern) -----------------------------------
    SHEET_PROPERTIES = (("thickness", "FwSheetThickness", "App::PropertyLength", "Sheet thickness"),
                        ("bend_radius", "FwBendRadius", "App::PropertyLength", "Default bend radius"),
                        ("k_factor", "FwKFactor", "App::PropertyFloat", "K-factor of the bend allowance"))

    def flat_pattern_sketch(self, f):
        """True for a Flat-Pattern's Bend-Lines sketch (no frame of its own in the file)."""
        if f.get("type") != "ProfileFeature" or f.get("sketch"):
            return False
        return any(g.get("kind") == "flat_pattern" and f["name"] in g.get("bend_lines", [])
                   for g in self.tree.get("features", []))

    def a_sheet_metal(self, f):
        """The Sheet-Metal row holds the part's sheet settings; the Base Flange carries them (FreeCAD has no
        sheet metal feature of its own)."""
        self._sheet_metal = {k: f[k] for k, *_ in self.SHEET_PROPERTIES if f.get(k) is not None}
        self.note(f["name"], "settings", kind="sheet metal",
                  **{k: v for k, v in self._sheet_metal.items()})

    # ------------------------------------------- r59: Edge Flange, Hem, Sketched Bend, Miter Flange
    SM_KINDS = {"sm_edge_flange": "edge flange", "sm_hem": "hem", "sm_sketched_bend": "sketched bend",
                "sm_miter_flange": "miter flange"}

    def sheet_values(self):
        """thickness / radius / k_factor from the Sheet-Metal row (r51), or None."""
        sm = dict(getattr(self, "_sheet_metal", None) or {})
        if not sm:
            for g in self.tree.get("features", ()):
                if g.get("kind") == "sheet_metal" or g.get("type") == "SheetMetal":
                    sm = {k: g.get(k) for k in ("thickness", "bend_radius", "k_factor") if g.get(k) is not None}
                    break
        if not sm.get("thickness"):
            return None
        return {"thickness": float(sm["thickness"]), "radius": float(sm.get("bend_radius") or 0.0) or
                float(sm["thickness"]), "k_factor": float(sm.get("k_factor") or 0.5)}

    def a_sm_feature(self, f):
        """r59: a sheet metal feature after the Base Flange, when the reader gives its row (sm_flanges has the
        row format). Built on the tree as a SheetMetalFeature; the flange direction the reader does not know
        (no "reverse" in the row) is tried both ways, and the feature is kept only when it brings the shape
        closer. FW_SM_FEATURES=0 leaves these rows "not rebuilt"."""
        from .sm_flanges import SheetMetalFeature
        label = self.SM_KINDS[f["kind"]]
        if os.environ.get("FW_SM_FEATURES", "1") == "0":
            self.note(f["name"], "not rebuilt", kind=label, error="sheet metal features are off (FW_SM_FEATURES=0)")
            return
        sheet = self.sheet_values()
        base = self.body.Tip
        if sheet is None or base is None:
            self.note(f["name"], "not rebuilt", kind=label,
                      error="no Sheet-Metal thickness" if sheet is None else "nothing to build on")
            return
        row = {k: v for k, v in f.items() if k not in ("dimensions", "sketch")}
        variants = [row] if "reverse" in f else [dict(row, reverse=False), dict(row, reverse=True)]
        before = self.mismatch(self.tip_shape())

        def make(var):
            feature = self.body.newObject("PartDesign::FeaturePython", "SheetMetal")
            feature.Label = f["name"]
            SheetMetalFeature(feature, f["kind"], var, sheet)
            feature.BaseFeature = base
            return feature
        obj, err, var = self.try_variants(f["name"], make, variants)
        if obj is None:
            self.note(f["name"], "failed", kind=label, error="; ".join(self.variant_errors[:3])[:200])
            return
        if self.ref is not None and err > before + max(1e-6, 1e-4 * self.ref_vol):
            self._drop_new(set(o.Name for o in self.doc.Objects) - {obj.Name}, base)
            self.note(f["name"], "not rebuilt", kind=label,
                      error="the %s made the shape worse (%s%% -> %s%%)" % (label, self.pct(before), self.pct(err)))
            return
        self.made[f["name"]] = obj
        extra = {"partial": "first edge only"} if f["kind"] == "sm_miter_flange" and len(f.get("edges_mm") or ()) > 1 else {}
        self.note(f["name"], "rebuilt", kind=label, reverse=bool(var.get("reverse")), mismatch=self.pct(err), **extra)

    a_sm_edge_flange = a_sm_hem = a_sm_sketched_bend = a_sm_miter_flange = a_sm_feature

    def tag_sheet_metal(self, f):
        obj = self.made.get(f["name"])
        settings = dict(getattr(self, "_sheet_metal", None) or {})
        settings.update(f.get("sheet_metal") or {})
        if obj is None or not settings:
            return
        for key, prop, kind, doc in self.SHEET_PROPERTIES:
            if key not in settings:
                continue
            try:
                if prop not in obj.PropertiesList:
                    obj.addProperty(kind, prop, "Sheet Metal", doc)
                setattr(obj, prop, float(settings[key]))
            except Exception as exc:
                self.note(f["name"], "sheet settings not kept", error=str(exc)[:200])
                return

    def apply_configurations_2025(self, info):
        """SOLIDWORKS 2025 global variables, equations and configurations (sldtree.configs_2025) onto the
        rebuilt part, the FreeCAD way the Equations and ConfigurationManager panes read them:
        - global variables: rows of the "Equations" sheet (name in A, value in B, alias from the name);
        - equations: the dimension's expression names the variable. Each one is kept only when the
          dimension's value is unchanged by it (the file's values are the active configuration's), so a
          dimension the rebuild made differently is left as a plain value and noted;
        - more than one configuration: the configuration table with a row per configuration, and each
          configured variable (Configure Equation) as a Var_ column the variable's cell follows. The active
          configuration stays shown; the rows of the others hold the file's values for them (SyringePart1
          "60 mL [Syring_Body]": Barrel Diameter 30 mm, Tip Height 35 mm, ...). Only the active one has a
          stored solid, so the others are checked only for a valid rebuild."""
        from swstyle import equations as eqm
        doc = self.doc
        sheet = eqm.sheet(doc, create=True)
        rows = {}
        for k, g in enumerate(info.get("global_variables") or ()):
            text = self._cell_text(g["value"])
            if text is None:
                self.note(g["name"], "global variable not kept", value=g["value"])
                continue
            row = 2 + len(rows)
            alias = self._variable_alias(g["name"])
            sheet.set("A%d" % row, g["name"])
            sheet.set("B%d" % row, text)
            try:
                sheet.setAlias("B%d" % row, alias)
            except Exception:
                alias = "gv_" + alias
                sheet.setAlias("B%d" % row, alias)
            rows[g["name"]] = (row, alias)
        doc.recompute()
        bound, skipped = [], []
        for e in info.get("equations") or ():
            target = self._dimension_target(e["dimension"])
            expr = e["expression"].strip()
            names = re.findall(r'"([^"]+)"', expr)
            if target is None or any(n not in rows for n in names):
                skipped.append(e["dimension"])
                continue
            path, factor = target
            obj = self.made[e["dimension"].split("@", 1)[1]]
            text = re.sub(r'"([^"]+)"', lambda m: "%s.%s" % (sheet.Name, rows[m.group(1)][1]), expr)
            if factor != 1.0:
                text = "(%s) * %r" % (text, factor)
            before = self._dimension_value(obj, path)
            try:
                obj.setExpression(path, text)
                doc.recompute()
                after = self._dimension_value(obj, path)
                ok = before is not None and after is not None and abs(after - before) <= 1e-7 * max(1.0, abs(before))
            except Exception:
                ok = False
            if not ok:
                try:
                    obj.setExpression(path, None)
                    doc.recompute()
                except Exception:
                    pass
                skipped.append(e["dimension"])
                continue
            bound.append(e["dimension"])
        configs = info.get("configurations") or []
        shown = None
        if len(configs) > 1:
            from swstyle import configmanager as cm, configs as cfg
            active = next((c["name"] for c in configs if c.get("active")), configs[0]["name"])
            t = cm.insert_table(doc, active)
            for c in configs:
                if not c.get("active"):
                    cm.add(t, c["name"], from_table=True)
            values = info.get("configured_values") or {}
            for var in [g["name"] for g in info.get("global_variables") or () if g["name"] in rows]:
                per = {name: d[var] for name, d in values.items() if var in d}
                if not per:
                    continue
                row, alias = rows[var]
                column = "Var_" + alias
                current = sheet.getContents("B%d" % row)
                cfg.ensure_column(t, column, current)
                for name, value in per.items():
                    text = self._cell_text(value)
                    if text is not None:
                        cfg.set_cell(t, column, text, [name])
                sheet.set("B%d" % row, "=%s.%s" % (t.sheet.Name, column))
            cm.show(t, active)
            doc.recompute()
            shown = active
        self.note("Equations", "rebuilt", kind="equations", global_variables=len(rows), equations=len(bound),
                  equations_left_plain=skipped, configurations=[c["name"] for c in configs] if len(configs) > 1 else None,
                  shown=shown, notes=info.get("notes") or None)

    def mark_tree_helpers(self):
        """r44: list in the document's Meta "FwTreeHelpers" the datum planes, datum lines and sketches
        this rebuild made that are not rows of the file's SolidWorks tree (MirrorPlane, PatternDirection,
        PatternAxis, DraftPlane, "<hole> (placement)", "<feature> profile", ...). swstyle.fmtree leaves
        them out when Mod/FreeWorks TreeHideRebuildHelpers is on. Labels and names stay as they are
        (the native save writers find these objects by name); solid features are never listed."""
        try:
            names = {g.get("name") for g in self.tree.get("features", [])}
            helpers = [o.Name for o in getattr(self.body, "Group", [])
                       if o.TypeId in self.HELPER_TYPES and o.Label not in names]
            meta = dict(self.doc.Meta)
            if helpers:
                meta["FwTreeHelpers"] = ",".join(helpers)
            else:
                meta.pop("FwTreeHelpers", None)
            self.doc.Meta = meta
        except Exception:
            pass

    def sketch_holes(self, name):
        owner = self.__dict__.get("_hole_owner", {}).get(name)
        if owner:
            return [owner]
        return [g["name"] for g in self.tree["features"]
                if g.get("type") == "HoleWzd" and not g.get("suppressed") and name in g.get("parents", [])]

    def hole_owned_sketch(self, f):
        """A sketch the reader could not frame whose only users are Hole Wizard features. r48: also an
        empty sketch no feature uses that sits under a Hole Wizard feature with that Hole's own position
        sketch (older Hole Wizard holes list two sketches after the Hole: center.sldprt Hole1 -> Sketch7,
        Sketch8; Hole2 -> Sketch9, Sketch10; collar Hole2 -> Sketch11, Sketch12). Run A left these 4 as
        "not rebuilt" rows."""
        if f.get("type") != "ProfileFeature" or "sketch" in f or f.get("kind"):
            return False
        users = [g for g in self.tree["features"] if f["name"] in g.get("parents", [])]
        if users:
            return all(g.get("type") == "HoleWzd" for g in users)
        owner = self.hole_of_unused_sketch(f)
        if owner:
            self.__dict__.setdefault("_hole_owner", {})[f["name"]] = owner
            return True
        return False

    def hole_of_unused_sketch(self, f):
        feats = [g for g in self.tree["features"] if g.get("type") != "RefPlane" or g.get("sketch")]
        try:
            i = next(k for k, g in enumerate(feats) if g is f)
        except StopIteration:
            return None
        hole = None
        for g in reversed(feats[:i]):
            if g.get("type") == "HoleWzd" and not g.get("suppressed"):
                hole = g
                break
            if g.get("type") != "ProfileFeature":
                return None
        if hole is None:
            return None
        own = set(hole.get("parents", ()))
        for g in feats[i + 1:]:
            if g.get("type") != "ProfileFeature":
                break
            if g["name"] in own:
                return hole["name"]
        return None

    def a_sketch(self, f):
        self.build_sketch(f)
        if f["sketch"].get("face_plane_search") and f["name"] in self.made:
            # sw2025-planes: a sketch on a model face, stored with no frame
            sk = self.made[f["name"]]
            # with the face of the sketch from the file there is nothing to search
            candidates = [] if f["sketch"].get("face_frame") else self.face_plane_candidates(f["sketch"])
            if (f["sketch"].get("stored_transform_frame") and f["sketch"].get("to_model")
                    and os.environ.get("FW_STORED_SKETCH_FRAME", "1") != "0"):
                # r102: the reader took the frame stored in the sketch's region (reader050-ah); build_sketch placed
                # the sketch there. It is tried first, ahead of the face search (robotsupport, baseplate: 0.0 in
                # the SLDPRT thread's test)
                stored = sk.Placement.copy()
                candidates = [stored] + [c for c in candidates if not c.isSame(stored, 1e-6)]
                self.__dict__.setdefault("stored_sketch_frames", {})[sk.Name] = stored
            if not hasattr(self, "plane_candidates"):
                self.plane_candidates = {}
            self.plane_candidates[sk.Name] = candidates
            if not hasattr(self, "face_search_sketches"):
                self.face_search_sketches = {}
            self.face_search_sketches[sk.Name] = f["sketch"]
            if candidates:
                sk.Placement = candidates[0]
            if self.log and self.log[-1].get("feature") == f["name"]:
                self.log[-1]["face_plane_candidates"] = len(candidates)

    def ref_circles(self):
        """(centre, radius, axis) of every circular edge of the stored solid."""
        found = [c for c in map(_curve, self.ref.Edges) if isinstance(c, Part.Circle)]
        return [(V(c.Center), c.Radius, V(c.Axis).normalize()) for c in found]

    def face_plane_candidates(self, s, limit=8, depth=None):
        """Placements on planar faces of the stored solid at which every arc of the sketch lies on a
        circular edge of the stored solid with the same radius, and every line on a straight edge.
        The sketch origin is the model origin projected onto the face (as for any SOLIDWORKS sketch);
        the in-plane axes are tried along the model axes."""
        if self.ref is None or self.ref.isNull():
            return []
        circles = self.ref_circles()
        lines = []
        for e in self.ref.Edges:
            if isinstance(_curve(e), (Part.Line, Part.LineSegment)) and len(e.Vertexes) == 2:
                p0, p1 = V(e.Vertexes[0].Point), V(e.Vertexes[1].Point)
                if (p1 - p0).Length > 1e-9:
                    lines.append((p0, (p1 - p0).normalize()))
        planes = {}
        for fc in self.ref.Faces:
            if isinstance(fc.Surface, Part.Plane):
                n = V(fc.Surface.Axis).normalize()
                d = n.dot(V(fc.Surface.Position))
                planes.setdefault((round(n.x, 6), round(n.y, 6), round(n.z, 6), round(d, 5)), (n, d))
        out = self.face_frames(list(planes.values()), circles, lines, s, limit, depth)
        if not out:
            out = self.round_profile_candidates(s, circles, (V(1, 0, 0), V(0, 1, 0), V(0, 0, 1)), limit)
        if not out:
            out = [t[2] for t in _arc_shift_frames(list(planes.values()), circles, lines, s)[:limit]]
        return out[:limit]

    @staticmethod
    def face_frames(planes, circles, lines, s, limit=8, depth=None):
        """The face_plane_candidates search on plain data: planes (normal, offset), circles (centre,
        radius, axis), straight edges (point, unit direction). Arcs must all match (as before r42).
        Lines (r42, sketches of older files that the reader keeps with no frame): with no arc to
        anchor the frame, every line must lie on a straight edge. Sketches with arcs are matched on
        their arcs alone, as before."""
        arcs = [g for g in s["segments"] if g["kind"] == "arc" and not g.get("construction")]
        segs = [g for g in s["segments"] if g["kind"] == "line" and not g.get("construction")
                and math.hypot(g["end"][0] - g["start"][0], g["end"][1] - g["start"][1]) > 1e-7]
        if not arcs and not segs:
            return []

        def on_line(p, q, u):
            r = p - q
            return (r - u * r.dot(u)).Length < 1e-3

        axes = (V(1, 0, 0), V(0, 1, 0), V(0, 0, 1))
        found, seen, loose = [], set(), []
        for n, d in planes:
            for sign in (1, -1):
                z = n * sign
                origin = z * (d * sign)
                for axis in _face_axes(axes, z):
                    for flip in (1, -1):
                        x = axis * flip
                        y = z.cross(x)
                        centers = []
                        arcs_ok = True
                        for a in arcs:
                            c = origin + x * a["center"][0] + y * a["center"][1]
                            if not any(abs(r - a["radius"]) < 1e-6 * max(1.0, r) and (c - cc).Length < 1e-3
                                       and abs(abs(ax.dot(z)) - 1) < 1e-6 for cc, r, ax in circles):
                                arcs_ok = False
                                break
                            centers.append((round(c.x, 4), round(c.y, 4), round(c.z, 4)))
                        if not arcs_ok:
                            # r72 (arm left Sketch6: 2 arcs, 4 lines, on the slanted top face): the arcs are the
                            # new boss's own and match no circle of the part yet. Frames whose lines lie on the
                            # part's straight edges are kept after the arc-matched ones (at most 4).
                            if segs:
                                hits = 0
                                for g in segs:
                                    p0 = origin + x * g["start"][0] + y * g["start"][1]
                                    p1 = origin + x * g["end"][0] + y * g["end"][1]
                                    u = (p1 - p0).normalize()
                                    if any(abs(abs(u.dot(w)) - 1) < 1e-6 and on_line(p0, q, w) and on_line(p1, q, w)
                                           for q, w in lines):
                                        hits += 1
                                    elif any(on_line(p0, q, w) or on_line(p1, q, w) for q, w in lines):
                                        hits += 0.5   # an end on an edge of the face (arm left: (94.78, 0) on the corner)
                                key = ("lines", round(abs(d), 5), tuple(round(v, 6) for v in z), tuple(round(v, 6) for v in x))
                                if hits and key not in seen:
                                    seen.add(key)
                                    loose.append((-hits, len(loose), App.Placement(origin, App.Rotation(x, y, z, "ZXY"))))
                            continue
                        if True:
                            hits, ends = 0, []
                            for g in segs:
                                p0 = origin + x * g["start"][0] + y * g["start"][1]
                                p1 = origin + x * g["end"][0] + y * g["end"][1]
                                u = (p1 - p0).normalize()
                                if any(abs(abs(u.dot(w)) - 1) < 1e-6 and on_line(p0, q, w) and on_line(p1, q, w)
                                       for q, w in lines):
                                    hits += 1
                                ends.append((round(p0.x, 4), round(p0.y, 4), round(p0.z, 4)))
                            if not arcs and hits < len(segs):
                                continue
                            key = (tuple(sorted(centers)), tuple(sorted(ends)) if not arcs else (),
                                   round(abs(d), 5), tuple(round(abs(v), 6) for v in z))
                            if key in seen:
                                continue
                            seen.add(key)
                            rank = -hits if not arcs else 0       # arc sketches keep the r41 order
                            found.append((rank, len(found), App.Placement(origin, App.Rotation(x, y, z, "ZXY"))))
        found.sort(key=lambda t: (t[0], t[1]))
        if not found and not arcs:
            found = _depth_frames(planes, lines, segs, depth, on_line)
        loose.sort(key=lambda t: (t[0], t[1]))
        return [t[2] for t in found[:limit]] + [t[2] for t in loose[:4]]

    @staticmethod
    def round_profile_candidates(s, circles, axes, limit=8):
        """A profile of concentric full circles only (construction lines aside) is the same whatever the
        sketch's in-plane frame, so its frame need not start at the projected model origin: ValveBluePart1
        Sketch17 (r0.5 boss round the r0.35 hole of Sketch34) is drawn in a turned, shifted frame and no
        face_plane_candidates placement fits. Place the circle centre on each circular edge of the stored
        solid with the same radius, normal along that edge's axis (both ways); the feature step keeps the
        candidate that matches the stored solid best."""
        profile = [g for g in s["segments"] if not g.get("construction")]
        if not profile or any(g["kind"] != "arc" or not g.get("full_circle") for g in profile):
            return []
        c0 = profile[0]["center"]
        if any(abs(g["center"][0] - c0[0]) > 1e-7 or abs(g["center"][1] - c0[1]) > 1e-7 for g in profile):
            return []
        radii = [g["radius"] for g in profile]
        biggest = max(radii)
        out, seen = [], set()
        for cc, r, ax in circles:
            if abs(r - biggest) > 1e-6 * max(1.0, r):
                continue
            others = [q for q in radii if abs(q - biggest) > 1e-9]
            if others and not all(any(abs(q - r2) < 1e-6 * max(1.0, r2) and (c2 - cc).Length < 1e-6
                                      and abs(abs(a2.dot(ax)) - 1) < 1e-6 for c2, r2, a2 in circles)
                                  for q in others):
                continue
            for sign in (1, -1):
                z = ax * sign
                axis = min(axes, key=lambda a: abs(a.dot(z)))
                x = (axis - z * axis.dot(z)).normalize()
                y = z.cross(x)
                origin = cc - x * c0[0] - y * c0[1]
                key = (round(cc.x, 5), round(cc.y, 5), round(cc.z, 5), round(z.x, 6), round(z.y, 6), round(z.z, 6))
                if key in seen:
                    continue
                seen.add(key)
                out.append(App.Placement(origin, App.Rotation(x, y, z, "ZXY")))
                if len(out) >= limit:
                    return out
        return out

    def a_separate_body_pad(self, f):
        sketch = self.profile(f)
        if sketch is None:
            raise ValueError("Missing sketch for the native separate body")
        pad = self.body.newObject("PartDesign::Pad", "IndependentPad")
        pad.Label = f["name"]
        pad.BaseFeature = None
        pad.Profile = sketch
        pad.Length = f["depth"]
        pad.Refine = True
        if not self.recompute_ok(pad) or len(pad.Shape.Solids) != 1:
            raise ValueError(self.status_text(pad))
        sketch.Visibility = False
        self.made[f["name"]] = pad
        self.note(f["name"], "rebuilt", kind="separate_body_pad", end="blind")

    def a_body_combine(self, f):
        from .body_combine import BodyCombine

        stock, tool = (self.made[name] for name in f["parents"])
        combine = self.body.newObject("PartDesign::FeaturePython", "Combine")
        combine.Label = f["name"]
        combine.BaseFeature = stock
        BodyCombine(combine, tool, f["operation"], track_stock_corner=f.get("track_stock_corner", False))
        if not self.recompute_ok(combine) or len(combine.Shape.Solids) != 1:
            raise ValueError(self.status_text(combine))
        self.body.Tip = combine
        stock.Visibility = tool.Visibility = False
        self.made[f["name"]] = combine
        self.note(f["name"], "rebuilt", kind="body_combine", operation=f["operation"])

    SKETCH_ROW_TYPES = ("ProfileFeature", "3DProfileFeature")

    def profile(self, f):
        for p in f.get("parents", []):
            if p in self.made and self.made[p].TypeId == "Sketcher::SketchObject":
                return self.made[p]
        # r66: a feature whose own sketch did not rebuild is not built on the last sketch instead. gear- caddy
        # "shaft gear depression": Sketch8 (no geometry in the file) did not rebuild, the cut took Sketch4 again,
        # removed nothing and spent 101 s of the tree's 240 s on 313 variants.
        rows = {x.get("name"): x for x in (getattr(self, "tree", None) or {}).get("features", ())}
        for p in f.get("parents", []):
            row = rows.get(p)
            if row is not None and row.get("type") in self.SKETCH_ROW_TYPES and p not in self.made:
                self.__dict__.setdefault("_unbuilt_profile", {})[f.get("name")] = p
                return None
        return self.last_sketch

    def a_suppressed_cut(self, f):
        sketch = self.profile(f)
        pad = self.body.Tip
        if sketch is None or pad is None or pad.TypeId != "PartDesign::Pad":
            raise ValueError("Suppressed cut has no preceding pad and profile")
        pocket = self.body.newObject("PartDesign::Pocket", "Feature")
        try:
            pocket.Label = f["name"]
            pocket.Profile = sketch
            if f["end"] == "blind":
                pocket.Length = f["depth"]
            else:
                pocket.Type = "ThroughAll"
            pocket.Reversed = bool(f.get("reverse"))
            pocket.Refine = True
            if not self.recompute_ok(pocket) or pad.Shape.Volume-pocket.Shape.Volume <= 1e-8:
                raise ValueError("Configured pocket cannot make the editable cut")
            pocket.Suppressed = True
            if not self.recompute_ok(pocket):
                raise ValueError("FreeCAD could not apply the native cut suppression")
        except Exception:
            self._remove(pocket)
            self.body.Tip = pad
            raise
        sketch.Visibility = False
        pad.Visibility = False
        self.made[f["name"]] = pocket
        self.note(f["name"], "rebuilt", kind="cut", end=f["end"], suppressed=True)

    def shelled_later(self, f):
        """True when a Shell comes after feature f in the tree."""
        names = [g.get("name") for g in self.tree["features"]]
        if f.get("name") not in names:
            return False
        later = self.tree["features"][names.index(f["name"]) + 1:]
        return any(g.get("type") == "Shell" or g.get("kind") == "shell" for g in later)

    def common_later(self, f):
        """F9: True when a Combine with operation common comes after feature f in the tree.
        FW_CUT_DIRECTION_BEFORE_COMMON=0: False."""
        if os.environ.get("FW_CUT_DIRECTION_BEFORE_COMMON") == "0":
            return False
        names = [g.get("name") for g in self.tree["features"]]
        if f.get("name") not in names:
            return False
        later = self.tree["features"][names.index(f["name"]) + 1:]
        return any((g.get("type") == "Combine" or str(g.get("kind", "")).startswith("combine"))
                   and str(g.get("operation", "")).lower() == "common" for g in later)

    def _engraves_text(self, f):
        """True, with a note, for a cut or boss whose sketch has only a text (brazo1): the letters are not drawn."""
        for name in f.get("parents") or ():
            row = next((x["sketch"] for x in self.tree["features"] if x["name"] == name and "sketch" in x), None)
            if row and row.get("text") and all(part.get("construction") for part in row["segments"]):
                self.note(f["name"], "not rebuilt", kind="engraved text",
                          error="the text %s (%s) is not drawn" % tuple(row["text"][0]))
                return True
        return False

    def a_extrude(self, f):
        if self._engraves_text(f):
            return
        sk = self.profile(f)
        candidates = getattr(self, "plane_candidates", {}).get(sk.Name) if sk is not None else None
        if sk is not None and f.get("depth") and sk.Name in getattr(self, "face_search_sketches", {}) \
                and not any(g["kind"] == "arc" for g in self.face_search_sketches[sk.Name]["segments"]):
            # r42: a line-only face sketch of a blind extrude: only faces with a parallel stored face at the
            # extrude depth (the cut's floor, the boss's top) are tried, when there are any
            deep = self.face_plane_candidates(self.face_search_sketches[sk.Name], depth=f["depth"])
            stored = self.__dict__.get("stored_sketch_frames", {}).get(sk.Name)
            if stored is not None:
                # r102: the stored frame is kept first: the depth filter dropped it (baseplate stayed at 20.0)
                deep = [stored] + [c for c in (deep or []) if not c.isSame(stored, 1e-6)]
            if deep:
                candidates = self.plane_candidates[sk.Name] = deep
                sk.Placement = candidates[0]
                self.doc.recompute()
        principal = False
        if (not candidates and sk is not None and sk.Name in getattr(self, "face_search_sketches", {})
                and not f.get("selected_vertex") and self.ref is not None and not self.ref.isNull()
                and os.environ.get("FW_EXTRUDE_PRINCIPAL", "1") != "0"):
            # r61 (SLDPRT thread, base_plunger Sketch3 -> Boss-Extrude2: 34.8 % -> 0.97 % on the Right plane): a
            # sketch with no stored plane and no face that fits is tried on the origin planes, both normal senses,
            # as r60 does for revolves. The first one is the XY plane the sketch had before.
            candidates = principal_placements()
            principal = True
        if not candidates or len(candidates) < 2:
            return self.extrude_on_sketch(f)
        # sw2025-planes: the sketch's face is not stored; build on each candidate face and keep
        # the one that matches the stored solid best
        base_tip, made, log = self.body.Tip, dict(self.made), len(self.log)
        results = []
        pin = os.environ.get("FW_CANDIDATE_PIN", "1") != "0"
        won_var = {}
        spent = self.__dict__.setdefault("_feature_spent", {})
        import time
        loop_t0 = time.monotonic()
        for number, placement in enumerate(candidates):
            if pin:
                # r113: the faces together get one feature budget (r111 gave each face half a budget of its own:
                # clamp on r112, 6.0 found at 68 s, then four more faces of 181-variant searches ran the tree out of
                # time at 241 s). Out of time with a face built: the rest are left out.
                left = self.feature_budget() - (time.monotonic() - loop_t0)
                if left <= 0 and any(r[0] < float("inf") for r in results):
                    results.append((float("inf"), number))
                    continue
            before = set(o.Name for o in self.doc.Objects)
            sk.Placement = placement
            self.doc.recompute()
            err = float("inf")
            in_place = False
            if pin:
                # r111: each sketch face gets half the feature's budget of its own (r108 summed every pass, so the
                # later faces were tried with one variant each: clamp Extrude2, 6.0 found on face 5, then lost)
                # r113: or what is left of the faces' budget, if less
                spent[f["name"]] = self.feature_budget() - max(0.0, min(0.5 * self.feature_budget(), left))
                self.__dict__.setdefault("_extrude_var", {}).pop(f["name"], None)
            try:
                self.extrude_on_sketch(f)
                if f["name"] in self.made and self.made[f["name"]] is not made.get(f["name"]):
                    err = self.mismatch(self.tip_shape())
                    won_var[number] = self.__dict__.get("_extrude_var", {}).get(f["name"])
                    in_place = number == 0 and self._stored_place_stands(f, sk, base_tip, self.made[f["name"]], err)
            except Exception:
                pass
            self._drop_new(before, base_tip)
            self.made = dict(made)
            del self.log[log:]
            results.append((err, number))
            if in_place:
                break
        err, number = min(results)
        sk.Placement = candidates[number]
        self.doc.recompute()
        if pin and won_var.get(number) is not None:
            # r111: the winning face is built again with the variant it won with (clamp: the rebuild searched
            # again with no time left, tried 5 of 30 and ended at 0.75, 103.9 % against 6.0, 95.0 %)
            self.__dict__.setdefault("_pinned_variant", {})[f["name"]] = won_var[number]
        try:
            self.extrude_on_sketch(f)
        finally:
            self.__dict__.get("_pinned_variant", {}).pop(f["name"], None)
        if principal:
            self.plane_candidates[sk.Name] = [candidates[number]]   # later features on this sketch keep it
            if self.log and self.log[-1].get("feature") == f["name"]:
                self.log[-1].update(sketch_plane="origin plane " + PRINCIPAL_NAMES[number])
            return
        if self.log and self.log[-1].get("feature") == f["name"]:
            self.log[-1].update(sketch_face_candidate=number, sketch_face_candidates=len(candidates))

    def extrude_on_sketch(self, f):
        sk = self.profile(f)
        if sk is None:
            missing = self.__dict__.get("_unbuilt_profile", {}).get(f["name"])
            self.note(f["name"], "not rebuilt", kind="extrude",
                      error="its sketch %s did not rebuild" % missing if missing else "no sketch")
            return
        drawn = sk
        if f.get("picked_areas"):       # Selected Contours: only the areas the file names
            from . import picked_areas
            sk = picked_areas.profile_for(self, f, sk)
        if "selected_vertex" in f:
            from .body_transform import rotation_vertex_name
            selection = f["selected_vertex"]
            previous = self.made[selection["parent"]]
            vertex = rotation_vertex_name(previous, selection["point_mm"])
            pad = self.body.newObject("PartDesign::Pad", "Feature")
            try:
                pad.Label = f["name"]
                pad.Profile = sk
                pad.Refine = True
                pad.setExpression("Length", f"{previous.Name}.Shape.{vertex}.Point.z")
                if not self.recompute_ok(pad):
                    raise ValueError(self.status_text(pad))
            except Exception:
                self._remove(pad)
                self.body.Tip = previous
                raise
            sk.Visibility = previous.Visibility = False
            self.made[f["name"]] = pad
            self.note(f["name"], "rebuilt", kind="boss", end="up_to_vertex", vertex=vertex)
            return
        if f.get("flip_side_to_cut") and f.get("end") == "through_all_both" and not self.face_ok(sk):
            return self.a_open_boundary_cut(f, sk)
        if (f["type"] == "Cut" and f.get("end") == "through_all_both" and not f.get("flip_side_to_cut")
                and not f.get("thin") and not self.face_ok(sk)):
            # r52: an open contour that ends on the stock's edge, cut through all both ways, removes the region
            # the contour closes off with that edge (clamp.sldprt Cut-Extrude4: the keyhole slot, ends on the
            # x = 26.5 face). Kept only when it does not take the shape further from the file's.
            try:
                return self.a_open_boundary_cut(f, sk, keep_if_closer=True)
            except Exception as exc:
                self.note(f["name"], "open contour not closed", error=(str(exc) or type(exc).__name__)[:200])
        if (f["type"] == "Cut" and not f.get("both_directions")
                and f.get("start") in (None, 0) and "native_start" not in f):
            if (f.get("end") == "through_all" and any(row.get("stock_boundary") for row in self.log)
                    and self.face_ok(sk)):
                return self.a_profile_pocket(f, sk)
            if (f.get("end") == "blind" and len(self.log) >= 2 and self.log[-2].get("native_end_cap")
                    and self.log[-1].get("kind") == "sketch" and self.log[-1]["feature"] == sk.Label
                    and self.face_ok(sk)):
                return self.a_profile_pocket(f, sk)
        if f.get("center_cut_up_to_next") or f.get("rounded_thin_through_next"):
            previous = self.made[f["parents"][1]]
            if f.get("rounded_thin_through_next"):
                from .rounded_thin_profile import attach_wall_profile

                attach_wall_profile(sk, previous)
            pocket = self.body.newObject("PartDesign::Pocket","Feature")
            pocket.Label = f["name"]
            pocket.BaseFeature = previous
            pocket.Profile = sk
            pocket.Type = "UpToFirst"
            pocket.Refine = True
            if not self.recompute_ok(pocket):
                raise ValueError(self.status_text(pocket))
            self.made[f["name"]] = pocket
            self.note(f["name"],"rebuilt",kind="cut",end="up_to_next",direction_as_solidworks=True)
            return
        if f.get("selected_lateral_regions") or f.get("selected_tab_regions"):
            if f.get("selected_tab_regions"):
                from .tab_profile import FACE_NAMES, EightTabRegionProfile as Profile
                name, label = "EightTabRegionProfile", "Eight upright tab regions"
            else:
                from .lateral_profile import FACE_NAMES, SixRegionProfile as Profile
                name, label = "SixRegionProfile", "Six lateral selected regions"
            previous = self.made[f["parents"][1]]
            profile = self.body.newObject("PartDesign::FeaturePython", name)
            profile.Label = label
            Profile(profile, sk, range(14,28))
            pad = self.body.newObject("PartDesign::Pad", "Feature")
            pad.Label = f["name"]
            pad.BaseFeature = previous
            pad.Profile = profile, FACE_NAMES
            pad.Length = f["depth"]
            pad.Refine = True
            if not self.recompute_ok(pad):
                raise ValueError(self.status_text(pad))
            profile.Visibility = False
            self.made[f["name"]] = pad
            self.note(f["name"], "rebuilt", kind="boss", end="blind", direction_as_solidworks=True)
            return
        if "selected_slot_bores" in f:
            profile = selected_slot_profile(sk, *f["selected_slot_bores"])
            pad = self.body.newObject("PartDesign::Pad", "Feature")
            pad.Label = f["name"]
            pad.Profile = profile
            pad.Length = f["depth"]
            pad.Refine = True
            if not self.recompute_ok(pad):
                raise ValueError(self.status_text(pad))
            self.made[f["name"]] = pad
            self.note(f["name"], "rebuilt", kind="boss", end="blind", direction_as_solidworks=True)
            return
        name = f["name"].lower()
        if f["type"] in ("Cut", "CutThin") or name.startswith("cut"):
            ops = (True,)
        elif name.startswith(("boss", "base", "extrude")) or (
                "boss" in name.replace("-", " ").split() and "cut" not in name):
            # "plate boss" (food_processor drive shaft plate): a boss whose core a later hole removes scores
            # worse than a cut one feature at a time, so the name decides, as for "Boss-Extrude"
            ops = (False,)
        else:
            ops = self.extrusion_ops(f)
        end = f.get("end")

        if f.get("thin"):
            return self.a_thin(f)
        if f.get("flip_side_to_cut") and ops == (True,) and f.get("start") in (None, 0) and self.a_flipped_cut(f, drawn, sk):
            return

        def make(var):
            cut, rev, mode, start = var[:4]
            taper = var[4] if len(var) > 4 else 0
            a, b = self.interval(cut, rev, mode, f)
            shift = start if b > 0 else -start  # the start offset runs the way the extrusion goes
            if mode == "up_to_sheet":
                edges = self.profile_edges(sk)
                a, b = (a, _reach(sk, edges, f["_named_sheet"], shift, b)) if b > 0 else (
                    _reach(sk, edges, f["_named_sheet"], shift, a), b)
            prof = self.region_profile(f, sk, cut, a, b, shift)
            o = self.body.newObject("PartDesign::Pocket" if cut else "PartDesign::Pad", "Feature")
            o.Label = f["name"]
            o.Profile = prof
            o.Refine = True
            o.Reversed = rev
            self.set_extent(o, cut, mode, f, 2 * self.scale)
            if taper:
                # sw2025-draft: draft while extruding; the inward/outward sense is not in the
                # tree, so both signs are tried and the stored solid decides
                o.TaperAngle = taper * f["draft"]
                if mode == "two" and f.get("draft2") and "TaperAngle2" in o.PropertiesList:
                    o.TaperAngle2 = taper * f["draft2"]
            return o

        d = self.dimension_draft(f)
        if d is not None:
            # F2 (tiny-diff group): weldarm Extrude5 reads draft 0.0 though D3 is 11 degrees; SOLIDWORKS runs the
            # inward draft out to a point 4.759 long (depth 5), where OpenCascade's tapered pad fails: the length
            # stops just short of the apex
            f = dict(f, draft=d)
            self.note(f["name"], "draft from dimension", draft=round(d, 6))
        if f.get("draft") and os.environ.get("FW_DRAFT_APEX_CLAMP") != "0":
            # F2b: whatever gave the draft (the reader since reader050-ai, or the dimension above), a one-circle
            # draft longer than its apex stops just short of it (weldarm Extrude5: 4.759 of 5)
            apex = self.apex_length(sk, f["draft"])
            if apex is not None and f.get("depth") and f["depth"] >= apex:
                f = dict(f, depth=apex * (1 - 1e-5))
                self.note(f["name"], "draft stops at its apex", draft=round(f["draft"], 6), depth=f["depth"])
        modes = self.extrude_modes(f, sk)
        named = self._named_end(f, sk) if end in ("up_to_surface", "offset_from_surface") else None
        if named is not None and end == "offset_from_surface":
            from .offset_end import round_ends_on, stored_radius
            radius = stored_radius(self.ref, named[0], float(f["end_offset"])) if (
                f.get("end_offset") and not f.get("translate_surface") and round_ends_on()) else None
            f, named = dict(f, _named_end=named[0], _end_radius=radius), None
            if radius:          # the end is a face of the stored part, so a length is no choice
                modes = [m for m in modes if m == "up_to_offset"] or modes
        if named is not None:
            f = dict(f, _named_end=named[0], _named_reach=named[1])
            # The length to a face parallel to the sketch does the same. So does the length to the farthest point on
            # another face when all behind it is inside the body: OCC can't end on a round face that the profile only
            # just reaches (AX108C: a boss as wide as the ball it ends in)
            reach = _farthest_hit(sk, named[0].Surface) if named[1] is None else named[1]
            own = ["up_to_named"] + ([abs(reach)] if reach else [])
            modes = own + [m for m in modes if m not in own]
        elif end == "up_to_surface" and f.get("end_face"):
            from . import named_face
            sheet = named_face.sheet(self.tree.get("source_path"), f["end_face"])
            if sheet is not None:
                f, modes = dict(f, _named_sheet=sheet), ["up_to_sheet"]
        # up to a face: a length that stops a hair past a round face scores the same; the file's end condition wins
        tie = 2e-5 * self.ref_vol if any(m in ("up_to_face", "up_to_first", "up_to_curved", "up_to_offset") or (
            isinstance(m, str) and m.startswith("up_to_plane:")) for m in modes) else 1e-9
        want = bool(f.get("reverse"))
        before = self.mismatch(self.tip_shape())
        start0 = abs(f.get("start_offset") or 0.0) if f.get("start") == 3 else 0.0  # "From: Offset", newer exports
        tapers = (-1, 1, 0) if f.get("draft") else (None,)
        # Which way "From: Offset" runs is not always witnessed in the file (the reader says
        # "offset start direction has no consistent signed placement witness"): the opposite
        # sign is tried after the usual one, and the stored solid decides. A tie keeps the usual one.
        offsets = (start0, -start0) if start0 else (start0,)
        senses = (want, not want)
        if not ops[0] and self.shelled_later(f):
            # A boss that a later Shell hollows: nothing matches the stored solid yet, and the flipped
            # boss (buried in the body) often scores best. Keep the direction the file gives
            # (SyringePart1 Boss-Extrude2, the 9 mm tip, went into the barrel).
            senses = (want,)
        if ops == (True,) and self.common_later(f):
            # F9 (group2): a cut in a body that a later Combine (common) trims with another body is scored
            # before that body exists, so the reversed through-all (con-rod Cut-Extrude1: 11.4 mm up instead of
            # 3.2 mm down) wins on air the common takes away anyway; the file's direction is kept
            senses = (want,)
        variants = [(c, r, m, s) + ((t,) if t is not None else ()) for s in offsets for c in ops for m in modes
                    for t in tapers for r in senses]
        # an end that is the same on both sides is the same solid reversed: which one scored better was noise, and OCC rounds
        # the edges of one of the two only (part2_sldprt Boss-Extrude3, 2.182 and 2.187 %)
        variants = [v for v in variants if v[1] == senses[0] or v[3] or v[2] not in ("mid_plane", "through_all_both")]
        variants = self._same_cut_variants(f, sk, variants)
        next_boss = named is None and ops == (False,) and end == "through_next" and _file_end_walls_on()
        if next_boss:
            # its own end in the file's direction first: when that leaves almost nothing over, a length can't do better
            # (model mania 2006 Boss-Extrude2: 30 s for 16 lengths)
            obj, err, var = self.try_variants(
                f["name"], make, [v for v in variants if isinstance(v[2], str) and v[1] == want], tie)
            next_boss = obj is not None and err < before and self.pct(err) < self.NEXT_END_PCT
            if obj is not None and not next_boss:
                self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj), obj.BaseFeature)
        if not next_boss:
            obj = None
            self._pre_floor = self._boss_past_floor(f, sk) if not any(ops) else (
                self._cut_floor(f, sk) if all(ops) else None)
            variants = self._floor_order(variants, tie)
        try:
            if named is None and ops == (True,) and end == "through_next" and _file_end_walls_on():
                # the ends themselves first: a length only stands in for one that FreeCAD can't build
                # (ValveTransparentPart2: 24 lengths, 18 s for each of its two cuts)
                obj, err, var = self.try_variants(f["name"], make, [v for v in variants if isinstance(v[2], str)], tie)
                if obj is not None and err >= before - 1e-6 * self.ref_vol:
                    self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj), obj.BaseFeature)
                    obj = None
            for end_mode in own if named is not None else ():
                # the file names the end face: other ends are tried only when that one doesn't build or help
                mine = [v for v in variants if v[2] == end_mode and (not reach or (v[1] == v[0]) == (reach > 0))]
                obj, err, var = self.try_variants(f["name"], make, mine, tie)
                if obj is not None and err < before - 1e-6 * self.ref_vol and (
                        named[1] is not None or end_mode == "up_to_named" or _stops_before(obj, named[0].Surface)):
                    break
                self.note(f["name"], "named end face not used", end=end_mode, errors=self.variant_errors[:4],
                          mismatch=self.pct(err) if obj is not None else None)
                if obj is not None:
                    self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj), obj.BaseFeature)
                    obj = None
            if obj is None:
                obj, err, var = self.try_variants(f["name"], make, variants, tie)
        finally:
            self._pre_floor = None
        no_offset_end = [e for e in self.variant_errors if "up_to_offset" in e]
        skip_offsets = False
        if ((obj is None or err >= before - 1e-6 * self.ref_vol or self._loose_piece_outside(obj))
                and self._areas_unread(f, sk)):
            # The whole sketch changes nothing, or leaves a loose piece that the stored solid does not have, and it has
            # several closed areas: SOLIDWORKS used only some of them, and the file did not say which (ValveBluePart1
            # Cut-Extrude18: a 0.7 circle in a converted 1.0 one, the ring between them was cut and not the bore;
            # Boss-Extrude4: four arrows, one of them beside the part)
            plain = var if obj is not None else None
            if obj is not None:
                self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj), obj.BaseFeature)
            self.contour_sketches.add(sk.Label)
            obj2, err2, var2 = self.try_variants(f["name"], make, variants, tie)
            if obj2 is not None and err2 < min(before, err) - 1e-6 * self.ref_vol:
                obj, err, var = obj2, err2, var2
                self.note(f["name"], "areas of the sketch chosen", mismatch=self.pct(err), before=self.pct(before))
            else:
                if obj2 is not None:
                    self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj2), obj2.BaseFeature)
                self.contour_sketches.discard(sk.Label)
                obj, err = None, float("inf")
                if plain is not None:
                    obj, err, var = self.try_variants(f["name"], make, [plain], tie)
        if (obj is not None and err >= before - 1e-6 * self.ref_vol and var[1] != want and len(senses) == 2
                and var[2] == "blind" and not var[3] and os.environ.get("FW_EXTRUDE_CAP_FACE", "1") != "0"
                and os.environ.get("FW_CAP_BEFORE_OFFSETS", "1") != "0"):
            # sgbudget r2: the r71 end-face check, before the offset starts. shaft gear "bottom boss": the
            # reversed boss (buried, changes nothing) won the score, so 12 offset starts were tried (55 s of the
            # 240 s budget) and r71 then built the file's direction anyway (5.923 % vs 6.079 % before). When the
            # file's direction ends on a flat face of the stored solid, the winner's does not, AND it brings the
            # part closer, "nothing helps from the sketch plane" is not true: it is kept and no offset is tried.
            mine = (var[0], want) + tuple(var[2:])
            if (self._cap_on_stored_face(sk, var[0], want, f)
                    and not self._cap_on_stored_face(sk, var[0], var[1], f)):
                keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj)
                self._drop_new(keep, obj.BaseFeature)
                obj2, err2, var2 = self.try_variants(f["name"], make, [mine], tie)
                if obj2 is not None and err2 < before - 1e-6 * self.ref_vol:
                    self.note(f["name"], "file direction kept", reason="its end face is a face of the stored solid",
                              score_winner=self.pct(err), file_direction=self.pct(err2), before=self.pct(before),
                              offsets="not tried")
                    obj, err, var = obj2, err2, var2
                    skip_offsets = True
                else:
                    if obj2 is not None:
                        keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj2)
                        self._drop_new(keep, obj2.BaseFeature)
                    obj, err, var = self.try_variants(f["name"], make, [var], tie)
        if (not skip_offsets and (obj is None or err >= before - 1e-6 * self.ref_vol)
                and not (obj is not None and (len(senses) == 1 or self._starts_on_sketch(f, sk)))):
            # Nothing helps from the sketch plane: try starting at an offset (not in the export),
            # at the distances of the exact solid's faces that are parallel to the sketch
            starts = [s for s in self.reach_lengths(sk) if s < self.scale][:6]
            extra = [(c, r, m, s) + ((t,) if t is not None else ()) for c in ops for m in modes
                     if m not in ("mid_plane", "through_all_both")
                     for s in starts for t in tapers for r in senses]
            if modes == ["blind"] and f.get("depth") and not f.get("start_offset"):
                # Older files whose end spec the reader could not decode ("compact end-spec layout is
                # incomplete") read as Blind: a Mid Plane of the same depth is tried when nothing from the
                # sketch plane helped (link_plunger Base-Extrude: 12.7 mm, -6.35..6.35, 109 % off as Blind)
                extra = [(c, senses[0], "mid_plane", 0.0) + ((t,) if t is not None else ())
                         for c in ops for t in tapers] + extra
            if extra:
                failed = list(self.variant_errors)
                if obj is not None:  # take it out again; it competes with the offsets below
                    keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj)
                    self._drop_new(keep, obj.BaseFeature)
                plain = var if obj is not None else None
                extra = self._same_cut_variants(f, sk, ([var] if obj is not None else []) + extra)
                self._pre_floor = self._boss_past_floor(f, sk) if not any(ops) else (
                    self._cut_floor(f, sk) if all(ops) else None)
                extra = self._floor_order(extra, tie)
                try:
                    obj2, err2, var2 = self.try_variants(f["name"], make, extra, tie)
                finally:
                    self._pre_floor = None
                obj, err, var = obj2, err2, var2
                if obj is None:
                    self.variant_errors = failed + self.variant_errors
                elif plain is None and err > before + 1e-6 * self.ref_vol and ops[0]:
                    # Nothing built from the sketch plane and the offset that did build leaves the part
                    # further from the stored solid: no evidence for it (ValveBluePart1 Cut-Extrude24,
                    # mid-plane, cut the whole body away from a guessed offset). Leave the cut out.
                    keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj)
                    self._drop_new(keep, obj.BaseFeature)
                    self.variant_errors = failed + ["offset start %s made the part worse (%.4g -> %.4g)"
                                                    % (var[3], before, err)]
                    obj, err = None, float("inf")
                elif plain is not None and var != plain and err > before + 1e-6 * self.ref_vol:
                    # An offset start that leaves the part further from the stored solid than before
                    # the feature is no evidence of an offset: keep the sketch-plane start. (r11 also
                    # dropped offsets that only tied, which broke ValveBluePart1 Boss-Extrude7.) (SyringePart1: the barrel
                    # is shelled later, so nothing helps at first, and a 1 mm offset start that was
                    # a hair better pushed the loft and the tip off their sketches.)
                    keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj)
                    self._drop_new(keep, obj.BaseFeature)
                    obj, err, var = self.try_variants(f["name"], make, [plain], tie)
        if (obj is not None and var[1] != want and len(senses) == 2 and var[2] == "blind" and not var[3]
                and os.environ.get("FW_EXTRUDE_CAP_FACE", "1") != "0"):
            # r71: the reversed way won on the score only. A boss scored before the later features (saddle
            # Extrude2: down into the loft's room scores better than up, before Loft1 exists) is checked by its
            # end face: when the file's direction ends on a flat face of the stored solid and the winner's does
            # not, the file's direction is built.
            mine = (var[0], want) + tuple(var[2:])
            file_cap = self._cap_on_stored_face(sk, var[0], want, f)
            won_cap = self._cap_on_stored_face(sk, var[0], var[1], f)
            # r75: say what the check saw (saddle Extrude2 on r72: nothing in the log said why it did not fire)
            self.note(f["name"], "end face check", file_direction_ends_on_stored_face=file_cap,
                      winner_ends_on_stored_face=won_cap, stored_flat_faces=len(self._stored_planes()),
                      file_direction_end=self._cap_point(sk, var[0], want, f))
            if file_cap and not won_cap:
                keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj)
                self._drop_new(keep, obj.BaseFeature)
                obj2, err2, var2 = self.try_variants(f["name"], make, [mine], tie)
                if (obj2 is not None and err2 >= before - 1e-6 * self.ref_vol
                        and os.environ.get("FW_EXTRUDE_CAP_FACE_STRICT") == "1"):
                    # the file's direction does not even bring the part closer: no case for it
                    # r77: only with FW_EXTRUDE_CAP_FACE_STRICT=1. The end-face evidence is enough on its own:
                    # saddle Extrude2, up to the slab top at y = 78.14, scores 86.3 % against 80.8 % before it
                    # (later cuts take most of it away), and the reversed way (55.5 %) left the part at 42.8 %.
                    self.note(f["name"], "file direction not kept", reason="it does not bring the part closer",
                              before=self.pct(before), file_direction=self.pct(err2))
                    keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj2)
                    self._drop_new(keep, obj2.BaseFeature)
                    obj2 = None
                if obj2 is not None:
                    self.note(f["name"], "file direction kept", reason="its end face is a face of the stored solid",
                              score_winner=self.pct(err), file_direction=self.pct(err2), before=self.pct(before))
                    obj, err, var = obj2, err2, var2
                else:
                    obj, err, var = self.try_variants(f["name"], make, [var], tie)
        if (obj is not None and not var[0] and end in ("up_to_surface", "through_next")
                and not isinstance(var[2], str) and os.environ.get("FW_UPTO_OVERSHOOT", "1") != "0"):
            obj, err, var = self._upto_overshoot(f, make, obj, err, var, modes, tie, before)
        if obj is not None and not var[0]:
            obj, err, var = self._file_end_kept(f, sk, make, obj, err, var, modes, tapers, start0, want, tie, before)
        if obj is not None and var[0] and end == "through_next" and var[2] == "through_all":
            obj, err, var = self._next_only(f, make, obj, err, var, modes, tie)
        if (f.get("draft") and not ops[0] and not f.get("thin")
                and (obj is None or err >= before - 1e-6 * self.ref_vol)):
            # F2d: a drafted one-circle boss that brought nothing (weldarm Extrude5 on r118: the tapered pad to
            # 1e-5 short of the apex did not build the file's way; the reversed one sank into the body, 18.581
            # before and after) is tried as the cone it is: r, 0, apex length, along the sketch normal
            if self.draft_cone_spec(sk, f["draft"]) is not None:
                if obj is not None:       # out while the cones are scored; rebuilt below if they lose
                    keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj)
                    self._drop_new(keep, obj.BaseFeature)
                cone = self._draft_cone(f, sk, min(before, err))
                if cone is not None:
                    obj, err, var = cone
                elif obj is not None:
                    obj, err, var = self.try_variants(f["name"], make, [var], tie)
        if obj is not None:
            self.made[f["name"]] = obj
        if obj is not None and var[1] != want:
            # why the file's own direction lost (for the log)
            sw_errs = [e for e in getattr(self, "variant_errors", []) if e.startswith("(%s, %s," % (var[0], want))]
            if sw_errs:
                self.note(f["name"], "file direction failed", errors=sw_errs[:4])
        if obj is not None and end == "offset_from_surface" and var[2] != "up_to_offset":
            self.note(f["name"], "offset end replaced by a length", length=var[2],
                      errors=no_offset_end[:4])
        if obj is not None and f.get("end") in ("up_to_surface", "through_next") and not isinstance(var[2], str):
            # r76: a length won over the file's up-to end: say why the up-to modes lost (for the log)
            ups = [e for e in getattr(self, "variant_errors", []) if "up_to_" in e]
            self.note(f["name"], "up-to end replaced by a length", length=var[2], errors=ups[:4])
            if not var[0] and err > before + 1e-6 * self.ref_vol and self._adds_only_outside(obj):
                # census 26.3: shaft gear insert "grip ribs" (up to surface, 0.1 mm rib on the rim): no up-to
                # face is found and the guessed 4.3 mm rib lies wholly outside the stored solid, which has no
                # ribs at all, so the file built nothing there. Left out; its 24-copy pattern then has nothing
                # to copy (it had made the part worse, 29.277 % -> 29.389 %, and the part ended 0.005 % off).
                keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj)
                self._drop_new(keep, obj.BaseFeature)
                self.made.pop(f["name"], None)
                self.__dict__.setdefault("_empty_in_file", set()).add(f["name"])
                self.note(f["name"], "left out", kind="boss", reason="no up-to face found and every length adds "
                          "material only outside the stored solid (it built nothing in the file)",
                          length_tried=var[2], before=self.pct(before), with_it=self.pct(err))
                return
        if obj is not None:
            self.__dict__.setdefault("_extrude_var", {})[f["name"]] = var   # r111: what this build ended as
            if f.get("picked_areas"):
                picked_areas.link(self, f, obj, drawn, sk)
            elif obj.TypeId in ("PartDesign::Pad", "PartDesign::Pocket") and obj.Profile:
                from . import picked_areas
                label, source, faces = self.__dict__.get("_region_copies", {}).get(obj.Profile[0].Name, (None, None, ()))
                if label == obj.Profile[0].Label and source is drawn:
                    picked_areas.link(self, f, obj, drawn, obj.Profile[0], faces)
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="cut" if var[0] else "boss",
                  end=f.get("end"), built_as=(var[2] if obj is not None else None),
                  direction_as_solidworks=(var[1] == want), mismatch=self.pct(err),
                  **({"start_offset": var[3]} if var[3] else {}),
                  **({"draft_sign": var[4]} if len(var) > 4 else {}))

    def _starts_on_sketch(self, f, sk):
        """True when the file says From: Sketch Plane, and where the sketch lies. Then no other start is tried when the
        extrusion doesn't bring the part closer yet, because a later feature trims it (Model mania 2003 Boss-Extrude4: 14
        tries, 82 of the 240 s)."""
        if os.environ.get("FW_FILE_START") == "0" or "start" not in f or f["start"] != 0:
            return False
        row = next((g for g in self.tree["features"] if g.get("name") == sk.Label and "sketch" in g), None)
        if row is None:
            return False
        planes = {g["name"] for g in self.tree["features"] if g.get("kind") == "plane"}
        return bool(row["sketch"].get("face_frame") or planes.intersection(row.get("parents") or ()))

    @staticmethod
    def draft_cone_spec(sk, deg):
        """F2d: (centre, radius, apex length) of a one-circle sketch in its own coordinates, or None.
        FW_DRAFT_CONE=0: None."""
        if os.environ.get("FW_DRAFT_CONE") == "0" or not deg:
            return None
        try:
            geos = [g for i, g in enumerate(sk.Geometry) if not sk.getConstruction(i)]
        except Exception:
            return None
        if len(geos) != 1 or type(geos[0]).__name__ != "Circle":
            return None
        r = geos[0].Radius
        return geos[0].Center, r, r / math.tan(math.radians(abs(deg)))

    def _draft_cone(self, f, sk, bar):
        """F2d: the better of the cone both ways along the sketch normal, if it scores under ``bar`` (the part
        before this feature, or the variant search's winner). Returns (cone, err, var) or None."""
        spec = self.draft_cone_spec(sk, f["draft"])
        if spec is None or self.ref is None:
            return None
        c, r, h = spec
        tip0 = self.body.Tip
        centre = sk.Placement.multVec(c)
        n = sk.Placement.Rotation.multVec(V(0, 0, 1))
        best = None
        for sense in (1.0, -1.0):
            names = set(o.Name for o in self.doc.Objects)
            self.body.Tip = tip0
            o = self.body.newObject("PartDesign::AdditiveCone", "Feature")
            o.Label = f["name"]
            try:
                o.MapMode = "Deactivated"
            except Exception:
                pass
            o.Radius1, o.Radius2, o.Height = r, 0.0, h
            o.Placement = App.Placement(centre, App.Rotation(V(0, 0, 1), n * sense))
            o.Refine = True
            ok = self.recompute_ok(o) and o.Shape.isValid()
            e = self.mismatch(o.Shape) if ok else float("inf")
            self._drop_new(names, tip0)          # scored; the winner is built again below
            if best is None or e < best[0]:
                best = (e, sense)
        self.body.Tip = tip0
        if best is None or best[0] >= bar - 1e-6 * self.ref_vol:
            return None
        e, sense = best
        o = self.body.newObject("PartDesign::AdditiveCone", "Feature")
        o.Label = f["name"]
        try:
            o.MapMode = "Deactivated"
        except Exception:
            pass
        o.Radius1, o.Radius2, o.Height = r, 0.0, h
        o.Placement = App.Placement(centre, App.Rotation(V(0, 0, 1), n * sense))
        o.Refine = True
        if not self.recompute_ok(o):
            self._drop_new(set(x.Name for x in self.doc.Objects) - {o.Name}, tip0)
            self.body.Tip = tip0
            return None
        self.body.Tip = o
        self.note(f["name"], "drafted boss built as a cone", radius=r, length=h, sense=sense, mismatch=self.pct(e))
        return o, e, (False, (sense < 0) != bool(f.get("reverse")), "blind", 0.0, -1)

    UPTO_EXTRA_WON = 0.01      # share of the stored volume
    UPTO_EXTRA_STOP = 0.002
    UPTO_EXTRA_RATIO = 0.15    # r94: or a tenth-ish of the longer one's, when that is 2 % or more
    UPTO_EXTRA_RATIO_FROM = 0.02

    def _areas_unread(self, f, sk):
        """True for a sketch used whole that has more than one closed area. FW_AREAS_UNREAD=0: never."""
        if os.environ.get("FW_AREAS_UNREAD", "1") == "0" or self.ref is None or f.get("selected_areas") \
                or f.get("picked_areas"):
            return False
        try:
            return not self.needs_regions(sk) and 1 < len(self.sketch_regions(sk)) <= 12
        except Exception:
            return False

    def _loose_piece_outside(self, obj):
        """True when a boss leaves a solid of its own that has nothing in common with the stored solid."""
        base = getattr(obj, "BaseFeature", None)
        if base is None or self.ref is None or len(obj.Shape.Solids) <= len(base.Shape.Solids):
            return False
        return any(common_volume(solid, self.ref) < 1e-3 * solid.Volume for solid in obj.Shape.Solids
                   if solid.distToShape(base.Shape)[0] > 1e-6 * self.scale)

    def _own_body(self, f):
        """True when the stored part keeps what this boss adds as a body of its own beside the one it stands on:
        'Merge result' was off, which older files do not tell the reader (ValveBluePart1 Boss-Extrude5 and 7).
        Switch: Mod/FreeWorks/SolidWorksFiles BodiesAsStored (default on), FW_BODIES_AS_STORED=0/1 wins."""
        flag = os.environ.get("FW_BODIES_AS_STORED")
        if flag == "0" or f.get("merge") is not None or self.ref is None or len(self.ref.Solids) < 2 or self._is_cut(f):
            return False
        if flag is None and not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
                "BodiesAsStored", True):
            return False
        obj = self.made.get(f["name"])
        base = getattr(obj, "BaseFeature", None)
        if base is None or obj is not self.body.Tip or not hasattr(obj, "AddSubShape") or not base.Shape.Solids:
            return False
        from .body_flow import feature_piece
        piece = feature_piece(obj)
        if not piece.Solids or piece.Volume < 1e-6 * self.ref_vol:
            return False
        stands_on = [solid for solid in base.Shape.Solids if solid.distToShape(piece)[0] < 1e-6 * self.scale]
        least = 1e-6 * self.ref_vol
        mine, theirs = set(), set()
        for index, stored in enumerate(self.ref.Solids):
            if common_volume(piece, stored) > least:
                mine.add(index)
            if any(common_volume(solid, stored) > least for solid in stands_on):
                theirs.add(index)
        apart = bool(mine and theirs) and not mine & theirs
        self._bodies_as_stored = apart or self.__dict__.get("_bodies_as_stored", False)
        return apart

    def _bodies_joined(self, f):
        """True when a boss after one that _own_body set apart melted bodies that only touch each other."""
        obj = self.made.get(f["name"])
        base = getattr(obj, "BaseFeature", None)
        return bool(self.__dict__.get("_bodies_as_stored") and base is not None and obj is self.body.Tip
                    and hasattr(obj, "AddSubShape") and len(obj.Shape.Solids) < len(base.Shape.Solids))

    def _keep_apart(self, f):
        """Sets the bodies apart that the stored part keeps apart at this boss. A failure leaves the tree as built."""
        try:
            own = f["name"] in self.made and self._own_body(f)
            if own or self._bodies_joined(f):
                self.start_new_body(f, join=not own)
        except Exception as exc:
            self.note(f["name"], "bodies not kept apart", error=(str(exc) or type(exc).__name__)[:200])

    def _pattern_apart(self, f):
        """Sets the bodies apart that a pattern melted, when the stored part has more bodies than the pattern leaves."""
        obj = self.made.get(f["name"])
        base = getattr(obj, "BaseFeature", None)
        if (obj is None or obj is not self.body.Tip or base is None or self.ref is None or not hasattr(obj, "Originals")
                or not obj.Originals or not len(obj.Shape.Solids) < min(len(base.Shape.Solids), len(self.ref.Solids))):
            return
        from .body_flow import PatternBodies
        feature = self.body.newObject("PartDesign::FeaturePython", "PatternBodies")
        feature.Label = f["name"] + " (bodies)"
        PatternBodies(feature, obj, base)
        self.body.Tip = feature
        if self.recompute_ok(feature):
            self.note(f["name"], "bodies kept apart", bodies=len(feature.Shape.Solids))
            return
        error = self.status_text(feature)
        self._drop_new(set(o.Name for o in self.doc.Objects) - {feature.Name}, obj)
        self.note(f["name"], "bodies not kept apart", error=error)

    def _keep_pieces(self, f):
        """SOLIDWORKS asks which bodies to keep when a cut takes the part into pieces, and shows no feature for the ones it
        deletes; the file only has the number of bodies the cut leaves. When there are more here, and just that many have
        anything in common with the stored part, the others go with a Body-Delete/Keep behind the cut, as in FreeWorks'
        own Bodies to Keep (AX-122C Cut-Revolve1). FW_KEEP_PIECES=0: never."""
        obj = self.made.get(f["name"])
        base = getattr(obj, "BaseFeature", None)
        if (not f.get("bodies_made") or os.environ.get("FW_KEEP_PIECES") == "0" or self.ref is None or base is None
                or obj is not self.body.Tip or len(base.Shape.Solids) != 1):
            return
        pieces = obj.Shape.Solids
        if len(pieces) <= f["bodies_made"]:
            return
        stay = [index for index, solid in enumerate(pieces) if common_volume(solid, self.ref) > 1e-3 * solid.Volume]
        if len(stay) != f["bodies_made"]:
            self.note(f["name"], "more bodies than in the file", bodies=len(pieces), of_the_file=f["bodies_made"],
                      in_the_stored_part=len(stay))
            return
        before = {o.Name for o in self.doc.Objects}
        try:
            from swstyle import bodycheck
            keep = bodycheck.keep(obj, stay)
            if not keep.isValid() or len(keep.Shape.Solids) != len(stay) or self.body.Tip is not keep:
                raise ValueError("the bodies to keep are not left")
        except Exception as exc:
            self._drop_new(before, obj)
            self.note(f["name"], "bodies not deleted", error=(str(exc) or type(exc).__name__)[:200])
            return
        self.note(f["name"], "bodies to keep", bodies=len(stay), deleted=len(pieces) - len(stay),
                  mismatch=self.pct(self.mismatch(self.tip_shape())))

    def _stored_place_stands(self, f, sk, base, obj, err):
        """True when a boss on the sketch place that the file itself stores (not one guessed from the faces) brings
        the part closer and its side walls stand on or in the stored solid: no other face is tried then.

        A part made of two like halves has a second place where the same boss scores better (clamp Extrude2 fills a
        groove of the half it is on; on the other half, a moved copy that is not there yet, it adds more).
        Switch: as _file_end_kept."""
        if (self._is_cut(f) or self.ref is None or base is None or base.Shape.isNull() or not _file_end_walls_on()
                or sk.Name not in self.__dict__.get("stored_sketch_frames", {})
                or not sk.Placement.isSame(self.stored_sketch_frames[sk.Name], 1e-6)
                or err >= self.mismatch(base.Shape) - 1e-6 * self.ref_vol):
            return False
        return self._walls_stand(sk, obj, base.Shape)[0] >= 0.9

    @staticmethod
    def _is_cut(f):
        return f.get("operation") == "cut" or f.get("type") == "Cut"

    def _file_end_kept(self, f, sk, make, obj, err, var, modes, tapers, start0, want, tie, before):
        """The end the file gives a boss (Up To Next, or its depth) instead of the length or the way round that
        scored better, when the walls of that boss stand on or in the stored solid.

        A hole or cut that comes later takes the core of a boss away, so the full boss scores worse than a stub
        (pin Extrude2: Up To Next is 7 long with a 5.5 hole through it, and 1.0 won) or than none at all
        (ValveBluePart1 Boss-Extrude12: a 1.0 rod that a 0.7 cut makes a tube, and 0.67 won). Its walls stay.
        A second side read off the stored solid is not questioned: it adds what the file's end lacks (middle-gear).
        Switch: Mod/FreeWorks/SolidWorksFiles FileEndWhenWallsStand (default on), FW_FILE_END_WALLS=0/1 wins."""
        end = f.get("end")
        mode = "up_to_first" if end == "through_next" else "blind" if end in (None, "blind") and f.get("depth") else None
        if (mode is None or mode not in modes or self.ref is None or tapers != (None,) or f.get("both_directions")
                or isinstance(var[2], tuple)
                or (var[2] in (mode, "up_to_next") and var[1] == want and not (end is None and err >= before - 1e-6 * self.ref_vol))
                or not _file_end_walls_on()):
            return obj, err, var
        base = getattr(obj, "BaseFeature", None)
        if base is None or base.Shape.isNull():
            return obj, err, var
        volume, tried = abs(obj.Shape.Volume), []
        ways = [(way, mode) for way in ((want, not want) if end is None else (want,))]     # not read: either way round
        ways += [(want, "up_to_next")] if end == "through_next" and "up_to_next" in modes else []
        self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj), base)
        for way, stop in ways:
            mine = (var[0], way, stop, start0)
            obj2, err2, var2 = self.try_variants(f["name"], make, [mine], tie)
            if obj2 is None:
                tried.append("%s: not built" % (mine,))
                continue
            stand, points = self._walls_stand(sk, obj2, base.Shape)
            tried.append("%s: %.2f of %d wall points" % (mine, stand, points))
            if stand >= 0.9 and abs(abs(obj2.Shape.Volume) - volume) > 1e-5 * self.ref_vol:
                self.note(f["name"], "end of the file kept", reason="the walls of the boss stand on the stored solid",
                          instead_of=str(var), built=str(mine), score_winner=self.pct(err), mismatch=self.pct(err2),
                          tried=tried)
                return obj2, err2, var2
            self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj2), base)
        self.note(f["name"], "end of the file not kept", tried=tried)
        return self.try_variants(f["name"], make, [var], tie)

    def _next_only(self, f, make, obj, err, var, modes, tie):
        """A cut Through Next takes away the next wall only. Through all can score better while what a later feature cuts
        out of a wall further on is still there (ValveTransparentPart2 Cut-Extrude10: 24.5 of the 52.8 mm3 of the far wall
        stay in SOLIDWORKS). The end of the file is taken when it cuts at all and a fifth of the rest stays in the stored
        solid. Switch: as _file_end_kept."""
        base = getattr(obj, "BaseFeature", None)
        if self.ref is None or base is None or base.Shape.isNull() or not _file_end_walls_on():
            return obj, err, var
        whole = obj.Shape.copy()
        self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj), base)
        for stop in ("up_to_next", "up_to_first"):
            if stop not in modes:
                continue
            mine = (var[0], var[1], stop) + tuple(var[3:])
            obj2, err2, var2 = self.try_variants(f["name"], make, [mine], tie)
            if obj2 is None:
                continue
            taken = abs(base.Shape.Volume) - abs(obj2.Shape.Volume)
            more = abs(obj2.Shape.Volume) - abs(whole.Volume)
            try:
                rest = obj2.Shape.cut(whole)
                stays = abs(rest.common(self.ref).Volume) if rest.Volume > 0.5 * more else 0.0
            except Exception:
                stays = 0.0
            if min(taken, more) > 1e-5 * self.ref_vol and stays >= 0.2 * more:
                self.note(f["name"], "end of the file kept", reason="the wall behind the next one stands in the stored solid",
                          instead_of=str(var), built=str(mine), score_winner=self.pct(err), mismatch=self.pct(err2),
                          stays="%.3f of %.3f" % (stays, more))
                return obj2, err2, var2
            self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj2), base)
        return self.try_variants(f["name"], make, [var], tie)

    def _walls_stand(self, sk, obj, base):
        """(share, number) of points on a boss's side walls that lie on or in the stored solid; points inside the
        solid before it do not count."""
        n = sk.Placement.Rotation.multVec(V(0, 0, 1))
        tol = 1e-4 * max(1.0, self.scale)
        good = count = 0
        tool = obj.AddSubShape.copy()       # kept in the feature's own placement
        tool.Placement = obj.Placement.multiply(tool.Placement)
        for face in tool.Faces:
            try:
                u0, u1, v0, v1 = face.ParameterRange
                middle = face.normalAt(0.5 * (u0 + u1), 0.5 * (v0 + v1))
                if abs(middle.dot(n)) > 0.999 and type(face.Surface).__name__ == "Plane":
                    continue        # an end face: a later cut may move it
                for i in range(4):
                    for j in range(5):
                        u, v = u0 + (u1 - u0) * (i + 0.5) / 4, v0 + (v1 - v0) * (j + 0.5) / 5
                        point = face.valueAt(u, v)
                        if not face.isPartOfDomain(u, v) or base.isInside(point, tol, True):
                            continue
                        count += 1
                        good += self.ref.isInside(point, tol, True)
            except Exception:
                continue
        return (good / count if count >= 5 else 0.0), count

    def _upto_overshoot(self, f, make, obj, err, var, modes, tie, before):
        """r93: an up-to-next / up-to-surface boss whose winning length adds material the stored solid does not
        have (over UPTO_EXTRA_WON of it) is tried again with the stop modes and the shorter lengths, scored so
        that material outside the stored solid counts 50 times. One that adds next to nothing outside it
        (UPTO_EXTRA_STOP) and still brings the part closer is kept: a boss up to the next face never runs past
        it, and the score alone rewards running on into room a later feature fills (pin Extrude2: 22.5 won at
        38.4 % but left Extrude3 nothing to add, 31.5 % at the end; 1.0 ended at 3.87 %). FW_UPTO_OVERSHOOT=0
        turns it off."""
        try:
            base = obj.BaseFeature.Shape if obj.BaseFeature is not None else None
            e0 = 0.0
            if base is not None and not base.isNull():
                e0 = abs(base.Volume) - self._checked_common(base)

            def added_extra(o):
                sh = o.Shape
                return abs(sh.Volume) - self._checked_common(sh) - e0
            won_extra = added_extra(obj)
        except Exception:
            return obj, err, var
        if won_extra <= self.UPTO_EXTRA_WON * self.ref_vol:
            return obj, err, var
        shorter = [m for m in modes if m in ("up_to_first", "up_to_next", "up_to_face", "up_to_curved")
                   or (not isinstance(m, str) and m < var[2] - 1e-9)]
        seen = self.__dict__.get("_seen_vc", {})
        best = clean = None
        listed = []      # r98: (mode, extra %, mismatch %) of each shorter variant scored, for the log
        for m in shorter:
            cand = (var[0], var[1], m) + tuple(var[3:])
            vc = seen.get((f["name"], cand))
            if vc is None:
                continue
            vol, common = vc
            extra, missing = vol - common - e0, self.ref_vol - common
            err_c = vol + self.ref_vol - 2 * common
            score = 50 * max(extra, 0.0) + max(missing, 0.0)
            if best is None or score < best[0]:
                best = (score, cand, extra, err_c)
            # r95: one that runs past nothing at all (under UPTO_EXTRA_STOP) is what "up to next" builds; among
            # those the one that brings the part closest wins (pin Extrude2 on r94: 5.0, 0.308 % outside, won the
            # 50x score over 1.0; on r91 1.0 led to 3.87 %)
            listed.append((m, self.pct(extra), self.pct(err_c)))
            if extra <= self.UPTO_EXTRA_STOP * self.ref_vol and (clean is None or err_c < clean[3]):
                clean = (score, cand, extra, err_c)
        ratio = float(os.environ.get("FW_UPTO_EXTRA_RATIO", self.UPTO_EXTRA_RATIO))
        bar = max(self.UPTO_EXTRA_STOP * self.ref_vol,
                  ratio * won_extra if won_extra >= self.UPTO_EXTRA_RATIO_FROM * self.ref_vol else 0.0)
        if best is None:
            # the shorter ones were not scored (left out on volume alone): search them, as r93 did
            return self._upto_research(f, make, obj, err, var, shorter, tie, before, won_extra, added_extra, bar)
        if (clean is not None and best[2] <= bar and best[3] < before - 1e-6 * self.ref_vol
                and clean[3] < before - 1e-6 * self.ref_vol and os.environ.get("FW_UPTO_CLEAN", "1") != "0"):
            # going short anyway: the clean one is taken (only then, so a part that stays long is not changed)
            best = clean
        _s, cand, stop_extra, err_c = best
        if not (stop_extra <= bar and err_c < before - 1e-6 * self.ref_vol):
            self.note(f["name"], "up-to end stays long", longer_extra=self.pct(won_extra), shorter=cand[2],
                      shorter_extra=self.pct(stop_extra), shorter_mismatch=self.pct(err_c), bar=self.pct(bar),
                      scored_shorter=listed, not_scored=[m for m in shorter if m not in [x[0] for x in listed]])
            return obj, err, var
        keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj)
        self._drop_new(keep, obj.BaseFeature)
        failed = list(getattr(self, "variant_errors", []))
        obj2, err2, var2 = self.try_variants(f["name"], make, [cand], tie)
        if obj2 is not None:
            self.note(f["name"], "up-to end kept short", reason="the longer length ran past the stored solid",
                      longer=var[2], longer_extra=self.pct(won_extra), longer_mismatch=self.pct(err),
                      built_as=var2[2], extra=self.pct(stop_extra), mismatch=self.pct(err2), bar=self.pct(bar),
                      scored_shorter=listed, not_scored=[m for m in shorter if m not in [x[0] for x in listed]])
            return obj2, err2, var2
        self.variant_errors = failed
        return self.try_variants(f["name"], make, [var], tie)

    def _upto_research(self, f, make, obj, err, var, shorter, tie, before, won_extra, added_extra, bar):
        if not shorter:
            return obj, err, var
        cands = [(var[0], var[1], m) + tuple(var[3:]) for m in shorter]
        keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj)
        self._drop_new(keep, obj.BaseFeature)
        failed = list(getattr(self, "variant_errors", []))
        self.choice_score = self._strict_choice_score
        try:
            obj2, err2, var2 = self.try_variants(f["name"], make, cands, tie)
        finally:
            self.__dict__.pop("choice_score", None)
        stop_extra = None
        if obj2 is not None:
            try:
                stop_extra = added_extra(obj2)
            except Exception:
                stop_extra = None
        if stop_extra is not None and stop_extra <= bar and err2 < before - 1e-6 * self.ref_vol:
            self.note(f["name"], "up-to end kept short", reason="the longer length ran past the stored solid",
                      longer=var[2], longer_extra=self.pct(won_extra), longer_mismatch=self.pct(err),
                      built_as=var2[2], extra=self.pct(stop_extra), mismatch=self.pct(err2), bar=self.pct(bar))
            return obj2, err2, var2
        if obj2 is not None:
            keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj2)
            self._drop_new(keep, obj2.BaseFeature)
        self.variant_errors = failed
        self.note(f["name"], "up-to end stays long", longer_extra=self.pct(won_extra),
                  shorter=(var2[2] if obj2 is not None else None),
                  shorter_extra=(self.pct(stop_extra) if stop_extra is not None else None), bar=self.pct(bar))
        return self.try_variants(f["name"], make, [var], tie)

    def curved_surface_lengths(self, sk, most=8):
        """r103: for each cylinder (axis square to the extrusion) or sphere of the stored solid ahead of the sketch,
        the distance along the sketch normal at which the profile's rim farthest from the axis meets the surface,
        d - sqrt(R^2 - h^2), and the nearest meeting point, d - R. h: largest offset of the profile from the axis."""
        out = []
        try:
            n = sk.Placement.Rotation.multVec(V(0, 0, 1))
            o = sk.Placement.Base
            pts = []
            for e in sk.Shape.Edges:
                pts += e.discretize(9)
            if not pts:
                # r104: the sketch is not recomputed yet when the modes are listed (piston male Sketch001: 0 edges):
                # its geometry, placed
                for i, g in enumerate(getattr(sk, "Geometry", ()) or ()):
                    try:
                        if sk.getConstruction(i):
                            continue
                    except Exception:
                        pass
                    try:
                        pts += [sk.Placement.multVec(V(q)) for q in g.toShape().discretize(9)]
                    except Exception:
                        continue
            if not pts:
                return []
            for face in self.ref.Faces:
                surf = face.Surface
                kind = type(surf).__name__
                if kind == "Cylinder":
                    axis, at, R = V(surf.Axis), V(surf.Center), float(surf.Radius)
                    side = axis.cross(n)
                    if side.Length <= 1e-6:
                        continue
                    side = side * (1.0 / side.Length)
                    h = max(abs((V(p) - at).dot(side)) for p in pts)
                elif kind == "Sphere":
                    at, R = V(surf.Center), float(surf.Radius)
                    h = 0.0
                    for p in pts:
                        w = V(p) - at
                        w = w - n * w.dot(n)
                        h = max(h, w.Length)
                else:
                    continue
                if h >= R:
                    continue
                d = abs((at - o).dot(n))
                for x in (d - (R * R - h * h) ** 0.5, d - R):
                    x = round(x, 6)
                    if x > 1e-6 and x not in out:
                        out.append(x)
        except Exception:
            return []
        return sorted(out)[:most]

    UPTO_PLANES = 6

    def ref_plane_stops(self, sk):
        """r114: "up_to_plane:x,y,z,nx,ny,nz" modes: the planes of the stored solid's flat faces that are slanted to
        the sketch (an end face parallel to it is a length already) and lie across the profile's path, nearest first,
        at most UPTO_PLANES. FW_UPTO_PLANE=0 turns them off."""
        out = []
        try:
            ref = self.ref
            if ref is None or ref.isNull():
                return out
            n = sk.Placement.Rotation.multVec(V(0, 0, 1))
            n = n * (1.0 / n.Length)
            edges = self.profile_edges(sk)
            if not edges:
                return out
            box = Part.makeCompound(edges).BoundBox
            if not getattr(sk, "Shape", None) or not sk.Shape.Edges:
                box = Part.makeCompound([e.transformGeometry(sk.Placement.toMatrix()) for e in edges]).BoundBox
            else:
                box = sk.Shape.BoundBox
            c = box.Center
            reach = max(ref.BoundBox.DiagonalLength, 1.0) * 2.0
            seen = []
            for face in ref.Faces:
                surf = face.Surface
                if type(surf).__name__ != "Plane":
                    continue
                nf = surf.Axis
                nf = nf * (1.0 / nf.Length)
                dn = n.dot(nf)
                if abs(dn) < 0.05 or abs(dn) > 0.999:
                    continue
                pf = face.CenterOfMass
                t = (pf - c).dot(nf) / dn
                if abs(t) < 1e-6 or abs(t) > reach:
                    continue
                # the face must lie where the profile goes: its box meets the profile's box carried along n by t
                fb = face.BoundBox
                moved = c + n * t
                half = box.DiagonalLength * 0.5 + 1e-6
                if (fb.XMin - half > moved.x or fb.XMax + half < moved.x or fb.YMin - half > moved.y
                        or fb.YMax + half < moved.y or fb.ZMin - half > moved.z or fb.ZMax + half < moved.z):
                    continue
                off = pf.dot(nf)
                if any(abs(nf.dot(m) - 1.0) < 1e-9 and abs(off - o2) < 1e-6 for m, o2 in seen):
                    continue
                seen.append((nf, off))
                out.append((abs(t), "up_to_plane:%.9g,%.9g,%.9g,%.9g,%.9g,%.9g" % (pf.x, pf.y, pf.z, nf.x, nf.y, nf.z)))
        except Exception:
            return []
        out.sort(key=lambda x: x[0])
        return [m for _t, m in out[:self.UPTO_PLANES]]

    def curved_reach_lengths(self, sk):
        """Distances from the sketch plane to the axis of each cylinder, cone or sphere of the stored solid,
        measured along the sketch normal (either way): a boss run up to a round face, pushed on to its axis,
        adds nothing past the face while the round body is solid there. The score decides."""
        out = []
        try:
            n = sk.Placement.Rotation.multVec(V(0, 0, 1))
            o = sk.Placement.Base
            for face in self.ref.Faces:
                surf = face.Surface
                kind = type(surf).__name__
                if kind in ("Cylinder", "Cone"):
                    axis, at = V(surf.Axis), V(surf.Center if kind == "Cylinder" else surf.Apex)
                    if axis.cross(n).Length <= 1e-6:
                        continue  # the axis runs along the extrusion: no single stop
                elif kind == "Sphere":
                    at = V(surf.Center)
                else:
                    continue
                d = round(abs((at - o).dot(n)), 6)
                if d > 1e-6 and d not in out:
                    out.append(d)
        except Exception:
            return []
        return sorted(out)[:6]

    def _stored_planes(self):
        held = self.__dict__.get("_stored_planes_of")
        if held is not None and held[0] is self.ref:
            return held[1]
        planes = []
        try:
            for face in self.ref.Faces:
                if type(face.Surface).__name__ == "Plane":
                    planes.append((V(face.Surface.Axis), V(face.Surface.Position), face))
                    continue
                # r75: a flat face the stored solid carries as a B-spline (Parasolid faces often come in that
                # way) is a plane too
                try:
                    pl = face.findPlane(1e-4)
                except Exception:
                    pl = None
                if pl is not None:
                    planes.append((V(pl.Axis), V(pl.Position), face))
        except Exception:
            pass
        self._stored_planes_of = (self.ref, planes)
        return planes

    def _cap_point(self, sk, cut, rev, f):
        """The far end of a blind extrude's centre line, in model coordinates (for the log)."""
        try:
            a, b = self.interval(cut, rev, "blind", f)
            z = b if abs(b) >= abs(a) else a
            p = sk.Shape.BoundBox.Center + sk.Placement.Rotation.multVec(V(0, 0, 1)) * z
            return [round(p.x, 3), round(p.y, 3), round(p.z, 3)]
        except Exception as e:
            return "not found: %s" % e

    def _cap_on_stored_face(self, sk, cut, rev, f):
        """True when a blind extrude's far end (cut, rev) lies in the plane of a flat face of the stored solid
        (saddle: the slab's top at y = 78.14; the reversed end, y = 14.64, is in no face's plane)."""
        try:
            a, b = self.interval(cut, rev, "blind", f)
            z = b if abs(b) >= abs(a) else a
            pl = sk.Placement
            n = pl.Rotation.multVec(V(0, 0, 1))
            centre = sk.Shape.BoundBox.Center
            p = centre + n * z
            for axis, pos, _face in self._stored_planes():
                if axis.cross(n).Length <= 1e-6 and abs((p - pos).dot(axis)) <= 1e-3:
                    return True
        except Exception:
            return False
        return False

    # ------------------------------------------- r54: sketches the reader could not read
    def unused_unread_sketch(self, f):
        """r54: a sketch row with no geometry read that no feature of the tree uses (link2, clip2, paddle,
        piston female: 3DSketch1/2, the path of a motion study, not of a feature)."""
        if f.get("type") not in ("ProfileFeature", "3DProfileFeature") or "sketch" in f:
            return False
        users = self.__dict__.get("_parent_names")
        if users is None:
            users = set()
            for g in self.tree.get("features", ()):
                users.update(g.get("parents") or ())
                users.update(g.get("bend_lines") or ())
            self._parent_names = users
        return f["name"] not in users

    def a_sketch_placeholder(self, f):
        """The row is kept (an empty, hidden sketch of the same name), so the tree reads as SOLIDWORKS'; no
        solid depends on it, so the part can still open as a tree."""
        sk = self.body.newObject("Sketcher::SketchObject", "Sketch")
        sk.Label = f["name"]
        sk.MapMode = "Deactivated"
        sk.Visibility = False
        self.made[f["name"]] = sk
        self.note(f["name"], "placeholder", kind="sketch",
                  error="sketch geometry not read; no feature uses it")

    def a_flipped_cut(self, f, drawn, sk):
        """Flip side to cut: everything outside the sketch goes. True when it is built. drawn: the sketch of the file,
        sk: the same, or the outline of the areas picked in it."""
        from swstyle import flipside

        def make(var):
            o = self.body.newObject("PartDesign::Pocket", "Feature")
            o.Label = f["name"]
            o.Profile = sk
            o.Refine = True
            o.Reversed = var[1]
            self.set_extent(o, True, var[0], f, 2 * self.scale)
            if f.get("draft"):
                o.TaperAngle = var[2] * f["draft"]
            flipside.set_flipped(o, True)
            return o

        if not self.face_ok(sk):
            return False
        kept, base = set(o.Name for o in self.doc.Objects), self.body.Tip
        sk.recompute()          # the outline is taken over as external geometry: not from a sketch that is touched
        want = bool(f.get("reverse"))
        variants = [(mode, sense, taper) for mode in self.extrude_modes(f, sk) for taper in ((-1, 1) if f.get("draft") else (0,))
                    for sense in (want, not want)]
        obj, err, var = self.try_variants(f["name"], make, variants)
        if obj is None:
            self.note(f["name"], "flip side to cut not built", errors=self.variant_errors[:3])
            return False
        self.made[f["name"]] = obj
        if drawn is not sk and not self._flip_on_picks(f, obj, drawn, sk):
            del self.made[f["name"]]
            self._drop_new(kept, base)
            raise ValueError("Flip side to cut on the picked areas gives another solid")
        drawn.Visibility = False
        self.note(f["name"], "rebuilt", kind="cut", end=f.get("end"), built_as=var[0], flip_side_to_cut=True,
                  direction_as_solidworks=var[1] == want, mismatch=self.pct(err))
        return True

    def _flip_on_picks(self, f, pocket, drawn, sk):
        """The flipped cut on the areas picked in the file's own sketch, or still on their copied outline when these
        don't make the same cut. False when flipping it again gives another solid."""
        from swstyle import flipside
        from . import picked_areas

        before = pocket.Shape.copy()
        flipside.set_flipped(pocket, False)
        pocket.recompute()
        if pocket.isValid():
            picked_areas.link(self, f, pocket, drawn, sk)
        flipside.set_flipped(pocket, True)
        self.doc.recompute()
        return pocket.isValid() and picked_areas._same_shape(before, pocket.Shape)

    def a_open_boundary_cut(self, f, sketch, keep_if_closer=False):
        from .open_cut_profile import OpenBoundaryCut

        previous = self.body.Tip
        before = self.mismatch(self.tip_shape()) if keep_if_closer and self.ref is not None else None
        if previous is None or not any(self.made.get(name) is sketch for name in f.get("parents", ())):
            raise ValueError("The open cut requires its original sketch and preceding solid")
        pocket = self.body.newObject("PartDesign::FeaturePython", "OpenBoundaryCut")
        try:
            pocket.Label = f["name"]
            pocket.BaseFeature = previous
            OpenBoundaryCut(pocket, sketch)
            if not self.recompute_ok(pocket):
                raise ValueError(self.status_text(pocket))
            if before is not None:
                after = self.mismatch(pocket.Shape)
                if after > before + max(1e-6, 1e-4 * self.ref_vol):
                    raise ValueError("closing the open contour on the stock edge made the shape worse "
                                     "(%s%% -> %s%%)" % (self.pct(before), self.pct(after)))
        except Exception:
            self._remove(pocket)
            self.body.Tip = previous
            raise
        sketch.Visibility = previous.Visibility = False
        self.made[f["name"]] = pocket
        self.note(f["name"], "rebuilt", kind="cut", end="through_all_both", stock_boundary=True)

    def a_profile_pocket(self, f, sketch):
        previous = self.body.Tip
        if previous is None or not any(self.made.get(name) is sketch for name in f.get("parents", ())):
            raise ValueError("The pocket requires its original sketch and preceding solid")
        pocket = self.body.newObject("PartDesign::Pocket", "Feature")
        try:
            pocket.Label = f["name"]
            pocket.BaseFeature = previous
            pocket.Profile = sketch
            if f["end"] == "through_all":
                pocket.Type = "ThroughAll"
            else:
                pocket.Length = f["depth"]
            pocket.Reversed = f.get("reverse", False)
            pocket.Refine = True
            if not self.recompute_ok(pocket) or previous.Shape.Volume - pocket.Shape.Volume <= 1e-7:
                raise ValueError("The native pocket direction did not remove material")
        except Exception:
            self._remove(pocket)
            self.body.Tip = previous
            raise
        sketch.Visibility = previous.Visibility = False
        self.made[f["name"]] = pocket
        self.note(f["name"], "rebuilt", kind="cut", end=f["end"], direction_as_solidworks=True)

    @staticmethod
    def extrusion_ops(f):
        """F7 (tiny-diff group): the cut senses tried for an extrude whose name says neither boss nor cut. The
        tree's type "Extrusion" is a boss (cuts are "Cut"/"CutThin"): shaft gear insert "grip ribs" lies inside the
        solid, so the boss changes nothing, the cut tied it and won, and its 0.1 mm slits stayed (0.007 % off).
        FW_EXTRUSION_IS_BOSS=0: both, as before."""
        if os.environ.get("FW_EXTRUSION_IS_BOSS") != "0" and f.get("type") == "Extrusion" \
                and f.get("operation") in (None, "join"):
            return (False,)
        return (False, True)

    @staticmethod
    def dimension_draft(f):
        """F2: the extrude's draft angle (degrees) from its D3 dimension when the tree's draft is 0: an angle
        0..90 degrees whose shown text agrees with the stored value (as extrude_draft.py reads it). None if the
        tree has a draft already or there is none. FW_DRAFT_FROM_DIMENSION=0: None."""
        if os.environ.get("FW_DRAFT_FROM_DIMENSION") == "0" or f.get("draft"):
            return None
        if f.get("type") not in ("Extrusion", "Cut") or f.get("thin"):
            return None
        for d in f.get("dimensions") or []:
            if not str(d.get("name", "")).startswith("D3@"):
                continue
            text, value = str(d.get("text", "")), d.get("system_value")
            m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*\u00b0\s*$", text)
            if not m or not isinstance(value, (int, float)):
                continue
            deg = float(m.group(1))
            if 0 < deg < 90 and abs(math.degrees(value) - deg) < 0.5 * 10 ** -(len(m.group(1).partition(".")[2]) or 0) + 1e-9:
                return math.degrees(value)
        return None

    @staticmethod
    def apex_length(sk, deg):
        """F2: how far an inward draft of ``deg`` runs on a one-circle profile before it closes to a point.
        F2c: the sketch's own geometry first (its Shape can be empty before a recompute, and holds construction
        edges on some sketches: weldarm Extrude5 got None), the Shape's edges as before after that."""
        r = None
        try:
            geos = [g for i, g in enumerate(sk.Geometry) if not sk.getConstruction(i)]
            if len(geos) == 1 and type(geos[0]).__name__ == "Circle":
                r = geos[0].Radius
        except Exception:
            r = None
        if r is None:
            try:
                edges = [e for e in sk.Shape.Edges]
                if len(edges) == 1 and edges[0].isClosed() and hasattr(edges[0].Curve, "Radius"):
                    r = edges[0].Curve.Radius
            except Exception:
                r = None
        if not r or not deg:
            return None
        return r / math.tan(math.radians(abs(deg)))

    def _adds_only_outside(self, obj):
        """True when obj adds material (over its base feature) and none of it lies in the stored solid.
        FW_UPTO_EMPTY_DROP=0: always False (the length guess is kept, as before)."""
        if os.environ.get("FW_UPTO_EMPTY_DROP", "1") == "0" or self.ref is None:
            return False
        try:
            base = obj.BaseFeature.Shape if getattr(obj, "BaseFeature", None) is not None else None
            added = obj.Shape.cut(base) if base is not None and not base.isNull() else obj.Shape
            vol = abs(added.Volume)
            if vol <= 1e-9 * self.ref_vol:
                return False
            return common_volume(added, self.ref) <= 1e-6 * vol
        except Exception:
            return False

    def new_names(self, obj):
        """obj, the profile sketch made for it (a profile sketch that is not in the tree) and the
        up-to-surface helpers made for it (binder and surface patch)."""
        out = {obj.Name}
        prof = getattr(obj, "Profile", None)
        prof = prof[0] if isinstance(prof, tuple) else prof
        if prof is not None and prof not in self.made.values():
            from . import picked_areas
            if not picked_areas.is_profile(self, prof):
                out.add(prof.Name)
        face = getattr(obj, "UpToFace", None)
        binder = face[0] if isinstance(face, tuple) else face
        if binder is not None and binder.Name.startswith(("UpToSurfaceBinder", "UpToPlaneBinder")):
            out.add(binder.Name)
            out.update(o.Name for o, _ in binder.Support if o.Name.startswith(("UpToSurface", "UpToPlane")))
        return out

    @staticmethod
    def _second_depth_dimension(f):
        """g2-F12: the feature's own D2 length (mm) when the tree reads one direction only, else None.
        FW_EXTRUDE_D2_TWO=0: None."""
        if os.environ.get("FW_EXTRUDE_D2_TWO") == "0":
            return None
        for d in f.get("dimensions") or ():
            name = str(d.get("name", ""))
            if name != "D2@%s" % f.get("name") or d.get("type", 2) != 2:
                continue
            text = str(d.get("text", ""))
            if "\u00b0" in text or "<" in text:
                return None
            try:
                v = float(d["system_value"]) * 1000.0 if d.get("system_value") is not None else float(text)
            except (TypeError, ValueError, KeyError):
                return None
            return v if v > 1e-9 else None
        return None

    def _offset_surface_lengths(self, sk, off):
        """g2-F12: distances from the sketch plane to stored planar faces parallel to it that lie off (mm) beyond a
        parallel planar face of the body as it is now (an end "offset from surface")."""
        try:
            n = sk.Placement.Rotation.multVec(V(0, 0, 1))
            o = sk.Placement.Base
            tip = self.tip_shape()
            if tip is None:
                return []
            have = set()
            for fc in tip.Faces:
                if fc.Surface.TypeId == "Part::GeomPlane" and abs(abs(fc.normalAt(0, 0).dot(n)) - 1) <= 1e-6:
                    have.add((fc.Vertexes[0].Point - o).dot(n))
            tol = 1e-6 * max(1.0, float(self.scale))
            out = []
            for fc in self.ref.Faces:
                if fc.Surface.TypeId != "Part::GeomPlane" or abs(abs(fc.normalAt(0, 0).dot(n)) - 1) > 1e-6:
                    continue
                t = (fc.Vertexes[0].Point - o).dot(n)
                if abs(t) > tol and any(abs(abs(t) - abs(h) - off) <= tol and t * h > 0 for h in have):
                    d = round(abs(t), 6)
                    if d not in out:
                        out.append(d)
            return sorted(out)[:4]
        except Exception:
            return []

    def extrude_modes(self, f, sk):
        end = f.get("end")
        if end in ("blind",) and not f.get("both_directions"):
            modes = ["blind"]
            d2 = self._second_depth_dimension(f)
            if d2 is not None and sk is not None:
                # g2-F12 (middle-gear "inner bosses"): D1 1.4 and D2 1.4 but no second direction read. SW's second
                # direction is "offset from surface": 1.4 past the bottom relief's floor (z 0.7 -> -0.7), 4.28 from
                # the sketch at z 3.58. Tried: D2 itself, and each length to a stored face that lies D2 beyond a
                # face of the body as it is now. Blind stays first and wins a tie.
                modes += [("two", d) for d in [d2] + self._offset_surface_lengths(sk, d2) if ("two", d) not in modes]
        elif f.get("both_directions") and end == "blind" and f.get("end2") in ("through_next", "up_to_surface"):
            # pin.sldprt Extrude3: blind, then "up to next" the other way; the second length is
            # read off the exact solid's faces parallel to the sketch
            modes = (["two_up_to_first"]
                     + (["two_up_to_next"] if f["end2"] == "through_next" and _file_end_walls_on() else [])
                     + [("two", d) for d in self.reach_lengths(sk)])
        elif (f.get("both_directions") and end == "blind"
              and f.get("end2") == "through_all" and f.get("operation") == "cut"):
            depth = f.get("depth")
            if type(depth) not in (int, float) or not math.isfinite(depth) or depth <= 0:
                raise ValueError("A blind first direction requires a positive finite depth")
            modes = ["blind_then_through_all"]
        elif f.get("both_directions") and end == "blind":
            modes = ["two"]
        elif f.get("both_directions") and end == "through_all" and f.get("end2") == "blind":
            if not f.get("depth2", 0) > 0:
                raise ValueError("A blind second direction requires a positive depth")
            modes = ["through_all_then_blind"]
        elif end in ("through_all", "mid_plane"):
            modes = [end]
        elif end == "offset_from_surface" and f.get("end_length"):
            # the face with the file's offset; else the length SOLIDWORKS evaluated
            modes = ["up_to_offset", float(f["end_length"])]
        elif end == "through_all_both" and f.get("operation") == "join":
            # the file says both, so one side is not tried: AX-103C lost half of its arm, because what a later flipped
            # cut trims off counted as too much
            modes = [end]
        elif end in ("other", "through_all_both"):  # 9 = through all, both directions
            modes = ["through_all_both", "through_all"]
        else:  # up to next / surface / vertex / body: lengths read off the exact shape
            modes = (["blind"] if f.get("depth") else []) + self.reach_lengths(sk)
            if end in ("up_to_surface", "through_next"):
                # r76: lengths to the axis of each round face ahead (piston female Boss-Extrude2: a D95 ring
                # up to a R47.5 cylinder it meets edge-on; FreeCAD's up-to-face fails on the grazing rim and
                # every flat-face length stops short, 1.69 % of the part missing)
                modes += [d for d in self.curved_reach_lengths(sk) if d not in modes]
                # r103: lengths to the round surface itself where the profile's far rim meets it (piston male
                # Boss-Extrude2: sketch 740 from the R47.5 cylinder's axis; FreeCAD's up-to prism stops at x 150, a
                # fixed reach tied to the base's size, and 740 runs into the R25 bore; 740 - sqrt(47.5^2 - 25^2)
                # ends inside the cylinder wall, so what pokes past the surface is in material already)
                if os.environ.get("FW_SURFACE_LENGTHS", "1") != "0":
                    modes += [d for d in self.curved_surface_lengths(sk) if d not in modes]
                # the face it stops at, as FreeCAD finds it: a length stops on a plane, and where the
                # surface is round it leaves an edge SOLIDWORKS does not have (1.Piston Boss-Extrude1).
                # They come first and win a near tie (see tie in a_extrude): a length that pokes a hair through
                # a round wall scores the same.
                stops = ["up_to_face", "up_to_first"] if end == "up_to_surface" else (
                    ["up_to_first", "up_to_next", "up_to_face"] if _file_end_walls_on() else ["up_to_first", "up_to_face"])
                if end == "up_to_surface" and os.environ.get("FW_UPTO_CURVED", "1") != "0":
                    stops.append("up_to_curved")
                if end == "up_to_surface" and os.environ.get("FW_UPTO_PLANE", "1") != "0":
                    stops += self.ref_plane_stops(sk)
                modes = stops + modes
                if end == "through_next" and self._is_cut(f) and self._outline_off_the_body(sk):
                    # SOLIDWORKS goes through the next material there is. FreeCAD's up to first stops where that begins, so
                    # the cut takes nothing away (AX 116 A Cut-Extrude1 and 2, drawn 120 mm below the body)
                    modes.insert(0, "through_all")
            if end is None and not f.get("depth"):
                # end condition not read at all: a cut from a mid plane through a round part (food_processor
                # drive shaft pin hole) is "through all, both directions", which no single length gives
                modes = self._floor_lengths_first(f, sk, modes)
                modes += ["through_all", "through_all_both"]
        return modes

    def _outline_off_the_body(self, sk):
        """True when no point of the sketch's outline lies in or on the body so far."""
        tip = self.tip_shape()
        try:
            return tip is not None and not tip.isNull() and not any(
                tip.isInside(edge.valueAt(edge.FirstParameter + part * (edge.LastParameter - edge.FirstParameter)), 1e-4, True)
                for edge in sk.Shape.Edges for part in (0.02, 0.35, 0.65))
        except Exception:
            return False

    NEXT_END_PCT = 1.0      # % mismatch at which a boss Up To Next keeps that end without trying lengths
    FLOOR_EXACT_PCT = 0.01   # % mismatch at which a floor-first length ends the search (FW_FLOOR_EXACT_STOP=0: off)

    def _floor_lengths_first(self, f, sk, modes):
        """sgbudget r1: end condition not read and no depth: the lengths to the stored solid's flat faces are
        tried nearest first (shaft gear Cut-Extrude1: 4.3, 5.1, 7.9, then 8.4, the right one, out of time after
        4 of 14 at 6 s each on the 78-tooth body). A length whose far plane holds the whole sketch outline as
        edges of the stored solid (the floor of a blind cut, the end of a boss) goes first; the others keep
        their order. FW_FLOOR_FIRST=0 turns it off."""
        if os.environ.get("FW_FLOOR_FIRST", "1") == "0" or self.ref is None:
            return modes
        try:
            n = sk.Placement.Rotation.multVec(V(0, 0, 1))
            prof = [e for e in sk.Shape.Edges]
            if not prof or len(prof) > 40:
                return modes
            tol = 1e-4 * max(1.0, self.scale)
            refs = list(self.ref.Edges)

            def key(e):
                c = getattr(e, "Curve", None)
                if c is not None and hasattr(c, "Radius") and hasattr(c, "Center"):
                    return ("round", c.Center, c.Radius)
                return ("other", e.valueAt(0.5 * (e.FirstParameter + e.LastParameter)), e.Length)

            def held(edge, shift):
                k = key(edge)
                for r in refs:
                    try:
                        rk = key(r)
                    except Exception:
                        continue
                    if rk[0] != k[0] or abs(rk[2] - k[2]) > tol:
                        continue
                    if (rk[1] - (k[1] + shift)).Length <= tol:
                        return True
                return False

            first = []
            for m in modes:
                if not isinstance(m, (int, float)) or isinstance(m, bool):
                    continue
                for sign in (1.0, -1.0):
                    shift = n * (sign * float(m))
                    if all(held(e, shift) for e in prof):
                        first.append(m)
                        break
            if not first:
                return modes
            if os.environ.get("FW_FLOOR_EXACT_STOP", "1") != "0":
                self._floor_exact = (f["name"], set(float(m) for m in first))
            out = first + [m for m in modes if m not in first]
            if out != list(modes):
                self.note(f["name"], "length tried first", kind="search", lengths=first,
                          why="the sketch outline lies on a face of the stored solid that far away")
            return out
        except Exception:
            return modes

    # ------------------------------------------------------ thin features
    def a_thin(self, f):
        """Extrude-Thin / Cut-Thin: the profile wire offset into a wall, then padded or pocketed.

        Wall thickness, side and depth come from the tree when the exporter read them
        ("thin": {"thickness", "type"}); what is missing is searched against the exact solid."""
        sk = self.profile(f)
        if sk is None:
            self.note(f["name"], "not rebuilt", kind="thin", error="no sketch")
            return
        cut = f["type"] in ("CutThin", "Cut-Thin") or f["name"].lower().startswith("cut")
        thin = f.get("thin") or {}
        if thin.get("points") and "two_wall" not in thin and "corner_radius" not in thin:
            from . import thin_extrude
            try:
                return thin_extrude.build(self, f, sk, cut)
            except (ValueError, RuntimeError) as exc:       # the search against the stored solid below
                self.note(f["name"], "thin wall not read", error=str(exc)[:200])
        if "two_wall" in thin:
            from .sldtree.two_wall import build
            return build(self, f, sk, thin["two_wall"])
        if "corner_radius" in thin:
            from .rounded_thin_profile import RoundedThinProfile

            profile = self.body.newObject("PartDesign::FeaturePython", "RoundedThinProfile")
            profile.Label = "Rounded thin profile"
            RoundedThinProfile(profile, sk, thin)
            pad = self.body.newObject("PartDesign::Pad", "Feature")
            pad.Label = f["name"]
            pad.Profile = (profile, ("Face1",))
            pad.Refine = True
            self.set_extent(pad, False, f["end"], f, 2 * self.scale)
            if not self.recompute_ok(pad):
                raise ValueError(self.status_text(pad))
            sk.Visibility = profile.Visibility = False
            self.made[f["name"]] = pad
            self.note(f["name"], "rebuilt", kind="boss thin", wall=thin["thickness"], corner_radius=thin["corner_radius"])
            return
        wires = [Part.Wire(es) for es in Part.sortEdges(self.profile_edges(sk))]
        if not wires:
            self.note(f["name"], "not rebuilt", kind="thin", error="empty sketch")
            return
        sides = {0: ("one",), 1: ("other",), 2: ("both",)}.get(thin.get("type"), ("both", "one", "other"))
        if f.get("depth"):
            exts = [(r, m) for m in self.extrude_modes(f, sk) for r in (bool(f.get("reverse")), not f.get("reverse"))]
        else:
            ls = self.reach_lengths(sk)
            exts = [(r, l) for l in ls for r in (False, True)] + [(False, ("mid", 2 * l)) for l in ls]

        def ab(ext):
            rev, m = ext
            if isinstance(m, tuple):
                return -m[1] / 2, m[1] / 2
            return self.interval(cut, rev, m, f)

        def region(t, side):
            out = []
            for w in wires:
                try:
                    if w.isClosed():
                        lo, hi = {"both": (-t / 2, t / 2), "one": (0, t), "other": (-t, 0)}[side]
                        inner = Part.Face(w.makeOffset2D(lo)) if lo else Part.Face(w)
                        outer = Part.Face(w.makeOffset2D(hi)) if hi else Part.Face(w)
                        out.append(outer.cut(inner))
                    else:  # open profile: a wall of thickness t centred on the wire
                        out.append(w.makeOffset2D(t / 2, 2, True, False))
                except Exception:
                    return None
            sh = out[0] if len(out) == 1 else out[0].fuse(out[1:])
            return sh if sh.Faces else None

        def err_of(t, side, ext):
            reg = region(t, side)
            if reg is None:
                return float("inf")
            a, b = ab(ext)
            pr = Part.Compound([self.prism(sk, fc, a, b) for fc in reg.Faces])
            tip = self.tip_shape()
            try:
                shape = (tip.cut(pr) if cut else tip.fuse(pr)) if tip is not None else (None if cut else pr)
            except Exception:
                return float("inf")
            return self.mismatch(shape)

        tlist = [thin["thickness"]] if thin.get("thickness") else [self.scale * k for k in (0.005, 0.01, 0.02, 0.04, 0.08, 0.16)]
        best = min(((err_of(t, s, e), t, s, e) for t in tlist for s in sides for e in exts), key=lambda r: r[0])
        err, t, side, ext = best
        if err == float("inf"):
            self.note(f["name"], "failed", kind="thin", error="no wall fits the file's shape")
            return
        if not thin.get("thickness"):  # refine the wall thickness (golden section)
            lo, hi = t / 2, t * 2
            g = (math.sqrt(5) - 1) / 2
            for _ in range(24):
                m1, m2 = hi - g * (hi - lo), lo + g * (hi - lo)
                if err_of(m1, side, ext) < err_of(m2, side, ext):
                    hi = m2
                else:
                    lo = m1
            t = (lo + hi) / 2
            for nd in (2, 1, 0):  # SolidWorks walls are usually round numbers
                tr = round(t, nd)
                if tr > 0 and err_of(tr, side, ext) <= err_of(t, side, ext) + 1e-6 * self.ref_vol:
                    t = tr
                    break
        reg = region(t, side)
        before, tip0 = set(x.Name for x in self.doc.Objects), self.body.Tip
        prof = self.profile_sketch(sk, reg.Faces, "%s (%s wall)" % (sk.Label, f["name"]))
        rev, m = ext
        o = self.body.newObject("PartDesign::Pocket" if cut else "PartDesign::Pad", "Feature")
        o.Label = f["name"]
        o.Profile = prof
        o.Refine = True
        o.Reversed = rev
        if isinstance(m, tuple):
            self.set_extent(o, cut, "mid_plane", {"depth": m[1]}, 2 * self.scale)
        else:
            self.set_extent(o, cut, m, f, 2 * self.scale)
        if not self.recompute_ok(o):
            msg = self.status_text(o)
            self._drop_new(before, tip0)
            self.note(f["name"], "failed", kind="thin", error=msg)
            return
        self.made[f["name"]] = o
        self.note(f["name"], "rebuilt", kind="cut thin" if cut else "boss thin", wall=round(t, 4), wall_side=side,
                  wall_from_tree=bool(thin.get("thickness")), mismatch=self.pct(self.mismatch(o.Shape)))

    # ------------------------------------------------------ hole wizard
    # Older exports have no hole data, and the hole's placement sketch is a sub-feature the
    # tree walk does not see. So the holes are read off the exact solid: what it lacks
    # compared with the current Tip, split into coaxial cavities, each read as a simple,
    # counterbore or countersink hole.
    CAVITIES_WAIT = 20.0        # seconds

    def hole_cavities(self):
        tip = self.tip_shape()
        if tip is None:
            return []
        out = []
        if self._lines_first():         # OCC was wrong or slow on this part already
            from .cut_in_time import cut
            lacking = cut(tip, self.ref, self.CAVITIES_WAIT)
        else:
            lacking = tip.cut(self.ref)
        for s in lacking.Solids if lacking is not None else ():
            h = self.read_hole(s, tip, ref=self.ref)
            if h is not None:
                h["spec"] = self.hole_spec(h)
                out.append(h)
        return out

    @staticmethod
    def read_hole(solid, tip, tol=1e-4, ref=None):
        """A cavity as a hole: axis (pointing into the material), entry point and profile
        [(t0, t1, r0, r1)] by depth t from the entry, or None if it is not a hole.

        With ref (the exact solid), faces of the cavity that are not on the exact solid's skin are where
        the hole breaks out into air (pin.sldprt: M5 holes leave through a slanted face and a fillet):
        they may have any shape and are left out of the hole's profile."""
        faces = solid.Faces
        if ref is not None:
            faces = [fc for fc in faces if not ApiRebuilder._opening_face(fc, ref)]
        axis = center = None
        for fc in faces:
            sf = fc.Surface
            if isinstance(sf, (Part.Cylinder, Part.Cone)):
                a = V(sf.Axis).normalize()
                c = V(sf.Center) if isinstance(sf, Part.Cylinder) else V(sf.Apex)
                if axis is None:
                    axis, center = a, c
                elif abs(abs(a.dot(axis)) - 1) > 1e-6 or (c - center).cross(axis).Length > tol:
                    return None
            elif isinstance(sf, Part.Plane):
                continue  # checked below, once the axis is known
            else:
                return None
        if axis is None:
            return None
        for fc in faces:  # planes must be square to the axis
            if isinstance(fc.Surface, Part.Plane) and abs(abs(V(fc.Surface.Axis).normalize().dot(axis)) - 1) > 1e-6:
                return None

        def t(p):
            return (p - center).dot(axis)

        def rad(p):
            return (p - center).cross(axis).Length

        lo = min(t(v.Point) for v in solid.Vertexes)
        hi = max(t(v.Point) for v in solid.Vertexes)

        def opened(tt, out_sign):  # open to the air just beyond this end?
            return not tip.isInside(center + axis * (tt + out_sign * 1e-3), 1e-7, True)

        segs = []
        for fc in faces:
            if isinstance(fc.Surface, (Part.Cylinder, Part.Cone)):
                pts = [v.Point for v in fc.Vertexes]
                ts = [t(p) for p in pts]
                a0, a1 = min(ts), max(ts)
                if isinstance(fc.Surface, Part.Cylinder):
                    # F8 (tiny-diff group): a hole that ends on a curved face (collar Hole2 runs into the
                    # r 12.827 bore) has a saddle-shaped end whose only vertex is its shallowest point; the
                    # edge points give the whole length (0.4 mm more there), cutting past it removes only air
                    ts += ApiRebuilder._edge_ts(fc, t)
                    a0, a1 = min(ts), max(ts)
                    lo, hi = min(lo, a0), max(hi, a1)
                    segs.append((a0, a1, fc.Surface.Radius, fc.Surface.Radius))
                else:
                    r0 = min((rad(p) for p in pts if abs(t(p) - a0) < 1e-6), default=0.0)
                    r1 = min((rad(p) for p in pts if abs(t(p) - a1) < 1e-6), default=0.0)
                    if not any(abs(t(p) - a1) < 1e-6 for p in pts if rad(p) > 1e-6):
                        r1 = 0.0  # cone running out to its apex (a drill point)
                    segs.append((a0, a1, r0, r1))
        if not segs:
            return None
        open_lo, open_hi = opened(lo, -1), opened(hi, +1)
        if not (open_lo or open_hi):
            return None  # a closed void, not a hole
        r_lo = max(s[2] for s in segs if s[0] <= lo + 1e-6) if any(s[0] <= lo + 1e-6 for s in segs) else 0.0
        r_hi = max(s[3] for s in segs if s[1] >= hi - 1e-6) if any(s[1] >= hi - 1e-6 for s in segs) else 0.0
        if not (open_lo and (not open_hi or r_lo >= r_hi)):  # the entry is the hi end: flip
            axis = -axis
            segs = [(-b, -a, rb, ra) for a, b, ra, rb in segs]
            lo, hi = -hi, -lo
        entry = center + axis * lo
        segs = sorted(((a - lo, b - lo, ra, rb) for a, b, ra, rb in segs), key=lambda s: s[0])
        return {"axis": axis, "entry": entry, "segments": segs, "depth": hi - lo, "through": open_lo and open_hi}

    @staticmethod
    def _edge_ts(fc, t, n=32):
        """F8: depths (t) of points along a face's edges. FW_HOLE_EDGE_DEPTH=0: none (vertices only, as before)."""
        if os.environ.get("FW_HOLE_EDGE_DEPTH") == "0":
            return []
        out = []
        for e in fc.Edges:
            try:
                out += [t(q) for q in e.discretize(Number=n)]
            except Exception:
                continue
        return out

    @staticmethod
    def _opening_face(fc, ref):
        """True when a face of a cavity lies off the exact solid (where the hole opens to air)."""
        u0, u1, v0, v1 = fc.ParameterRange
        for a, b in ((0.5, 0.5), (0.25, 0.25), (0.75, 0.75), (0.25, 0.75), (0.75, 0.25)):
            p = fc.Surface.value(u0 + a * (u1 - u0), v0 + b * (v1 - v0))
            if fc.isInside(p, 1e-7, False):
                return not ref.isInside(p, 1e-5, True)
        return False        # no point found inside the face: keep it, as before

    @staticmethod
    def hole_spec(h):
        """Simple / counterbore / countersink parameters of a cavity, or None for other profiles."""
        segs = [s for s in h["segments"] if s[1] - s[0] > 1e-7]
        cyl = [s for s in segs if abs(s[2] - s[3]) < 1e-6]
        cones = [s for s in segs if abs(s[2] - s[3]) >= 1e-6]
        spec = {"through": h["through"], "depth": h["depth"], "cut": "None", "point": None}
        tail = [c for c in cones if c[3] < 1e-6 and c[1] >= h["depth"] - 1e-6]
        if tail and not h["through"]:  # drill point at the bottom
            c = tail[0]
            spec["point"] = math.degrees(2 * math.atan(c[2] / (c[1] - c[0])))
            cones = [x for x in cones if x is not c]
        radii = sorted(set(round(s[2], 6) for s in cyl), reverse=True)
        if not radii:
            return None
        spec["diameter"] = 2 * radii[-1]
        body = [s for s in cyl if round(s[2], 6) == radii[-1]]
        if len(radii) == 2 and not cones:
            cb = [s for s in cyl if round(s[2], 6) == radii[0]]
            if cb[0][0] > 1e-6:
                return None
            spec.update(cut="Counterbore", cut_diameter=2 * radii[0], cut_depth=cb[0][1])
        elif len(radii) == 1 and len(cones) == 1 and cones[0][0] < 1e-6 and cones[0][2] > cones[0][3]:
            c = cones[0]
            spec.update(cut="Countersink", cut_diameter=2 * c[2],
                        cut_angle=math.degrees(2 * math.atan((c[2] - c[3]) / (c[1] - c[0]))))
        elif not (len(radii) == 1 and not cones):
            return None
        if spec["point"] is not None:
            spec["depth"] = max(s[1] for s in body)  # FreeCAD's Depth ends where the drill point starts
        return spec

    def hole_patterns(self, f):
        """Linear patterns later in the tree that copy this hole: [(count, spacing)]."""
        out, seen = [], False
        for g in self.tree["features"]:
            if g is f:
                seen = True
            elif seen and g.get("type") == "LPattern" and f["name"] in g.get("parents", []):
                if (g.get("D1TotalInstances") or 0) > 1 and g.get("D1Spacing"):
                    out.append((int(g["D1TotalInstances"]), float(g["D1Spacing"])))
        return out

    def hole_sketch_points(self, f, flip=False):
        """Placement points from the hole's own sketch, when a newer export captured it."""
        out = []
        for s in f.get("sub_sketches", []):
            if "to_model" in s:
                pl = sketch_placement(s["to_model"])
                out += [pl.multVec(V(*p["at"])) for p in s.get("points", [])]
        if not out and os.environ.get("FW_HOLE_PARENT_POINTS") != "0":
            # r128: a 2025 Hole names its position sketch as a parent (hook Hole1: Sketch6, points in its stored
            # frame, the hole on x at y -53.975 z 6.35); without them the origin counterbore (Cut-Extrude5's)
            # was taken and the x hole stayed solid (1.376 % extra)
            parents = set(f.get("parents") or ())
            for g in self.tree.get("features", ()):
                sk = g.get("sketch") if g.get("name") in parents else None
                if sk is not None and _hole_profile_sketch(g) and _skip_hole_profile_points():
                    # head.sldprt: a Hole Wizard's own profile sketch (Thru Hole Depth, C'Bore Dia. ...) sits at
                    # its first hole only; its points are no placement, and taking them left the second
                    # counterbore of CBORE for M5 Hex Head Bolt1 uncut
                    continue
                if isinstance(sk, dict) and "to_model" in sk and sk.get("points"):
                    try:
                        pl = sketch_placement(sk["to_model"])
                        # r129: flip = the frame half a turn about its y axis (hook Sketch6 on r128: the plain
                        # frame put the point at z -6.35, off the body; turned, it is the x hole's entry)
                        out += [pl.multVec(V(-p["at"][0] if flip else p["at"][0], p["at"][1],
                                             -p["at"][2] if flip else p["at"][2])) for p in sk["points"]]
                    except Exception:
                        pass
        return out

    def hole_seeds(self, f, holes):
        """The holes this feature made, as opposed to copies a later pattern makes."""
        pts = self.hole_sketch_points(f)
        if pts:
            on = [c for c in holes if any((p - c["entry"]).cross(c["axis"]).Length < 1e-3 for p in pts)]
            if on:
                return on
            if not f.get("sub_sketches") and os.environ.get("FW_HOLE_PARENT_POINTS") != "0":
                flipped = self.hole_sketch_points(f, flip=True)
                on = [c for c in holes if any((p - c["entry"]).cross(c["axis"]).Length < 1e-3 for p in flipped)]
                if on:
                    return on
                found = self._cavity_at_points(pts + flipped)
                if found:
                    self.note(f["name"], "hole cavity cut out along its axis", kind="check", holes=len(found))
                    return found
                try:
                    self.note(f["name"], "hole points match no cavity", kind="check",
                              points=[[round(v, 3) for v in (p.x, p.y, p.z)] for p in (pts + flipped)[:6]],
                              cavities=[[round(v, 3) for v in (c["entry"].x, c["entry"].y, c["entry"].z,
                                                                c["axis"].x, c["axis"].y, c["axis"].z)]
                                        for c in holes[:6]])
                except Exception:
                    pass
        # no points, but the hole's placement sketch is in place: the holes whose length comes nearest its
        # plane (pin.sldprt: the clearance hole starts on the bottom face, the tapped hole on a plane 1 mm up)
        planes = [self.made[p].Placement for p in f.get("parents", [])
                  if getattr(self.made.get(p), "TypeId", "") == "Sketcher::SketchObject"]
        if planes and len(holes) > 1:
            def gap(c):
                out = []
                for pl in planes:
                    n = pl.Rotation.multVec(V(0, 0, 1))
                    if abs(abs(n.dot(c["axis"])) - 1) < 1e-6:     # the sketch is square to the hole
                        s = (pl.Base - c["entry"]).dot(n) / n.dot(c["axis"])   # where the axis meets the plane
                        out.append(max(0.0, -s, s - c["depth"]))
                return min(out, default=None)

            gaps = [(g, c) for c, g in ((c, gap(c)) for c in holes) if g is not None]
            if gaps:
                best = min(g for g, _c in gaps)
                on = [c for g, c in gaps if g <= best + 1e-3]
                if len(on) < len(holes):
                    return on

        def same(a, b):
            return all(abs(a["spec"].get(k, 0) - b["spec"].get(k, 0)) < 1e-4 for k in ("diameter", "cut_diameter", "depth"))

        def found(c, p):
            return any(same(x, c) and (x["entry"] - p).Length < 1e-3 for x in holes)

        for n, s in self.hole_patterns(f):
            for d in (V(1, 0, 0), V(-1, 0, 0), V(0, 1, 0), V(0, -1, 0), V(0, 0, 1), V(0, 0, -1)):
                starts = [c for c in holes if all(found(c, c["entry"] + d * (k * s)) for k in range(1, n))
                          and not found(c, c["entry"] - d * s)]
                if starts:
                    return starts
        return holes

    def _cavity_at_points(self, pts):
        """r130: the hole cavity at a Hole's sketch points when the cavity finder missed it (hook Hole1 on r129: the
        x counterbore is joined to other material still to be removed, so tip - stored is not one hole-shaped
        solid). The stored solid's cylinders whose axis runs through a point give the axis and the largest
        radius; tip - stored is cut down to that cylinder along the axis and read as a hole there. Only the
        piece whose entry is nearest the point is kept. FW_HOLE_AXIS_CUT=0 off."""
        if os.environ.get("FW_HOLE_AXIS_CUT") == "0" or self.ref is None:
            return []
        tip = self.tip_shape()
        if tip is None:
            return []
        try:
            extra = tip.cut(self.ref)
        except Exception:
            return []
        out = []
        for p in pts:
            axis = None
            rmax = 0.0
            for fc in self.ref.Faces:
                sf = fc.Surface
                if not isinstance(sf, Part.Cylinder):
                    continue
                a = V(sf.Axis)
                a.normalize()
                if (p - V(sf.Center)).cross(a).Length > 1e-3:
                    continue
                if axis is not None and abs(abs(a.dot(axis)) - 1) > 1e-6:
                    continue
                axis = a if axis is None else axis
                rmax = max(rmax, sf.Radius)
            if axis is None or rmax <= 0:
                continue
            reach = 2.0 * max(tip.BoundBox.DiagonalLength, 1.0)
            try:
                cyl = Part.makeCylinder(rmax + 1e-8, 2 * reach, p - axis * reach, axis)
                piece = extra.common(cyl)
            except Exception:
                continue
            best = None
            for sol in piece.Solids:
                h = self.read_hole(sol, tip, ref=self.ref)
                if h is None:
                    continue
                h["spec"] = self.hole_spec(h)
                if h["spec"] is None or (p - h["entry"]).cross(h["axis"]).Length > 1e-3:
                    continue
                gap = abs((p - h["entry"]).dot(h["axis"]))
                if best is None or gap < best[0]:
                    best = (gap, h)
            if best is not None and not any((best[1]["entry"] - h["entry"]).Length < 1e-6 for h in out):
                out.append(best[1])
        return out

    def undo_profile_holes(self, f):
        for o in reversed(getattr(self, "profile_holes", [])):
            sk = o.Profile[0]
            for x in (o, sk):
                try:
                    self.body.removeObject(x)
                    self.doc.removeObject(x.Name)
                except Exception:
                    pass
        self.profile_holes = []
        self.made.pop(f["name"], None)
        self.doc.recompute()

    def a_hole(self, f):
        if 'native_counterbore_parameters' in f or 'native_countersink_parameters' in f:
            if 'native_countersink_parameters' in f:
                from .countersink_profile import new_countersink as build_native_hole
            else:
                from .counterbore_profile import new_counterbore as build_native_hole

            position, section, derived, base = (self.made[parent] for parent in f['parents'])
            hole = build_native_hole(self.body, base, position, section, derived, f)
            if not self.recompute_ok(hole):
                raise ValueError(self.status_text(hole))
            self.made[f['name']] = hole
            self.note(f['name'], 'rebuilt', kind='hole', holes=1, native_section=True)
            return
        if "drill_parameters" in f:
            from .drilled_hole_profile import new_hole

            sketch,base = (self.made[parent] for parent in f["parents"])
            hole = new_hole(self.body,base,sketch,f["name"],f["drill_parameters"])
            if not self.recompute_ok(hole):
                raise ValueError(self.status_text(hole))
            self.made[f["name"]] = hole
            self.note(f["name"],"rebuilt",kind="hole",holes=2,direction_as_solidworks=True)
            return
        before = self.mismatch(self.tip_shape())
        if self.hole_from_profile(f):           # the hole's own profile and positions, from the tree
            if self.mismatch(self.tip_shape()) < before - 1e-9:
                return
            self.log.pop()
            self.undo_profile_holes(f)
        from . import hole_sections
        cavs = hole_sections.build(self, f, self.hole_cavities())
        if cavs is None:                        # built from the section and the positions the file stores
            return
        if not cavs:
            earlier = self.__dict__.get("_cavity_holes", [])
            if earlier and self.body.Tip is not None and not f.get("hole_positions"):
                # r48: one earlier Hole found the cavities at every position of the same size (center.sldprt:
                # Hole1 took all 9 counterbores, Hole2 and Hole3 found none left; the shape is 0 % off).
                # The file's own positions for this Hole are unread, so it shares the earlier Hole's.
                self.made[f["name"]] = self.body.Tip
                self.note(f["name"], "rebuilt", kind="hole", holes=0, merged_into=earlier[-1],
                          reason="its cavities were already made by %s" % earlier[-1])
                return
            self.note(f["name"], "not rebuilt", kind="hole", error="no hole-shaped cavity in the file's shape")
            return
        holes = [c for c in cavs if c["spec"] is not None]
        seeds = self.hole_seeds(f, holes) if holes else []
        if seeds:
            # one Hole feature has one size: keep the size that occurs most
            groups = {}
            for c in seeds:
                k = tuple(round(c["spec"].get(x, 0), 4) for x in ("diameter", "cut_diameter", "depth")) + (c["spec"]["cut"],)
                groups.setdefault(k, []).append(c)
            seeds = max(groups.values(), key=len)
            faces = self.hole_face_groups(seeds)
            if len(faces) > 1:
                # F5 (tiny-diff group): one Hole drills from one sketch plane one way. Holes entering on
                # different faces (table: M8 tapped holes on both end faces, z -114.3 and +114.3) get a Hole
                # each; before, the far face's holes went into air (0.014 % off)
                if sum(bool(self.build_hole(f, g)) for g in faces):
                    return
            elif self.build_hole(f, seeds):
                return
        # a profile Hole cannot express, or a Hole that did not fit: revolve the cavity profiles
        self.build_groove_holes(f, seeds or cavs)

    @staticmethod
    def hole_face_groups(seeds):
        """F5: the seeds split by entry face (same axis direction and same entry plane), biggest group first.
        FW_HOLE_PER_FACE=0: one group (as before)."""
        if os.environ.get("FW_HOLE_PER_FACE") == "0" or len(seeds) < 2:
            return [seeds]
        groups = {}
        for c in seeds:
            a, e = c["axis"], c["entry"]
            k = (round(a.x, 6) + 0.0, round(a.y, 6) + 0.0, round(a.z, 6) + 0.0,
                 round(e.x * a.x + e.y * a.y + e.z * a.z, 4) + 0.0)
            groups.setdefault(k, []).append(c)
        return sorted(groups.values(), key=len, reverse=True)

    def hole_sketch(self, seeds, label):
        """A sketch on the first hole's entry face, normal out of the material, a circle per hole."""
        z = -seeds[0]["axis"]
        x = V(1, 0, 0) if abs(z.x) < 0.9 else V(0, 1, 0)
        x = (x - z * x.dot(z)).normalize()
        pl = App.Placement(seeds[0]["entry"], App.Rotation(x, z.cross(x), z, "ZXY"))
        sk = self.body.newObject("Sketcher::SketchObject", "Sketch")
        sk.Label = label
        sk.MapMode = "Deactivated"
        sk.Placement = pl
        inv = pl.inverse()
        for c in seeds:
            p = inv.multVec(c["entry"])
            sk.addGeometry(Part.Circle(V(p.x, p.y, 0), V(0, 0, 1), c["spec"]["diameter"] / 2), False)
        sk.Visibility = False
        return sk

    def build_hole(self, f, seeds):
        spec = seeds[0]["spec"]
        before = self.mismatch(self.tip_shape())

        def make(var):
            # g2-F11: a variant (rev, "blind") is a hole read as through that stops where its cavity ends
            rev, blind = var if isinstance(var, tuple) else (var, False)
            h = self.body.newObject("PartDesign::Hole", "Hole")
            h.Label = f["name"]
            h.Profile = self.hole_sketch(seeds, "%s (placement)" % f["name"])
            h.Diameter = spec["diameter"]
            if spec["through"] and not blind:
                h.DepthType = "ThroughAll"
            else:
                h.DepthType = "Dimension"
                h.Depth = spec["depth"] + (max(1e-3, 1e-6 * self.scale) if blind else 0.0)
            h.HoleCutType = spec["cut"]
            if spec["cut"] != "None":
                h.HoleCutDiameter = spec["cut_diameter"]
            if spec["cut"] == "Counterbore":
                h.HoleCutDepth = spec["cut_depth"]
            if spec["cut"] == "Countersink":
                h.HoleCutCountersinkAngle = spec["cut_angle"]
            h.DrillPoint = "Angled" if spec["point"] is not None else "Flat"
            if spec["point"] is not None:
                h.DrillPointAngle = spec["point"]
            h.Reversed = rev
            h.Refine = True
            return h
        variants = (False, True)
        if spec["through"] and os.environ.get("FW_HOLE_THROUGH_BLIND") != "0":
            # g2-F11 (base_plunger Hole2): the cavity in the stored solid runs out into air at both ends, so it reads
            # as through, but SW's hole stopped there (blind 25.4 through a 25.4 boss): Through All also drilled the
            # lug 75 mm further along (0.968 % missing). Through All stays first and wins a tie.
            variants = (False, True, (False, "blind"), (True, "blind"))
            if self._drills_too_far(seeds):
                variants = variants[2:]
        obj, err, var = self.try_variants(f["name"], make, variants)
        if obj is None or err >= before - 1e-6 * self.ref_vol:
            if obj is not None:
                self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj), obj.BaseFeature)
            return False
        self.made[f["name"]] = obj
        self.__dict__.setdefault("_cavity_holes", []).append(f["name"])
        dims = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in spec.items()}
        self.note(f["name"], "rebuilt", kind="hole", holes=len(seeds), hole=dims,
                  at=[[round(c, 4) for c in s["entry"]] for s in seeds], mismatch=self.pct(err))
        return True

    def _drills_too_far(self, seeds):
        """True when Through All would take away material past the end of the hole that the file still has there.
        clamp: the 5.5 mm hole goes through the upper jaw, and 2 mm further on is the lower jaw with a tapped 4.2 mm
        hole. The jaws are moved later, so nothing fits the file at this step and the volume says little.
        FW_HOLE_TOO_FAR=0: never."""
        if os.environ.get("FW_HOLE_TOO_FAR") == "0" or self.ref is None:
            return False
        try:
            tip = self.tip_shape()
            reach = 2.0 * max(tip.BoundBox.DiagonalLength, 1.0)
            radius = 0.49 * seeds[0]["spec"]["diameter"]        # a little thinner, so that no two faces coincide
            rods = Part.makeCompound([Part.makeCylinder(radius, reach, c["entry"] + c["axis"] * (c["depth"] + 0.01), c["axis"])
                                      for c in seeds])
            past = tip.common(rods)
            return past.Volume > 1e-7 * self.ref_vol and past.common(self.ref).Volume > 1e-7 * self.ref_vol
        except Exception:
            return False

    def build_groove_holes(self, f, cavs):
        """Fallback: one Groove per cavity, revolving its profile (radius against depth). r62: a Groove is kept only
        when it brings the shape closer to the stored solid (Run C: pin.sldprt M5x0.8 Tapped Hole1 took the part from
        3.2 % to 198.9 % off)."""
        made, err = None, float("inf")
        start = self.mismatch(self.tip_shape()) if self.tip_shape() is not None else float("inf")
        current, worse = start, None
        for c in cavs:
            a = c["axis"]
            u = V(1, 0, 0) if abs(a.x) < 0.9 else V(0, 1, 0)
            u = (u - a * u.dot(a)).normalize()
            before = set(o.Name for o in self.doc.Objects)
            tip0 = self.body.Tip
            sk = self.body.newObject("Sketcher::SketchObject", "Sketch")
            sk.Label = "%s (profile)" % f["name"]
            sk.MapMode = "Deactivated"
            sk.Placement = App.Placement(c["entry"], App.Rotation(u, a, u.cross(a), "ZXY"))  # x = radius, y = depth
            pts = [V(0, 0, 0)]
            for t0, t1, r0, r1 in c["segments"]:
                pts += [V(r0, t0, 0), V(r1, t1, 0)]
            pts.append(V(0, c["depth"], 0))
            loop = [pts[0]]
            for p in pts[1:]:
                if (p - loop[-1]).Length > 1e-7:
                    loop.append(p)
            for i, p in enumerate(loop):
                q = loop[(i + 1) % len(loop)]
                if (q - p).Length > 1e-7:
                    sk.addGeometry(Part.LineSegment(p, q), False)
            sk.Visibility = False
            g = self.body.newObject("PartDesign::Groove", "Feature")
            g.Label = f["name"]
            g.Profile = sk
            g.ReferenceAxis = (sk, ["V_Axis"])
            g.Angle = 360.0
            g.Refine = True
            if self.recompute_ok(g):
                e = self.mismatch(g.Shape)
                if e < current - 1e-6 * max(self.ref_vol, 1.0) or start == float("inf"):
                    made, err, current = g, e, e
                    continue
                worse = e if worse is None else min(worse, e)
            self._drop_new(before, tip0)
        if made is None and worse is not None:
            self.note(f["name"], "not rebuilt", kind="hole (revolved profile)",
                      error="made the shape worse (%s%% -> %s%%)" % (self.pct(start), self.pct(worse)))
            return
        if made is None:
            self.note(f["name"], "failed", kind="hole", error="cavities found but no hole or groove fits")
            return
        self.made[f["name"]] = made
        self.note(f["name"], "rebuilt", kind="hole (revolved profile)", holes=len(cavs), mismatch=self.pct(err))

    def a_revolve(self, f):
        if f.get("thin_revolve"):
            from .thin_revolve import build
            return build(self, f)
        if f.get("revolution_axis_error"):
            self.note(f["name"], "not rebuilt", kind="revolve", error=f["revolution_axis_error"])
            return
        native_axis = f.get("revolution_axis")
        sk = self.made.get(native_axis["profile"]) if native_axis else self.profile(f)
        if sk is None or sk.TypeId != "Sketcher::SketchObject":
            self.note(f["name"], "not rebuilt", kind="revolve", error="no sketch")
            return
        if not native_axis and not getattr(self, "_revolve_frame_trial", False) \
                and sk.Name in getattr(self, "face_search_sketches", {}) \
                and not getattr(self, "plane_candidates", {}).get(sk.Name) \
                and self.ref is not None and not self.ref.isNull():
            # r43: a revolve profile with no stored frame: place it on the stored circles about its centerline
            circles = self.ref_circles()
            frames = revolve_frames(circles, self.face_search_sketches[sk.Name], f.get("angle", 2 * math.pi))
            principal = False
            if not frames and os.environ.get("FW_REVOLVE_PRINCIPAL", "1") != "0":
                # r60 (SLDPRT thread's finding): no stored circle fits, so try the origin planes, both normal
                # senses. Run A forcing these: nut_plunger 100 % -> tree, long/short bolt_plunger 23/26 % ->
                # 4.3/4.9 %, base_plunger Sketch3 34.8 % -> 0.97 %.
                frames = principal_placements()
                principal = True
            if len(frames) == 1:
                sk.Placement = frames[0]
                self.doc.recompute()
            elif frames:
                base_tip, made, log = self.body.Tip, dict(self.made), len(self.log)
                results = []
                self._revolve_frame_trial = True
                try:
                    for number, placement in enumerate(frames):
                        before = set(o.Name for o in self.doc.Objects)
                        sk.Placement = placement
                        self.doc.recompute()
                        err = float("inf")
                        try:
                            self.a_revolve(f)
                            if f["name"] in self.made and self.made[f["name"]] is not made.get(f["name"]):
                                err = self.mismatch(self.tip_shape())
                        except Exception:
                            pass
                        self._drop_new(before, base_tip)
                        self.made = dict(made)
                        del self.log[log:]
                        results.append((err, number))
                finally:
                    self._revolve_frame_trial = False
                err, number = min(results)
                sk.Placement = frames[number]
                self.doc.recompute()
                if principal:
                    self.__dict__.setdefault("_principal_revolves", {})[f["name"]] = (
                        PRINCIPAL_NAMES[number], err < float("inf"))
        axes = [i for i, g in enumerate(sk.Geometry) if isinstance(g, Part.LineSegment) and sk.getConstruction(i)]
        refs = [(sk, ["Axis%d" % k]) for k in range(len(axes))]
        if native_axis:
            placement = sk.getGlobalPlacement()
            point, direction = V(*native_axis["origin"]), V(*native_axis["direction"])
            witnessed = []
            for reference, index in zip(refs, axes, strict=True):
                line = sk.Geometry[index]
                start, end = placement.multVec(line.StartPoint), placement.multVec(line.EndPoint)
                if (math.isclose(start.distanceToPoint(end), native_axis["length_mm"], abs_tol=1e-7, rel_tol=0)
                        and min(start.distanceToPoint(point), end.distanceToPoint(point)) <= 1e-7
                        and (start - point).cross(direction).Length <= 1e-7
                        and (end - point).cross(direction).Length <= 1e-7):
                    reversed_axis = (end - start).dot(direction) < 0
                    witnessed.append((reference, bool(f.get("reverse")) != reversed_axis))
            if len(witnessed) != 1:
                self.note(f["name"], "not rebuilt", kind="revolve", error="native axis does not bind one construction line")
                return
        # SolidWorks may revolve about a sketch line or an origin axis
        other_refs = [(sk, ["V_Axis"]), (sk, ["H_Axis"])]
        other_refs += [(sk, ["Edge%d" % (i + 1)]) for i, g in enumerate(sk.Geometry)
                       if isinstance(g, Part.LineSegment) and not sk.getConstruction(i)]
        other_refs += [(a, [""]) for a in self.body.Origin.OriginFeatures if a.TypeId == "App::Line"]
        turn_axis = None if native_axis else f.get("turn_axis")
        if turn_axis:
            named = self._on_turn_axis(sk, axes, refs, other_refs, turn_axis)
            if named:
                refs, other_refs = named[:1], []
            self.note(f["name"], "axis of the file" if named else "axis of the file is not in the sketch", kind="search",
                      placed=sk.Name not in getattr(self, "face_search_sketches", {}))
        if not native_axis and not refs:
            refs, other_refs = other_refs, []
        # Older exports used a numeric Type and lacked the native Boolean operation.
        if f.get("operation") in ("join", "cut"):
            cut = f["operation"] == "cut"
        else:
            cut = f["type"] == "RevCut" or f["name"].lower().startswith("cut")
        angle = math.degrees(f.get("angle", 2 * math.pi))
        angle2 = math.degrees(f["angle2"]) if f.get("angle2") else 0.0   # revolve2dir r1: Direction 2
        told = bool(native_axis)
        if angle2 and not native_axis:
            # revolve2dir r3: the file's two angle dimensions show which side D1 drives
            witnessed = self._revolve_drawn_sides(f, sk, refs, angle, angle2)
            told = len(witnessed) == 1
            if not told and (abs(angle - angle2) < 1e-6 or angle + angle2 > 360.0 - 1e-6):
                # both senses give the stored solid: never guess
                self.note(f["name"], "not rebuilt", kind="revolve", error="Direction 1 and Direction 2 cannot be told apart")
                return
        from . import picked_areas
        outline = picked_areas.profile_for(self, f, sk, axes=True)      # Selected Contours

        def make(var):
            ax, rev = self._shape_edge(var[0], sk), var[1]
            o = self.body.newObject("PartDesign::Groove" if cut else "PartDesign::Revolution", "Feature")
            o.Label = f["name"]
            o.Profile = outline
            o.ReferenceAxis = picked_areas.axis_for(ax, sk, outline)
            if angle2:
                o.SideType = "Two sides"
                o.Type = o.Type2 = "Angle"
                o.Angle2 = angle2
            elif turn_axis and turn_axis["mid_plane"]:
                o.SideType = "Symmetric"
            o.Angle = min(angle, 360.0)
            o.Reversed = rev
            o.Refine = True
            return o

        senses = (False, True) if angle < 359.99 and not (turn_axis and turn_axis["mid_plane"]) else (False,)
        variants = witnessed if told else [(a, r) for a in refs for r in senses]
        obj, err, var = self.try_variants(f["name"], make, variants)
        axis_note = {}
        if obj is None and not told and other_refs:
            # Every centerline failed (CrutchPart3 Revolve1: its centerline crosses the profile;
            # SOLIDWORKS revolved about a profile line). Try the sketch's lines and the origin axes.
            obj, err, var = self._revolve_other_axes(f, sk, make, other_refs, senses)
            if obj is not None:
                axis_note = {"axis_from": "profile line or origin axis",
                             "axis": "%s:%s" % (var[0][0].Label, var[0][1][0] if var[0][1] else "")}
        if obj is not None and angle2 and not native_axis and not (
                self._revolve_turned(obj, var) > err - 1e-6 * self.ref_vol if told else
                self._revolve_side_shown(obj, sk, var, err, angle, angle2, cut)):
            keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj)
            self._drop_new(keep, obj.BaseFeature)
            self.note(f["name"], "not rebuilt", kind="revolve", error="Direction 1 and Direction 2 cannot be told apart")
            return
        if obj is not None:
            self.made[f["name"]] = obj
            picked_areas.link(self, f, obj, sk, outline)
            if angle > 359.99 and self._seam_aside(obj, cut):
                err = self.mismatch(obj.Shape)
                axis_note = dict(axis_note, turned="to both sides of the sketch")
        plane = self.__dict__.get("_principal_revolves", {}).get(f["name"])
        if plane is not None and not getattr(self, "_revolve_frame_trial", False):
            axis_note = dict(axis_note, sketch_plane="origin plane " + plane[0])
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="revolve", mismatch=self.pct(err),
                  **axis_note)

    def _seam_aside(self, obj, cut):
        """turn-axis r1: a full turn made to both sides of its sketch when OCC joined it to the body wrongly. The seam of the
        turned faces lies on the sketch; AX132 B's Revolve1 lost 27,000 of 171,000 mm3 because it met the body there."""
        def wrong():
            body, turned = obj.BaseFeature.Shape, _prism(obj)
            both = body.common(turned).Volume
            return abs(obj.Shape.Volume - (body.Volume - both if cut else body.Volume + turned.Volume - both)) > 1e-3 * self.ref_vol
        try:
            if obj.BaseFeature is None or not wrong():
                return False
            obj.SideType = "Symmetric"
            if self.recompute_ok(obj) and not wrong():
                return True
        except Exception:
            pass
        obj.SideType = "One side"
        self.recompute_ok(obj)
        return False

    def _shape_edge(self, ref, sk):
        """turn-axis r1: "Edge<n>" here is the n-th curve of the sketch. FreeCAD numbers the edges of the sketch's shape
        otherwise: wire by wire, without construction lines."""
        if ref[0] is not sk or not ref[1] or not ref[1][0].startswith("Edge"):
            return ref
        if not sk.Shape.Edges:
            self.doc.recompute()
        line = sk.Geometry[int(ref[1][0][4:]) - 1]
        ends = [sk.Placement.multVec(point) for point in (line.StartPoint, line.EndPoint)]
        for number, edge in enumerate(sk.Shape.Edges, 1):
            found = [vertex.Point for vertex in edge.Vertexes]
            if len(found) == 2 and isinstance(edge.Curve, Part.Line) and any(
                    (a - ends[0]).Length < 1e-6 and (b - ends[1]).Length < 1e-6 for a, b in (found, found[::-1])):
                return sk, ["Edge%d" % number]
        return ref

    def _on_turn_axis(self, sk, axes, refs, other_refs, stored):
        """turn-axis r1: the references among refs (the construction lines axes of sk) and other_refs that lie on the line
        the file names as the axis of this revolve."""
        point, direction = V(*stored["origin"]), V(*stored["direction"])
        found = []
        for number, ref in enumerate([*refs, *other_refs]):
            line = self._axis_line((sk, ["Edge%d" % (axes[number] + 1)]) if number < len(refs) else ref, sk)
            if line is not None and line[1].cross(direction).Length < 1e-6 and (point - line[0]).cross(line[1]).Length < 1e-4:
                found.append(ref)
        return found

    def _revolve_drawn_sides(self, f, sk, refs, angle, angle2):
        """revolve2dir r3: the (axis, reversed) of the construction lines that fit the file's two angle dimensions."""
        from .revolve_ends import drawn
        lines = [i for i, g in enumerate(sk.Geometry) if isinstance(g, Part.LineSegment) and sk.getConstruction(i)]
        normal = sk.getGlobalPlacement().Rotation.multVec(V(0, 0, 1))
        return [(ref, rev) for ref, index in zip(refs, lines) if ref[0] is sk and ref[1][0].startswith("Axis")
                for rev in (False, True)
                if drawn(f.get("turn_points"), normal, self._axis_line((sk, ["Edge%d" % (index + 1)]), sk), rev, angle, angle2)]

    def _revolve_side_shown(self, obj, sk, var, err, angle, angle2, cut):
        """revolve2dir r2: the stored solid shows which side Direction 1 turns: it has an end face of this revolve
        and the opposite side does not fit as well (a groove right through a wall fits both ways)."""
        from .revolve_ends import shown
        try:
            axis = var[0]
            if axis[0] is sk and axis[1][0].startswith("Axis"):       # the k-th construction line, as Edge<n>
                lines = [i for i, g in enumerate(sk.Geometry) if isinstance(g, Part.LineSegment) and sk.getConstruction(i)]
                axis = (sk, ["Edge%d" % (lines[int(axis[1][0][4:])] + 1)])
            if not shown(self.ref, sk, self._axis_line(axis, sk), var[1], angle, angle2, cut):
                return False
            return self._revolve_turned(obj, var) > err + 1e-6 * self.ref_vol
        except Exception:
            return False

    def _revolve_turned(self, obj, var):
        """How far the stored solid is from the revolve turned the other way round (obj is left as it was)."""
        obj.Reversed = not var[1]
        turned = self.mismatch(obj.Shape) if self.recompute_ok(obj) else float("inf")
        obj.Reversed = var[1]
        return turned if self.recompute_ok(obj) else -1.0

    def _axis_line(self, ref, sk):
        """(point, unit direction) of a revolve axis reference in model space, or None."""
        obj, subs = ref
        sub = subs[0] if subs else ""
        try:
            if obj is sk:
                placement = sk.getGlobalPlacement()
                if sub == "H_Axis":
                    a, b = V(0, 0, 0), V(1, 0, 0)
                elif sub == "V_Axis":
                    a, b = V(0, 0, 0), V(0, 1, 0)
                else:
                    g = sk.Geometry[int(sub[4:]) - 1]
                    a, b = g.StartPoint, g.EndPoint
                a, b = placement.multVec(a), placement.multVec(b)
            else:
                a = obj.getGlobalPlacement().Base
                b = a + obj.getGlobalPlacement().Rotation.multVec(V(1, 0, 0))
        except Exception:
            return None
        d = b - a
        if d.Length < 1e-9:
            return None
        return a, d * (1.0 / d.Length)

    def _revolve_other_axes(self, f, sk, make, refs, senses, limit=8, budget=60.0):
        """Fallback revolve axes, bounded (revolvesector-04 hung in an unbounded search).

        Each distinct line is tried once (H_Axis, a profile line on it and the X origin axis are the
        same axis), never one perpendicular to the sketch plane, at most `limit` axes and `budget`
        seconds, and the search stops at the first result within the 0.5% match rule."""
        import time

        normal = sk.getGlobalPlacement().Rotation.multVec(V(0, 0, 1))
        order = sorted(refs, key=lambda r: (r[0] is not sk, (r[1][0] if r[1] else "") not in ("H_Axis", "V_Axis")))
        lines, picked = [], []
        for ref in order:
            line = self._axis_line(ref, sk)
            if line is None or abs(line[1].dot(normal)) > 1e-6:
                continue
            point, direction = line
            if any(abs(direction.dot(d)) > 1 - 1e-9 and (point - p).cross(d).Length < 1e-6 for p, d in lines):
                continue
            lines.append(line)
            picked.append(ref)
            if len(picked) >= limit:
                break
        base_tip = self.body.Tip
        start = time.monotonic()
        best = None
        errors = list(getattr(self, "variant_errors", []))
        good = 0.005 * self.ref_vol if self.ref_vol else 0.0
        for ref in picked:
            for rev in senses:
                if time.monotonic() - start > budget:
                    errors.append("axis search stopped after %.0f s" % budget)
                    break
                var = (ref, rev)
                before = set(o.Name for o in self.doc.Objects)
                err = float("inf")
                try:
                    o = make(var)
                    if self.recompute_ok(o):
                        err = self.mismatch(o.Shape)
                    else:
                        errors.append("%s: %s" % (var, self.status_text(o)))
                except Exception as exc:
                    errors.append("%s: %s" % (var, str(exc)[:150]))
                self._drop_new(before, base_tip)
                if err < float("inf") and (best is None or err < best[0]):
                    best = (err, var)
                if best is not None and best[0] <= good:
                    break
            if best is not None and best[0] <= good or time.monotonic() - start > budget:
                break
        self.variant_errors = errors
        if best is None:
            return None, float("inf"), None
        err, var = best
        obj = make(var)
        if self.body.Tip != obj:
            self.body.Tip = obj
        self.recompute_ok(obj)
        return obj, err, var

    def sweep_along_helix(self, f):
        """A Sweep whose path is a Helix/Spiral, as FreeCAD's own helix with the pitch and height of the file: the profile
        turns about the axis of the helix's circle while it runs along it. Whole turns don't tell which way round, so
        both are compared with the stored solid."""
        row = f["sweep_helix"]
        if "centre" in row:
            return self.thread_along_helix(f, row)
        prof, circle = self.made.get(row["profile"]), self.made.get(row["circle"])
        if prof is None or circle is None:
            self.note(f["name"], "not rebuilt", kind="sweep", error="its profile or the circle of its helix is missing")
            return
        cut = self.sweep_is_cut(f)
        self.doc.recompute()
        ring = next(("Edge%d" % (i + 1) for i, e in enumerate(circle.Shape.Edges) if type(e.Curve).__name__ == "Circle"), None)
        if ring is None:
            self.note(f["name"], "not rebuilt", kind="sweep", error="the sketch of its helix holds no circle")
            return
        axis = self.body.newObject("PartDesign::Line", "HelixAxis")
        axis.Label = row["name"]
        axis.AttachmentSupport = [(circle, ring)]
        axis.MapMode = "AxisOfCurvature"
        axis.Visibility = False
        self.doc.recompute()
        line = axis.Placement.Rotation.multVec(V(0, 0, 1))
        wanted = circle.Placement.Rotation.multVec(V(0, 0, row["along"]))
        backwards = line.dot(wanted) < 0

        def make(left):
            o = self.body.newObject("PartDesign::SubtractiveHelix" if cut else "PartDesign::AdditiveHelix", "Feature")
            o.Label = f["name"]
            o.Profile = prof
            o.ReferenceAxis = (axis, [""])
            o.Mode = "pitch-height-angle"
            o.Pitch, o.Height = row["pitch"], row["height"]
            o.LeftHanded, o.Reversed = left, backwards
            o.Refine = False
            return o

        known = row.get("left_handed")
        self._lines_do = True           # OCC takes minutes for two solids with nearly the same thread
        try:
            obj, err, left = self.try_variants(f["name"], make, [False, True] if known is None else [known])
        finally:
            self._lines_do = False
        if obj is not None:
            self.made[f["name"]] = obj
        else:
            self.doc.removeObject(axis.Name)
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="sweep", helix=row["name"], left_handed=left,
                  mismatch=self.pct(err))

    def _with_thread(self):
        """Prepares for a part with a modelled thread: OCC takes 5 to 60 s for one common volume with such a solid, and can
        have its volume wrong, so everything is measured along lines (overlap.py), with the volume of the mesh."""
        if self.ref is None or self.ref.isNull() or not any(
                "centre" in (f.get("sweep_helix") or ()) for f in self.tree.get("features", ())):
            return
        from . import overlap
        try:
            self._threaded = volume = overlap.volume(self.ref)
        except Exception:
            return
        self._slow_common = True
        if abs(volume - self.ref_vol) > overlap.CLOSE * volume:
            self.ref_vol = volume

    def thread_along_helix(self, f, row):
        """A Thread of the file: its own profile sketch along a helix about the edge it begins on. The profile stands in the
        material where the thread is cut, and in the air where it is added."""
        self.doc.recompute()
        prof, tip = self.made.get(row["profile"]), self.tip_shape()
        if prof is None or tip is None or not prof.Shape.Edges:
            self.note(f["name"], "not rebuilt", kind="thread", error="its profile is missing")
            return
        face = Part.Face(Part.Wire(Part.sortEdges(prof.Shape.Edges)[0]))
        centre, along = V(*row["centre"]), V(*row["axis"])
        axis = self.body.newObject("PartDesign::Line", "HelixAxis")
        axis.Label = f["name"] + " axis"
        edge = self._circle_edge(tip, centre, along, row["radius"])
        if edge:
            axis.AttachmentSupport = [(self.body.Tip, edge)]
            axis.MapMode = "AxisOfCurvature"
        else:
            axis.MapMode = "Deactivated"
            axis.Placement = App.Placement(centre, App.Rotation(V(0, 0, 1), along))
        axis.Visibility = False
        self.doc.recompute()
        line = axis.Placement.Rotation.multVec(V(0, 0, 1))

        def make(var):
            left, way, height, cut = var
            o = self.body.newObject("PartDesign::SubtractiveHelix" if cut else "PartDesign::AdditiveHelix", "Feature")
            o.Label = f["name"]
            o.Profile = prof
            o.ReferenceAxis = (axis, [""])
            o.Mode = "pitch-height-angle"
            o.Pitch, o.Height = row["pitch"], height
            o.LeftHanded, o.Reversed = left, line.dot(along) * way < 0
            o.Refine = False
            return o

        ways = [row["along"]] if row.get("along") else [1, -1]
        variants = [(left, way, height) for left in (False, True) for way in ways
                    for height in row.get("heights", [row["height"]])]
        variants = [var for var in self._thread_in_file(variants, tip, face.CenterOfMass, centre, along, row)
                    if self._outline_in_file(var, tip, face, centre, along, row)]
        variants = self._ending_in_file(variants, tip, face.CenterOfMass, centre, along, row)
        if not variants:
            self.doc.removeObject(axis.Name)
            self.note(f["name"], "not rebuilt", kind="thread", error="the solid of the file has no such thread there")
            return
        self._lines_do = True           # OCC takes minutes for two solids with nearly the same thread
        try:
            obj, err, var = self.try_variants(f["name"], make, variants)
        finally:
            self._lines_do = False
        if obj is not None:
            self.made[f["name"]] = obj
        else:
            self.doc.removeObject(axis.Name)
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="thread", cut=var and var[3], left_handed=var and var[0],
                  mismatch=self.pct(err))

    def _thread_in_file(self, variants, tip, middle, centre, along, row):
        """[(left-handed, way, height, cut)] whose groove or ridge is in the stored solid: the middle of the profile, taken
        along the helix, runs through the material before the Thread and through the air after it (cut), or the other way
        round (added), and half a pitch further on it is not so. All of them when there is no solid to compare with."""
        good, others = [], []

        def inside(shape, spots):
            return [shape.isInside(spot, 1e-6, True) for spot in spots]

        for left, way, height in variants:
            turns = height / row["pitch"]
            spots = self._along_thread([middle], left, way, [turns * (k + 0.5) / self.THREAD_SPOTS for k in range(self.THREAD_SPOTS)],
                                       centre, along, row)
            filled = inside(tip, spots)
            cut = 2 * sum(filled) > len(spots)
            others.append((left, way, height, cut))
            changed = [spot for spot, solid in zip(spots, filled) if solid == cut]
            if self.ref is None or not changed:
                continue
            beside = [spot + along * (0.5 * row["pitch"]) for spot in changed]
            if (inside(self.ref, changed).count(cut) <= len(changed) // 10
                    and 2 * inside(self.ref, beside).count(cut) > len(beside)):
                good.append(others[-1])
        return others if self.ref is None else good

    THREAD_SPOTS = 40

    @staticmethod
    def _along_thread(points, left, way, turns, centre, along, row):
        """These points of the profile after so many turns along the helix."""
        spots = []
        for turn in turns:
            spin = App.Rotation(along, math.degrees(2 * math.pi * turn) * way * (-1 if left else 1))
            spots += [centre + spin.multVec(point - centre) + along * (way * turn * row["pitch"]) for point in points]
        return spots

    def _outline_in_file(self, variant, tip, face, centre, along, row):
        """Whether the groove or ridge of the stored solid has the outline of the profile: a little inside the middle of each
        edge the Thread changed the solid, a little outside it did not. The thread of a large part is a thousandth of its
        volume, so a mirrored or a smaller profile does not show in the volume."""
        if self.ref is None:
            return True
        left, way, height, cut = variant
        step, normal = 0.1 * math.sqrt(face.Area), face.normalAt(0, 0)
        within, beside = [], []
        for edge in face.Edges:
            half = (edge.FirstParameter + edge.LastParameter) / 2.0
            middle, side = edge.valueAt(half), edge.tangentAt(half).cross(normal).normalize() * step
            for point in (middle + side, middle - side):
                (within if face.isInside(point, 1e-6, True) else beside).append(point)
        turns = [height / row["pitch"] * (k + 0.5) / self.THREAD_PLACES for k in range(self.THREAD_PLACES)]
        count = wrong = 0
        for points, changed in ((within, True), (beside, False)):
            for spot in self._along_thread(points, left, way, turns, centre, along, row):
                if tip.isInside(spot, 1e-6, True) == cut:       # (elsewhere the Thread has nothing to change)
                    count += 1
                    wrong += (self.ref.isInside(spot, 1e-6, True) != cut) != changed
        return count > 0 and wrong <= count // 10

    THREAD_PLACES = 12

    def _ending_in_file(self, variants, tip, middle, centre, along, row):
        """Those that end where the thread of the stored solid does, by its last half turn and the half turn after it. A Thread
        that begins off the part has two possible lengths, and on a large part the volume can't tell them apart. None when it
        goes on after the end: its length is not what the record was taken for."""
        if self.ref is None:
            return variants
        found = []
        for var in variants:
            left, way, height, cut = var
            end, off, further = height / row["pitch"], 0, 0
            for part in (-0.45, -0.35, -0.25, -0.15, -0.05, 0.05, 0.15, 0.25, 0.35, 0.45):
                spot, = self._along_thread([middle], left, way, [end + part], centre, along, row)
                if tip.isInside(spot, 1e-6, True) != cut:
                    continue
                changed = self.ref.isInside(spot, 1e-6, True) != cut
                # (a relief groove or a face there changes the solid half a pitch beside it as well)
                goes_on = part > 0 and changed and self.ref.isInside(spot + along * (0.5 * row["pitch"]), 1e-6, True) == cut
                off += goes_on if part > 0 else not changed
                further += goes_on
            if further < 5:
                found.append((off, var))
        least = min((off for off, _var in found), default=0)
        return [var for off, var in found if off == least]

    @staticmethod
    def _circle_edge(shape, centre, axis, radius):
        """"EdgeN" of the only edge of shape on this circle, else None."""
        found = [n for n, e in enumerate(shape.Edges, 1) if type(e.Curve).__name__ == "Circle"
                 and abs(e.Curve.Radius - radius) < 1e-4 and (e.Curve.Center - centre).Length < 1e-4
                 and e.Curve.Axis.cross(axis).Length < 1e-6]
        return "Edge%d" % found[0] if len(found) == 1 else None

    def a_sweep(self, f):
        if f.get("sweep_helix") and os.environ.get("FW_SWEEP_HELIX") != "0":
            return self.sweep_along_helix(f)
        if f.get("thread"):
            self.note(f["name"], "not rebuilt", kind="thread", error="where it begins and ends can't be read from the file")
            return
        sks = [self.made[p] for p in (f.get("sweep_sketches") or f.get("parents", [])) if p in self.made
               and self.made[p].TypeId == "Sketcher::SketchObject"]
        if len(sks) == 1 and f.get("circular_profile"):
            path = sks[0]
            self.doc.recompute()   # the path sketch's Shape is empty until it is recomputed
            prof = self.circular_sweep_profile(f, path)   # sw2025: circular profile, no profile sketch
        elif len(sks) < 2:
            if self.sweep_around_circle(f, sks):
                return
            if self.sweep_along_model_edge(f, sks):
                return
            self.note(f["name"], "not rebuilt", kind="sweep", error="needs a profile and a path sketch")
            return
        elif f.get("sweep_sketches"):
            prof, path = sks            # as the file names them
            self.doc.recompute()        # the path's Shape is empty until then
        else:
            closed = [k for k in sks if k.Shape.Wires and k.Shape.Wires[0].isClosed()]
            prof = closed[0] if closed else sks[0]
            path = [k for k in sks if k is not prof][0]
        cut = self.sweep_is_cut(f)
        spines = self._sweep_paths(path.Shape.Edges)
        if not spines:
            self.note(f["name"], "not rebuilt", kind="sweep", error="its path sketch also holds a guide curve")
            return

        def make(var):
            turn, spine = var
            o = self.body.newObject("PartDesign::SubtractivePipe" if cut else "PartDesign::AdditivePipe", "Feature")
            o.Label = f["name"]
            o.Profile = prof
            o.Spine = (path, spine)
            o.Transition = turn
            o.Refine = True
            return o

        obj, err, var = self.try_variants(f["name"], make, [(turn, spine) for spine in spines
                                                             for turn in ("Transformed", "Right corner", "Round corner")])
        if obj is not None:
            self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="sweep", mismatch=self.pct(err))

    @staticmethod
    def _sweep_paths(edges):
        """[the edges of a path] of a path sketch, each a way to sweep. A second curve in it is the guide. Where the
        shorter one keeps its distance to the other all along, the profile stays as it is, so either is the path; any
        other guide would be lost: []."""
        whole = [["Edge%d" % (i + 1) for i in range(len(edges))]]
        chains = Part.sortEdges(edges) if len(edges) > 1 else []
        if len(chains) < 2:
            return whole
        wires = [Part.Wire(chain) for chain in chains]
        away = [[other.distToShape(Part.Vertex(p))[0] for p in wire.discretize(25)] for wire, other in (wires[:2], wires[1::-1])]
        if len(wires) != 2 or any(wire.isClosed() for wire in wires) or min(max(row) - min(row) for row in away) > 1e-3:
            return []
        paths = []
        for wire in sorted(wires, key=lambda wire: -wire.Length):
            paths.append([name for name, edge in zip(whole[0], edges)
                          if wire.distToShape(Part.Vertex(edge.valueAt(0.5 * (edge.FirstParameter + edge.LastParameter))))[0] < 1e-6])
        return paths

    def sweep_around_circle(self, f, sks):
        """A sweep with a profile sketch and no path: the path can be an earlier sketch that is one circle
        whose axis lies in the profile's plane and which passes through the profile (ValveTransparentPart2
        Cut-Sweep2/3: the chamfer profile swept round each side arm's end, Sketch105/Sketch110). A sweep
        round a circle is a revolve about its axis, so a Groove (cut) or Revolution is made. Kept only when
        it brings the shape closer to the file."""
        if len(sks) != 1 or self.ref is None or self.tip_shape() is None:
            return False
        prof = sks[0]
        self.doc.recompute()
        try:
            wires = prof.Shape.Wires
            if not wires or not all(w.isClosed() for w in wires):
                return False
            face = Part.Face(wires[0])
            n = V(face.normalAt(0, 0)).normalize()
            p0 = V(wires[0].Vertexes[0].Point)
        except Exception:
            return False
        cands = []
        for o in reversed(self.doc.Objects):
            if o is prof or o.TypeId != "Sketcher::SketchObject" or o not in self.made.values():
                continue
            c = self._single_circle(o)
            if c is None:
                continue
            centre, axis, rad, _ = c
            if abs(axis.dot(n)) > 1e-6 or abs((centre - p0).dot(n)) > 1e-6:
                continue
            try:
                if o.Shape.Edges[0].distToShape(face)[0] > 1e-6:
                    continue
            except Exception:
                continue
            cands.append((o, centre, axis))
            if len(cands) >= 4:
                break
        if not cands:
            return False
        tip = self.body.Tip
        before = self.mismatch(self.tip_shape())
        cut = self.sweep_is_cut(f)
        inv = prof.Placement.inverse()

        def make(var):
            path, centre, axis = var
            sk = self.body.newObject("Sketcher::SketchObject", "Sketch")
            sk.Label = "%s (%s about %s)" % (prof.Label, f["name"], path.Label)
            sk.MapMode = "Deactivated"
            sk.Placement = prof.Placement
            for g in prof.Geometry:
                sk.addGeometry(g.copy(), False)
            a, b = inv.multVec(centre - axis * 10), inv.multVec(centre + axis * 10)
            sk.addGeometry(Part.LineSegment(V(a.x, a.y, 0), V(b.x, b.y, 0)), True)
            sk.Visibility = False
            o = self.body.newObject("PartDesign::Groove" if cut else "PartDesign::Revolution", "Feature")
            o.Label = f["name"]
            o.Profile = sk
            o.ReferenceAxis = (sk, ["Axis0"])
            o.Angle = 360.0
            o.Refine = True
            return o
        obj, err, var = self.try_variants(f["name"], make, cands)
        if obj is None or err >= before - 1e-6 * self.ref_vol:
            self.note(f["name"], "circle sweep not kept", kind="sweep", tried=len(cands), before=self.pct(before),
                      best=self.pct(err) if obj is not None else None,
                      errors=[str(e)[:120] for e in getattr(self, "variant_errors", [])[:3]])
            if obj is not None:
                keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj)
                self._drop_new(keep, tip)
            self.body.Tip = tip
            return False
        self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt", kind="sweep", path="revolved about the axis of %s" % var[0].Label,
                  mismatch=self.pct(err))
        return True

    def sweep_along_model_edge(self, f, sks):
        """A sweep with a profile sketch and no path sketch: SOLIDWORKS swept it along an edge of the model
        (food_processor middle-gear plate: the bent tab's side profile along the plate's arc edge). The
        candidate paths are edges of the shape so far that start at a profile corner and leave the profile's
        plane. With no profile at all (the reader left the sketch empty), an earlier such sweep's profile
        mirrored about the origin planes is tried. Kept only when it brings the shape closer to the file."""
        tip = self.body.Tip
        shape = self.tip_shape()
        if tip is None or shape is None or self.ref is None:
            return False
        profiles = []
        if sks:
            sk = sks[0]
            self.doc.recompute()
            if sk.Shape.Wires and sk.Shape.Wires[0].isClosed():
                profiles.append(sk)
        else:
            for src in getattr(self, "_edge_sweep_profiles", []):
                for k in range(3):
                    m = self.mirrored_profile(src, k, f["name"] + " profile")
                    self.body.Tip = tip
                    if m is not None:
                        profiles.append(m)
            self.doc.recompute()   # a new sketch's Shape is empty until it is recomputed (r21: tab 2 found no wire)
            self.body.Tip = tip
            # The other side need not be a true mirror (middle-gear plate: tab transition 2 ends 0.44 lower and
            # is steeper than transition 1): the stored solid's own face in each mirrored profile's plane, cut to
            # that profile's extent, is tried as well.
            for m in list(profiles):
                sec = self.section_profile(m, f["name"] + " section")
                self.body.Tip = tip
                if sec is not None:
                    profiles.append(sec)
            self.doc.recompute()
            self.body.Tip = tip
        if not profiles:
            return False
        variants = []
        for prof in profiles:
            try:
                wire = prof.Shape.Wires[0]
                plane = wire.findPlane()
            except Exception:
                continue
            if plane is None:
                continue
            n = V(plane.Axis).normalize()
            corners = [v.Point for v in wire.Vertexes]
            for i, e in enumerate(shape.Edges):
                ends = [v.Point for v in e.Vertexes]
                if not ends or not any(min((c - q).Length for c in corners) < 1e-4 for q in ends):
                    continue
                try:
                    lo, hi = e.ParameterRange
                    if all(abs((e.valueAt(lo + k * (hi - lo) / 4) - corners[0]).dot(n)) < 1e-6 for k in range(5)):
                        continue     # lies in the profile's plane
                except Exception:
                    continue
                variants.append((prof, "Edge%d" % (i + 1)))
        made = [] if sks else [m.Name for m in profiles]

        def drop_unused(used):
            for name in [n for n in made if n != used]:
                m = self.doc.getObject(name)
                if m is None:
                    continue
                try:
                    self.body.removeObject(m)
                except Exception:
                    pass
                self.doc.removeObject(name)
            self.body.Tip = self.made.get(f["name"], tip)
        variants = variants[:12]
        if sks:
            # r70: a "belt" sweep: the path is the closed outline of a flat face square to the profile's plane,
            # and the profile need not touch it (head.sldprt Cut-Sweep1: a 1 mm belt cut round the 131 x 53.5 x 28
            # block over x +-52.5; the profile is on the front face, the path is an end face's outline)
            variants += self.belt_sweep_paths(profiles[0], shape)
        if not variants:
            self.note(f["name"], "edge sweep not tried", kind="sweep", profiles=len(profiles),
                      reason="no shape edge starts at a profile corner and leaves the profile's plane")
            drop_unused(None)
            return False
        variants = variants[:16]
        before = self.mismatch(shape)
        cut = self.sweep_is_cut(f)

        def make(var):
            prof, edge = var[0], var[1]
            o = self.body.newObject("PartDesign::SubtractivePipe" if cut else "PartDesign::AdditivePipe", "Feature")
            o.Label = f["name"]
            o.Profile = prof
            o.Spine = (tip, list(edge) if isinstance(edge, (list, tuple)) else [edge])
            if len(var) > 2:
                o.Transition = var[2]
            o.Refine = True
            return o
        obj, err, var = self.try_variants(f["name"], make, variants)
        if obj is None or err >= before - 1e-6 * self.ref_vol:
            self.note(f["name"], "edge sweep not kept", kind="sweep", profiles=len(profiles), tried=len(variants),
                      before=self.pct(before), best=self.pct(err) if obj is not None else None,
                      errors=[str(e)[:120] for e in getattr(self, "variant_errors", [])[:3]])
            if obj is not None:
                keep = set(o.Name for o in self.doc.Objects) - self.new_names(obj)
                self._drop_new(keep, tip)
            drop_unused(None)
            self.body.Tip = tip
            return False
        drop_unused(var[0].Name)
        self.body.Tip = obj
        self.made[f["name"]] = obj
        if sks:
            self.__dict__.setdefault("_edge_sweep_profiles", []).append(var[0])
        trimmed = self.trim_edge_sweep_ends(f, obj, shape, var)
        if trimmed is not None:
            err = trimmed
        self.note(f["name"], "rebuilt", kind="sweep", path="model edge", mirrored_profile=not sks,
                  mismatch=self.pct(err), end_trimmed=trimmed is not None)
        return True

    @staticmethod
    def end_plane_box(point, normal, size):
        """F1: (origin, x, y, z) of a size**3 box standing on the plane (point, normal) on the normal's side,
        centred on point in the plane: z = normal; the origin is the box corner."""
        n = normal * (1.0 / normal.Length)
        a = V(1, 0, 0) if abs(n.x) < 0.9 else V(0, 1, 0)
        x = a - n * a.dot(n)
        x = x * (1.0 / x.Length)
        y = n.cross(x)
        return point - x * (size / 2) - y * (size / 2), x, y, n

    def edge_sweep_end_planes(self, shape, edge, ends):
        """F1: (point, outward normal) of each flat face of the shape before the sweep that meets a path end
        and does not hold the path edge (middle-gear plate: the plate's slanted side at the arc's far end)."""
        out = []
        for q in ends:
            for fc in shape.Faces:
                if not isinstance(fc.Surface, Part.Plane):
                    continue
                if not any((v.Point - q).Length < 1e-6 for v in fc.Vertexes):
                    continue
                if any(e.isSame(edge) for e in fc.Edges):
                    continue
                try:
                    n = V(fc.normalAt(*fc.Surface.parameter(q)))
                except Exception:
                    continue
                if n.Length < 1e-9:
                    continue
                out.append((q, n))
                out.append((q, n * -1.0))      # in case the face's orientation is reversed; the wrong side
                                               # cuts the body and is dropped by the score
        return out

    def trim_edge_sweep_ends(self, f, obj, shape, var):
        """F1 (tiny-diff group): SOLIDWORKS ends a sweep along a model edge in the plane of the face next to the
        path's end; the pipe ends square to the path (middle-gear plate tab transitions: 0.252 + 0.187 % extra
        wedges). Each such plane is tried as a cut of everything past it near the pipe (a SubtractiveBox), kept
        only when it brings the shape closer. Returns the new mismatch, or None. FW_SWEEP_END_TRIM=0: off."""
        if os.environ.get("FW_SWEEP_END_TRIM") == "0" or self.ref is None or len(var) > 2 or isinstance(var[1], (list, tuple)):
            return None
        try:
            edge = shape.Edges[int(str(var[1])[4:]) - 1]
            ends = [v.Point for v in edge.Vertexes]
            tool = obj.AddSubShape
            size = 2 * tool.BoundBox.DiagonalLength
        except Exception:
            return None
        best = None
        for q, n in self.edge_sweep_end_planes(shape, edge, ends):
            err0 = self.mismatch(self.tip_shape())
            before = set(o.Name for o in self.doc.Objects)
            tip = self.body.Tip
            b = self.body.newObject("PartDesign::SubtractiveBox", "Feature")
            b.Label = f["name"] + " end"
            b.Length = b.Width = b.Height = size
            o, x, y, z = self.end_plane_box(q, n, size)
            try:
                b.MapMode = "Deactivated"
            except Exception:
                pass
            b.Placement = App.Placement(o, App.Rotation(x, y, z, "ZXY"))
            b.Refine = True
            ok = self.recompute_ok(b) and b.Shape.isValid()
            err = self.mismatch(b.Shape) if ok else float("inf")
            if err < err0 - 1e-6 * self.ref_vol:
                best = err
                self.made[f["name"]] = b
                self.body.Tip = b
            else:
                self._drop_new(before, tip)
                self.body.Tip = tip
        return best

    @staticmethod
    def sweep_is_cut(f):
        """r71: older files give a cut sweep the generic type "Feature" (head.sldprt Cut-Sweep1, SOLIDWORKS 2009):
        r70's belt variants were then built as added sweeps and refused. The name decides there, as for
        "Cut-Extrude"."""
        if f.get("type") == "SweepCut":
            return True
        return f.get("type") not in ("Sweep",) and str(f.get("name", "")).lower().startswith("cut")

    BELT_FACES = 4

    def belt_sweep_paths(self, prof, shape):
        """(profile, [edge names], transition) for each flat face of shape square to the profile's plane whose
        outer outline is closed and crosses the profile's plane along an edge parallel to the profile's normal
        (the belt path). The faces nearest the profile's middle come first."""
        try:
            wire = prof.Shape.Wires[0]
            plane = wire.findPlane()
            n = V(plane.Axis).normalize()
            c0 = wire.CenterOfMass if hasattr(wire, "CenterOfMass") else wire.BoundBox.Center
        except Exception:
            return []
        found = []
        for face in shape.Faces:
            try:
                if type(face.Surface).__name__ != "Plane":
                    continue
                fn = face.normalAt(*face.Surface.parameter(face.CenterOfMass))
                if abs(fn.dot(n)) > 1e-6:
                    continue
                outer = face.OuterWire
                if not outer.isClosed():
                    continue
                crosses = False
                for e in outer.Edges:
                    if len(e.Vertexes) != 2:
                        continue
                    d = e.Vertexes[1].Point - e.Vertexes[0].Point
                    if d.Length > 1e-9 and abs(abs(d.dot(n)) - d.Length) < 1e-6 * d.Length and any(
                            abs((v.Point - c0).dot(n)) < 1e-4 for v in e.Vertexes):
                        crosses = True
                        break
                if not crosses:
                    continue
                names = []
                for e in outer.Edges:
                    for k, se in enumerate(shape.Edges, 1):
                        if se.isSame(e):
                            names.append("Edge%d" % k)
                            break
                if len(names) != len(outer.Edges):
                    continue
                # the profile's middle measured across the face: nearest faces first
                off = abs((face.CenterOfMass - c0).dot(fn))
                found.append((off, names))
            except Exception:
                continue
        found.sort(key=lambda x: x[0])
        out = []
        for _off, names in found[:self.BELT_FACES]:
            out += [(prof, names, "Right corner"), (prof, names, "Transformed")]
        return out

    def section_profile(self, prof, label):
        """A hidden sketch in prof's plane holding the stored solid's face in that plane, cut to prof's extent
        (its bounding box, thickened across the plane). None when the stored solid has no such face or the cut is not one
        face of lines and arcs."""
        if self.ref is None:
            return None
        try:
            wire = prof.Shape.Wires[0]
            plane = wire.findPlane()
            if plane is None:
                return None
            n = V(plane.Axis).normalize()
            origin = wire.Vertexes[0].Point
            bb = wire.BoundBox
            # thickened across the plane only: a margin in the plane would take a sliver of the face next door
            # and move the corners the sweep path must start from
            pad = 1e-3 * max(1.0, bb.DiagonalLength)
            px, py, pz = (max(1e-7, pad * abs(c)) for c in (n.x, n.y, n.z))
            box = Part.makeBox(bb.XLength + 2 * px, bb.YLength + 2 * py, bb.ZLength + 2 * pz,
                               V(bb.XMin - px, bb.YMin - py, bb.ZMin - pz))
            pieces = []
            for fc in self.ref.Faces:
                if not isinstance(fc.Surface, Part.Plane):
                    continue
                a = V(fc.Surface.Axis)
                if abs(abs(a.dot(n)) - a.Length) > 1e-9 or abs((fc.Vertexes[0].Point - origin).dot(n)) > 1e-6:
                    continue
                cut = fc.common(box)
                pieces.extend(g for g in cut.Faces if g.Area > 1e-6)
            if len(pieces) != 1:
                return None
            outer = pieces[0].OuterWire
            inv = prof.Placement.inverse()
            loc = lambda q: inv.multVec(q)
            geos = []
            for e in outer.Edges:
                lo, hi = e.ParameterRange
                a, b = loc(e.valueAt(lo)), loc(e.valueAt(hi))
                if isinstance(e.Curve, (Part.Line, Part.LineSegment)):
                    geos.append(Part.LineSegment(a, b))
                elif isinstance(e.Curve, Part.Circle) and not e.isClosed():
                    geos.append(Part.ArcOfCircle(a, loc(e.valueAt((lo + hi) / 2)), b))
                else:
                    return None
        except Exception:
            return None
        if self.mismatch_area_same(prof, pieces[0]):
            return None
        m = self.body.newObject("Sketcher::SketchObject", "Sketch")
        m.Label = label
        m.MapMode = "Deactivated"
        m.Placement = prof.Placement
        for g in geos:
            m.addGeometry(g, False)
        m.Visibility = False
        return m

    @staticmethod
    def mismatch_area_same(prof, face):
        """True when the section is the profile itself (nothing new to try)."""
        try:
            own = Part.Face(prof.Shape.Wires[0])
            return abs(own.Area - face.Area) < 1e-6 * max(1.0, own.Area) and own.common(face).Area > own.Area * (1 - 1e-6)
        except Exception:
            return False

    def mirrored_profile(self, src, axis, label):
        """A hidden sketch: src's edges mirrored about the origin plane square to model axis `axis`."""
        def mir(v):
            v = V(v)
            if axis == 0:
                v.x = -v.x
            elif axis == 1:
                v.y = -v.y
            else:
                v.z = -v.z
            return v
        try:
            base = mir(src.Placement.Base)
            normal = mir(src.Placement.Rotation.multVec(V(0, 0, 1)))
            pl = App.Placement(base, App.Rotation(V(0, 0, 1), normal))
            inv = pl.inverse()
            loc = lambda q: inv.multVec(mir(q))
            geos = []
            for e in src.Shape.Edges:
                lo, hi = e.ParameterRange
                a, b = loc(e.valueAt(lo)), loc(e.valueAt(hi))
                if isinstance(e.Curve, Part.Line):
                    geos.append(Part.LineSegment(a, b))
                elif e.isClosed():
                    c = loc(e.Curve.Center)
                    geos.append(Part.Circle(V(c.x, c.y, 0), V(0, 0, 1), e.Curve.Radius))
                else:
                    geos.append(Part.ArcOfCircle(a, loc(e.valueAt((lo + hi) / 2)), b))
        except Exception:
            return None
        m = self.body.newObject("Sketcher::SketchObject", "Sketch")
        m.Label = label
        m.MapMode = "Deactivated"
        m.Placement = pl
        for g in geos:
            m.addGeometry(g, False)
        m.Visibility = False
        return m

    def circular_sweep_profile(self, f, path):
        """A hidden sketch holding the circle of a circular-profile sweep: at the start of the
        path, normal to it (sw2025-features)."""
        edges = path.Shape.Edges
        wire = Part.Wire(Part.__sortEdges__(edges))
        start = wire.OrderedVertexes[0].Point
        first = wire.OrderedEdges[0]
        lo, hi = first.ParameterRange
        at = lo if (first.valueAt(lo) - start).Length <= (first.valueAt(hi) - start).Length else hi
        z = first.tangentAt(at).normalize()
        x = V(1, 0, 0) if abs(z.x) < 0.9 else V(0, 1, 0)
        x = (x - z * x.dot(z)).normalize()
        sk = self.body.newObject("Sketcher::SketchObject", "Sketch")
        sk.Label = f["name"] + " profile"
        sk.MapMode = "Deactivated"
        sk.Placement = App.Placement(start, App.Rotation(x, z.cross(x), z, "ZXY"))
        sk.addGeometry(Part.Circle(V(0, 0, 0), V(0, 0, 1), f["circular_profile"] / 2), False)
        sk.Visibility = False
        return sk

    def planar_face_candidates(self, shape, limit=24, normal=None):
        """Names of the planar faces of shape (largest first), optionally only those parallel to normal."""
        rows = []
        for i, fc in enumerate(shape.Faces):
            if not isinstance(fc.Surface, Part.Plane):
                continue
            if normal is not None:
                n = V(fc.Surface.Axis).normalize()
                if abs(abs(n.dot(normal)) - 1) > 1e-6:
                    continue
            rows.append((-fc.Area, "Face%d" % (i + 1)))
        return [name for _a, name in sorted(rows)[:limit]]

    def thread_dims(self, f):
        """Pitch, profile height, crest land and flank angle (mm, radians) from the thread
        profile's dimensions, which SolidWorks lists with the Thread feature."""
        out = {}
        for d in f.get("dimensions") or []:
            key = str(d.get("name", "")).split("@")[0]
            if key in ("Pitch", "Profile_Height", "Profile_Land", "Profile_Angle"):
                v = d.get("system_value")
                if v is not None:
                    out[key] = v if key == "Profile_Angle" else v * 1000.0
        return out

    def thread_edges(self, f, dims):
        """Circular edges of the shape so far that could be the thread's start edge: the thread's
        diameter dimension (D6, type 6) and an end of a cylinder of that radius."""
        dia = None
        for d in f.get("dimensions") or []:
            if d.get("type") == 6 and str(d.get("name", "")).split("@")[1:2] == [f["name"]]:
                dia = d.get("system_value", 0) * 1000.0
        tip = self.tip_shape()
        if not dia or tip is None:
            return []
        out = []
        for e in tip.Edges:
            cv = _curve(e)
            if not isinstance(cv, Part.Circle) or abs(cv.Radius - dia / 2.0) > 1e-4 or not e.isClosed():
                continue
            key = (round(cv.Center.x, 4), round(cv.Center.y, 4), round(cv.Center.z, 4))
            if any(k == key for k, *_ in out):
                continue
            out.append((key, cv.Center, cv.Axis, cv.Radius))
        return [(c, n, r) for _k, c, n, r in out[:6]]

    def build_thread(self, f):
        """SolidWorks Thread (a helical sweep of a library profile) as a FreeCAD helix: the
        profile's flanks, crest land and height from its dimensions, cut into (or added to) the
        circular edge the thread starts on. The side the material is on picks the direction.
        Judged by the volume it removes or adds, not by a boolean against SolidWorks' shape:
        two near-coincident helical surfaces are where OpenCASCADE booleans stall."""
        dims = self.thread_dims(f)
        if "centre" not in f or not f.get("radius"):
            edges = self.thread_edges(f, dims)
            if not edges:
                self.note(f["name"], "not rebuilt", kind="thread", error="no thread edge in the export")
                return False
            for c_, n_, r_ in edges:                # SolidWorks did not give the edge: try each match
                if self.build_thread(dict(f, centre=list(c_), axis=list(n_), radius=r_)):
                    return True
            self.note(f["name"], "not rebuilt", kind="thread", error="no circular edge took the thread")
            return False
        pitch = dims.get("Pitch") or (f.get("Pitch") if f.get("PitchOverride") else None)
        height = dims.get("Profile_Height")
        if not pitch or not height:
            self.note(f["name"], "not rebuilt", kind="thread", error="no pitch or profile height")
            return False
        land = dims.get("Profile_Land", pitch / 8.0)
        half = (dims.get("Profile_Angle") or math.radians(60.0)) / 2.0
        r = f["radius"]
        if f.get("DiameterOverride") and f.get("Diameter"):
            r = f["Diameter"] / 2.0
        internal = "tap" in str(f.get("Type", "")).lower()
        cut = int(f.get("ThreadMethod", 0)) == 0
        if int(f.get("EndCondition", 0)) == 1 and f.get("Revolutions"):
            length = f["Revolutions"] * pitch
        else:
            length = f.get("BlindDepth") or 0.0
        if length <= 0:
            self.note(f["name"], "not rebuilt", kind="thread", error="no thread length")
            return False
        offset = f.get("OffsetDistance", 0.0) if f.get("Offset") else 0.0
        t = math.tan(half)
        spare = (pitch - land - 2 * height * t) / (2 * t)
        e = max(0.0, min(0.02 * pitch * 4, spare * 0.5)) if cut else 0.0   # overshoot into the air
        w0 = land / 2.0
        w1 = w0 + (height + e) * t
        side = 1.0 if internal else -1.0          # the groove goes outwards for a tapped hole
        if cut:
            prof = [(r + side * height, -w0), (r - side * e, -w1), (r - side * e, w1), (r + side * height, w0)]
        else:                                     # added thread: the tooth stands on the edge's surface
            prof = [(r, -w1), (r - side * height, -w0), (r - side * height, w0), (r, w1)]
        c = V(*f["centre"])
        n = V(*f["axis"])
        n.normalize()
        u = n.cross(V(1, 0, 0)) if abs(n.x) < 0.9 else n.cross(V(0, 1, 0))
        u.normalize()

        def make(var):
            sign, osign = var
            ax = n * sign
            start = c + ax * (offset * osign)
            sk = self.body.newObject("Sketcher::SketchObject", "Sketch")
            sk.Label = f["name"] + " profile"
            sk.MapMode = "Deactivated"
            sk.Placement = App.Placement(start, App.Rotation(u, ax, u.cross(ax), "ZXY"))
            pts = [V(x, y, 0) for x, y in prof]
            for p, q in zip(pts, pts[1:] + pts[:1]):
                sk.addGeometry(Part.LineSegment(p, q))
            for i in range(4):
                sk.addConstraint(Sketcher.Constraint("Coincident", i, 2, (i + 1) % 4, 1))
            sk.Visibility = False
            o = self.body.newObject("PartDesign::SubtractiveHelix" if cut else "PartDesign::AdditiveHelix", "Feature")
            o.Label = f["name"]
            o.Profile = sk
            o.ReferenceAxis = (sk, ["V_Axis"])
            o.Mode = "pitch-height-angle"
            o.Pitch = pitch
            o.Height = length
            o.LeftHanded = not f.get("RightHanded", True)
            o.Refine = False
            return o

        # the thread runs along the axis into the material: probe the solid on both sides of the
        # edge (a helix variant costs a long boolean, so only undecided ones are tried)
        signs = [1.0, -1.0]
        tip = self.tip_shape()
        if tip is not None:
            probe = r - 2.0 * height if not internal else r + 2.0 * height
            if not internal and probe <= 0:
                probe = r * 0.5
            hits = []
            for s_ in signs:
                p = c + n * (s_ * min(length, 1.0) * 0.5) + u * probe
                try:
                    hits.append(tip.isInside(p, 1e-6, True))
                except Exception:
                    hits.append(None)
            if hits.count(True) == 1:
                signs = [signs[hits.index(True)]]
        variants = [(s_, -1.0 if f.get("ReverseOffset") else 1.0) for s_ in signs]
        area = (land + height * t) * height        # groove (or tooth) cross-section, roughly
        expect = area * 2 * math.pi * (r + side * height / 2.0) * length / pitch
        base_tip = self.body.Tip
        v0 = abs(base_tip.Shape.Volume) if base_tip is not None else 0.0
        why = []
        for var in variants:
            before = set(o.Name for o in self.doc.Objects)
            try:
                obj = make(var)
                self.doc.recompute()
                shape = obj.Shape
                ok = obj.isValid() and not shape.isNull() and shape.isValid()
                dv = (v0 - abs(shape.Volume)) if cut else (abs(shape.Volume) - v0)
                if ok and 0.3 * expect <= dv <= 3.0 * expect:
                    self.made[f["name"]] = obj
                    self.note(f["name"], "rebuilt", kind="thread", volume=round(dv, 3),
                              expected=round(expect, 3))
                    return True
                why.append("%s: %s, volume %.3f (expected %.3f)" % (var, "valid" if ok else "invalid", dv, expect))
            except Exception as exc:
                why.append("%s: %s" % (var, str(exc)[:120]))
            self._drop_new(before, base_tip)
        self.variant_errors = why
        self.note(f["name"], "failed", kind="thread")
        return False

    def a_thread(self, f):
        """Threads are added once the rest of the tree has been checked against SolidWorks'
        shape (see add_threads)."""
        self.pending_threads = getattr(self, "pending_threads", [])
        self.pending_threads.append(f)
        self.note(f["name"], "deferred", kind="thread")

    def add_threads(self):
        """Builds the deferred threads on the finished tree; their log rows are replaced."""
        for f in getattr(self, "pending_threads", []):
            self.log = [row for row in self.log if not (row["feature"] == f["name"] and row["status"] == "deferred")]
            try:
                self.build_thread(f)
            except Exception as exc:
                self.note(f["name"], "failed", kind="thread", error=str(exc)[:200])
        self.pending_threads = []

    def hole_from_profile(self, f):
        """Hole Wizard: SolidWorks keeps the hole's cross-section as a sketch (sketch y = the hole
        axis, into the material) and its positions as a 3D sketch. One Groove per position."""
        subs = f.get("sub_sketches") or []
        prof = [s for s in subs if s.get("segments")]
        spots = [s for s in subs if not s.get("segments") and s.get("points")]
        if not prof or not spots:
            return False
        prof = prof[0]
        pts = [V(*p["at"]) for p in spots[0]["points"]]
        base = sketch_placement(prof["to_model"])
        made = []
        for k, at in enumerate(pts):
            sk = self.body.newObject("Sketcher::SketchObject", "Sketch")
            sk.Label = "%s profile%d" % (f["name"], k + 1)
            sk.MapMode = "Deactivated"
            sk.Placement = App.Placement(at, base.Rotation)
            for seg in prof["segments"]:
                g = self.segment(seg)
                if g is not None:
                    sk.addGeometry(g, bool(seg.get("construction")))
            sk.Visibility = False
            o = self.body.newObject("PartDesign::Groove", "Feature")
            o.Label = f["name"] if not k else "%s (%d)" % (f["name"], k + 1)
            o.Profile = sk
            o.ReferenceAxis = (sk, ["V_Axis"])
            o.Angle = 360.0
            o.Refine = True
            made.append(o)
        self.doc.recompute()
        tip = self.tip_shape()
        self.profile_holes = made
        if tip is None or not tip.isValid() or any(not o.isValid() for o in made):
            self.undo_profile_holes(f)
            return False
        self.made[f["name"]] = made[-1]
        self.note(f["name"], "rebuilt", kind="hole", holes=len(made), how="profile",
                  mismatch=self.pct(self.mismatch(self.tip_shape())))
        return True

    def edges_matching(self, samples, tol=1e-3):
        shape = self.tip_shape()
        out = []
        if shape is None:
            return out
        for pts in samples:
            for i, e in enumerate(shape.Edges):
                if all(e.distToShape(Part.Vertex(V(*q)))[0] < tol for q in pts):
                    out.append("Edge%d" % (i + 1))
                    break
        return out

    def missing_round_radii(self, limit=4):
        """Radii of the stored solid's round faces (cylinders, tori) that the part built so far does
        not have, most faces first: the fillet radius when the file gives none."""
        def radii(shape):
            out = {}
            for fc in shape.Faces:
                s = fc.Surface
                if isinstance(s, Part.Cylinder):
                    r = s.Radius
                elif isinstance(s, Part.Toroid):
                    r = s.MinorRadius
                else:
                    continue
                k = round(r, 4)
                out[k] = out.get(k, 0) + 1
            return out
        if self.ref is None:
            return []
        want = radii(self.ref)
        tip = self.tip_shape()
        have = radii(tip) if tip is not None and not tip.isNull() else {}
        gone = [(n - have.get(r, 0), r) for r, n in want.items() if n > have.get(r, 0) and r > 1e-4]
        return [r for _n, r in sorted(gone, reverse=True)][:limit]

    NATIVE_DRESSUP_KEYS = ("native_shaft_dressup", "native_combine_fillet_stock", "native_bore_rim_fillet",
                           "native_split_chamfer", "end_cap_owner")

    def unbuilt_dressup_parents(self, f):
        """r57: the solid features a fillet/chamfer stands on (its parents that are not sketches or planes) that
        did not rebuild."""
        kinds = {g["name"]: g for g in (getattr(self, "tree", None) or {}).get("features", ())}
        made = getattr(self, "made", None) or {}
        out = []
        for p in f.get("parents") or ():
            g = kinds.get(p)
            if g is None or g.get("type") in ("RefPlane", "ProfileFeature", "3DProfileFeature") or "sketch" in g:
                continue
            if g.get("suppressed"):
                continue
            if p not in made:
                out.append(p)
        return out

    def dressup_on_unbuilt(self, f, kind):
        """r57: a fillet/chamfer whose every solid parent did not rebuild has no edges to work on here (collar
        Fillet1 on CirPattern2, Fillet2 on Fillet1, Fillet3 on Fillet2: Run B searched each one, then listed it
        as "failed" with no reason). It is "not rebuilt" with the reason, at once."""
        if any(f.get(k) for k in self.NATIVE_DRESSUP_KEYS):
            return False
        parents = [p for p in f.get("parents") or () if p in {g["name"] for g in self.tree.get("features", ())}]
        unbuilt = self.unbuilt_dressup_parents(f)
        solid = [p for p in parents if p in unbuilt or p in self.made]
        solid = [p for p in solid if not (p in self.made and getattr(self.made[p], "TypeId", "") in (
            "Sketcher::SketchObject", "PartDesign::Plane", "PartDesign::Line", "PartDesign::Point"))]
        if not unbuilt or len(unbuilt) < len(solid):
            return False
        self.note(f["name"], "not rebuilt", kind=kind,
                  error="its edges are on %s, which did not rebuild" % ", ".join(unbuilt))
        return True

    def a_fillet(self, f):
        if "rim_round_circle" in f:
            from .annular_history import select
            edge = select(self.body.Tip.Shape, f["rim_round_circle"])
            self._api_dressup(f, "PartDesign::Fillet", [edge], lambda o: setattr(o, "Radius", f["radius"]))
            return
        if self.dressup_on_unbuilt(f, "fillet"):
            return
        if not f.get("radius") and not f.get("native_shaft_dressup") and not f.get("native_combine_fillet_stock") \
                and not f.get("native_bore_rim_fillet"):
            if f.get("full_round") and self._full_round_named(f):
                return
            # base_plunger Fillet1 (2005 file): the radius is not in the export ('radius' KeyError in r43).
            # The stored solid's round faces the part does not have yet give the candidates; the one whose
            # rolling ball finds the most edges is used.
            best = None
            for r in self.missing_round_radii():
                try:
                    n = len(self.fillet_signature_edges(r) or [])
                except Exception:
                    n = 0
                if n and (best is None or n > best[0]):
                    best = (n, r)
            if best is None:
                self.note(f["name"], "not rebuilt", kind="fillet", error="no radius in the file, none found in the stored solid")
                return
            self.note(f["name"], "radius from the stored solid", radius=best[1], edges=best[0])
            f = dict(f, radius=best[1])
        if f.get("native_shaft_dressup"):
            return self.a_shaft_dressup(f)
        if f.get("native_combine_fillet_stock"):
            from .body_combine import stock_corner_edge

            stock = self.made[f["native_combine_fillet_stock"]]
            edge = stock_corner_edge(stock, self.tip_shape())
            self._api_dressup(f, "PartDesign::Fillet", [edge], lambda o: setattr(o, "Radius", f["radius"]))
            return
        if f.get("native_bore_rim_fillet"):
            from .native_bore_fillet import upper_edge

            cut = self.made["Cut-Extrude1"]
            _, upper = f["native_bore_rim_fillet"]
            elevation = self.made["Plane1"].D1.Value if upper else 0.
            edge = upper_edge(cut.Shape, self.made["Sketch3"], elevation)
            self._api_dressup(f, "PartDesign::Fillet", [edge], lambda o: setattr(o, "Radius", f["radius"]))
            return
        edges = self.edges_matching(f.get("edges", []))
        guessed = not edges
        decoded = self._decoded_edges(f) if not edges and f.get("radius") else None
        try:
            unnamed = self._rounds_not_named(f, decoded) if decoded else []
        except Exception:
            unnamed = []        # an extra: the fillet is built without it
        if decoded and self._fillet_named(f, decoded):
            if unnamed:
                self._round_unnamed(f, unnamed)
            return
        if not decoded and self._fillet_partly_named(f):
            return
        if not edges and f.get("radius"):
            # No usable native edge points (2025 withholds them; older years when the edge-to-solid
            # join is unproven): edges whose rolling ball of this radius touches the stored solid.
            # r72: r65's time limit on the rolling-ball passes is off by default (FW_FILLET_SEARCH_BUDGET=1 turns it
            # on): cut short, they missed saddle Fillet1's edges (27.9 % with r63, 43.5 % since r65)
            stop = self._edge_search_deadline() if os.environ.get("FW_FILLET_SEARCH_BUDGET") == "1" else None
            share = self._time_share(f) if stop is None and self.FILLET_SEARCH_MIN > 0 else None
            if share is not None and share < self.FILLET_SEARCH_MIN:
                # r101: little time left: the rolling-ball passes stop too (saddle Fillet2 on r99: 391 s with
                # no trials, Fillet3 out of time)
                import time
                stop = time.monotonic() + max(2 * share, 20.0)
                self.note(f["name"], "edge search time-limited", kind="fillet", seconds=round(max(2 * share, 20.0)))
            elif stop is None and share is not None:
                stop = self._fillet_reserve_deadline(f)
            edges = self.fillet_signature_edges(f["radius"], deadline=stop)
            # edges rounded over only part of their length (a later feature split or trimmed them)
            loose = fillet_signature(self.tip_shape(), self.ref, f["radius"], (0.1, 0.3, 0.5, 0.7, 0.9), min_hits=2,
                                     deadline=stop)
            taken = getattr(self, "signature_fillets", {})
            if edges or loose or decoded:
                want = self.native_edge_count(f)
                more = self.cap_edge_groups(f) if want and len(edges) != want else []
                edges = self._fillet_edges_best(f, edges, loose, extra=more, deadline=stop, first=decoded)
                # filletedges r2: a decoded set still counts as guessed, so the "made the shape worse"
                # gate keeps working (SyringePart1 Fillet2 measured 0.339 -> 0.436 %)
                taken[f["radius"]] = f["name"]
                self.signature_fillets = taken
            elif f["radius"] in taken and self.body.Tip is not None:
                # an earlier fillet of the same radius already rounded these edges
                self.made[f["name"]] = self.body.Tip
                self.note(f["name"], "rebuilt", kind="fillet", edges=0, merged_into=taken[f["radius"]])
                return
        if not edges and f.get("radius"):
            # The rolling-ball test found nothing (SyringePart1 Fillet2/3: R0.25 round the drafted flange
            # outline): the outline loops of the parent extrude's flat caps, one loop at a time and all
            # together, compete with the old distance guess; the best one is kept if it helps.
            groups = self.cap_edge_groups(f)
            if groups:
                edges = self._fillet_edges_best(f, [], (), extra=groups)
        if not edges:
            # SolidWorks gave no usable edge points: fall back to finding them from the final shape
            edges = self.dressup_edges(f["radius"], "fillet")
        # with fewer edges than SOLIDWORKS lists, a sharp one only means that the guess is wrong
        sharp = guessed and len(edges) == self.native_edge_count(f) and self._edges_still_sharp(edges)
        self._api_dressup(f, "PartDesign::Fillet", edges, lambda o: setattr(o, "Radius", f["radius"]),
                          guessed=guessed and not sharp)
        if sharp:
            self._suppress_absent_round(f)

    NAMED_FILLET_WAIT = 40.0

    def _full_round_named(self, f):
        """The Full Round Fillet on the three faces that the file names (AX-122A Fillet2: the end of a slot in a Shell).
        It has no radius. False, with nothing left behind, when a face isn't found for sure or the round can't be made."""
        from . import open_faces
        base, rows = self.body.Tip, [f["full_round"]["sides"][0], f["full_round"]["center"], f["full_round"]["sides"][1]]
        if base is None or os.environ.get("FW_FULL_ROUND_NAMED") == "0":
            return False
        faces = [(open_faces.walls_of if row["hops"] else open_faces.numbers_of)(self, row)
                 if len(row["hops"]) < 2 else [] for row in rows]
        if any(len(numbers) != 1 for numbers in faces):
            self.note(f["name"], "faces of the full round not found", kind="fillet", faces=[len(numbers) for numbers in faces])
            return False

        def setup(obj, _var):
            for name, numbers in zip(("SideFace1", "CenterFace", "SideFace2"), faces):
                setattr(obj, name, [(base, ["Face%d" % numbers[0]])])
            if hasattr(obj, "TangentPropagation"):
                obj.TangentPropagation = False      # the faces of the file, no others (AX-122A: they'd meet around the slot)
        make = self._sf_feature(f, "filletkinds", "FULL_ROUND_FILLET", setup)
        obj = make(None) if make is not None else None
        if obj is None:
            return False
        if not self.recompute_ok(obj) or obj.Shape.isNull() or not obj.Shape.isValid():
            self.body.removeObject(obj)
            self.doc.removeObject(obj.Name)
            self.body.Tip = base
            return False
        self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt", kind="fillet", full_round=True, mismatch=self.pct(self.mismatch(obj.Shape)))
        return True

    def _rounds_not_named(self, f, decoded):
        """The straight edges that the file does not name although the stored solid has this fillet's round on them
        (clamp Fillet4: 5 of its 6 edges are named; the sixth is a mirrored one).

        Only when some of the file's references found no edge, no other fillet has this radius, and nothing copies
        this one: then the round can come from nowhere else. FW_ROUNDS_NOT_NAMED=0: never any."""
        if (os.environ.get("FW_ROUNDS_NOT_NAMED") == "0" or self.ref is None
                or max(self.native_edge_count(f) or 0, len(f["edge_paths"])) <= len(decoded)):
            return []
        for g in self.tree["features"]:
            if g is f or g.get("suppressed"):
                continue
            if str(g.get("kind", "")).lower().endswith("fillet") and abs((g.get("radius") or f["radius"]) - f["radius"]) < 1e-6:
                return []
            if f["name"] in g.get("parents", ()) and ("attern" in str(g.get("type")) or "irror" in str(g.get("type"))):
                return []
        rounds = [(V(face.Surface.Center), V(face.Surface.Axis).normalize(), face) for face in self.ref.Faces
                  if _is_a(face, Part.Cylinder) and abs(face.Surface.Radius - f["radius"]) < 1e-6 * f["radius"]]
        shape, more = self.tip_shape(), []
        for index, edge in enumerate(shape.Edges, 1):
            name = "Edge%d" % index
            if name in decoded or not _is_a(edge, Part.Line):
                continue
            sides = shape.ancestorsOfType(edge, Part.Face)
            if len(sides) != 2 or not all(_is_a(face, Part.Plane) for face in sides):
                continue
            middle = edge.valueAt(0.5 * (edge.FirstParameter + edge.LastParameter))
            along = (edge.Vertexes[-1].Point - edge.Vertexes[0].Point).normalize()
            one, two = (face.normalAt(*face.Surface.parameter(middle)) for face in sides)
            half = 0.5 * one.getAngle(two)
            if not 1e-3 < half < 0.5 * math.pi - 1e-3:
                continue
            inward = (one + two).normalize() * (-f["radius"] / math.cos(half))
            for centre in (middle + inward, middle - inward):       # an outer corner, an inner one
                if any(abs(abs(axis.dot(along)) - 1) < 1e-9 and (centre - point).cross(axis).Length < 1e-6 * self.scale
                       and face.distToShape(Part.Vertex(centre))[0] < 1.001 * f["radius"] for point, axis, face in rounds):
                    more.append(name)
                    break
        return more

    def _round_unnamed(self, f, edges):
        """Adds these edges to the fillet that was just built. They stay only when the part comes closer to the stored
        solid (hook Fillet2: its corner is made as a web, and the round found beside it is that web's)."""
        named = self._round_more(f, edges)
        if named:
            self.note(f["name"], "rounds the file does not name", kind="fillet", edges=edges, named=named)

    def _round_more(self, f, edges):
        """The number of edges the fillet that was just built had, when these are added to it because that brings the part
        closer to the stored solid; else 0, and the fillet is as it was."""
        obj = self.made.get(f["name"])
        if obj is None or obj is not self.body.Tip or obj.TypeId != "PartDesign::Fillet":
            return 0
        from . import named_fillet
        base, named = obj.Base
        found = named_fillet.best(base.Shape, [obj.Radius.Value], list(named) + [edge for edge in edges if edge not in named],
                                  self.NAMED_FILLET_WAIT, whole=True)
        if not found or not found[1]:
            return 0
        self._lines_do = os.environ.get("FW_LINES_NEAR") != "0"
        try:
            off = self.mismatch(obj.Shape)
            obj.Base = (base, found[1])
            if self.recompute_ok(obj) and self.mismatch(obj.Shape) < off - 1e-6 * self.ref_vol:
                return len(named)
        finally:
            self._lines_do = False
        obj.Base = (base, list(named))
        self.recompute_ok(obj)
        return 0

    MOST_DOUBTFUL = 4
    MANY_FACES = 80

    def _fillet_partly_named(self, f):
        """The Fillet on the edges that the file names for sure, when that is most of them. For the search all edges of
        the part are candidates again: it took 120 s to find nothing for Model mania 2003 Fillet2, where 30 of 31
        references give their edge. An edge that a doubtful reference can mean is added when the part comes closer to the
        stored solid with it. The fillet is noted as partial when some references are left."""
        sure, doubtful = self.__dict__.get("_named_partly", {}).pop(f["name"], (None, ()))
        if not sure or 2 * len(doubtful) > len(f["edge_paths"]) or os.environ.get("FW_FILLET_PARTLY_NAMED") == "0":
            return False
        base = self.body.Tip
        if not self._fillet_named(f, sure):
            return False
        if f["name"] not in self.made:      # left for after the next Fillet; its edges are read again then
            return True
        first = next((o for o in self.body.Group if getattr(o, "BaseFeature", None) is base), None)
        row = next((r for r in reversed(self.log) if r["feature"] == f["name"] and r["status"] == "rebuilt"), {})
        tries, left, unsure = self.MOST_DOUBTFUL, len(doubtful), len(doubtful)
        # all that the stored solid has a round on, in one go: one after the other took 78 s for model mania 2006
        found = self._round_searched(f) if left and self.made[f["name"]] is first and not self.over_budget() else 0
        if found:
            named = first.Base[1]
            known = [any(all(edge in named for edge in chain) for chain in chains) for chains in doubtful]
            doubtful = [chains for chains, there in zip(doubtful, known) if not there]
            left -= min(left, max(found, sum(known)))
        before = left
        for chains in doubtful if left else ():
            for chain in chains:
                if tries and not self.over_budget():
                    tries -= 1
                    if (self.made[f["name"]] is first and self._round_more(f, chain)) or self._round_in_steps(f, first, chain):
                        left -= 1
                        break
        # once more when the fillet has changed since (base linkage Fillet1)
        searched = found or (self._round_searched(f) if 0 < left < before and not self.over_budget() else 0)
        left = left if found else max(0, left - searched)
        if searched or left < unsure:
            tip = self.made[f["name"]]
            if self._same_shape_common(tip.Shape) is None and len(tip.Shape.Faces) > self.MANY_FACES:
                # OCC hadn't answered after four minutes for the 54 edges of model mania 2006
                common = self._lined_common(tip.Shape)
                self._common_hangs = common is not None
                if common is None:
                    common = self._common_in_time(tip.Shape)
                if common is not None:
                    self._remember_common(tip.Shape, common)
            row.update(edges=len(tip.Base[1]), mismatch=self.pct(self.mismatch(tip.Shape)))
        if left:
            row["partial"] = (row.get("partial") or 0) + left
        self.note(f["name"], "edges partly named", kind="fillet", sure=len(sure), doubtful=unsure,
                  searched=searched, left=left)
        return True

    PARTLY_NAMED_SEARCH = 10.0

    def _round_searched(self, f):
        """The number of edges added to the fillet that was just built because the stored solid has its round on them:
        for references that gave no edge at all. The search stops after PARTLY_NAMED_SEARCH seconds."""
        import time
        obj = self.made.get(f["name"])
        if obj is None or obj is not self.body.Tip or obj.TypeId != "PartDesign::Fillet":
            return 0
        base, named = obj.Base
        more = fillet_signature(base.Shape, self.ref, f["radius"], deadline=time.monotonic() + self.PARTLY_NAMED_SEARCH)
        more = [edge for edge in more or [] if edge not in named]
        return len(obj.Base[1]) - len(named) if more and self._round_more(f, more) else 0

    def _fillet_named(self, f, edges):
        """The Fillet on the edges the file itself names. The search for them on the stored solid takes up to 195 s a
        part (Phase1) and is not needed then: the only question is which of them OCC can round together. False, with
        nothing left behind, when none can be, or the solid ends up further from the stored one: the search decides
        as before. When it is fewer than half of them, the next Fillet is made first."""
        from . import named_fillet
        base = self.body.Tip
        if base is None or base.Shape.isNull():
            return False
        # AX132 C: 84 edges take 15 s, and more than 40 s on a busy computer; the search after that takes 180 s
        wait = self.NAMED_FILLET_WAIT + 0.5 * len(edges)
        found = named_fillet.best(base.Shape, [f["radius"], *self.eased_radii(f["radius"])], edges, wait)
        if not found:
            return False
        sharp = self._edges_still_sharp(edges)
        radius, kept = found
        if 2 * len(kept) < len(edges) and not sharp and self._next_fillet_first(f, edges):
            return True
        rows = len(self.log)
        if radius != f["radius"]:
            self.note(f["name"], "radius eased", radius=f["radius"], used=radius)
        self._lines_do = os.environ.get("FW_LINES_NEAR") != "0"     # nothing to choose from: only, is it worse?
        self._named_round = True
        try:
            self._api_dressup(f, "PartDesign::Fillet", edges, lambda o: setattr(o, "Radius", radius),
                              guessed=not sharp and not self._combine_ahead(f), kept=kept)
        finally:
            self._lines_do = self._named_round = False
        if f["name"] in self.made:
            if sharp:
                self._suppress_absent_round(f)
            return True
        del self.log[rows:]
        return False

    def _next_fillet_first(self, f, edges):
        """True when this Fillet, of whose edges OCC rounds fewer than half, is left for after the next one: OCC may take
        the same edges in the other order (phase 1: 2 of the 14 of Redondeo3, all of them after Redondeo4). Only when the
        next feature is a Fillet too, the file names all its edges and they are others, and nothing copies either of them.
        FW_FILLET_TURN=0: never."""
        if os.environ.get("FW_FILLET_TURN") == "0" or f["name"] in self.__dict__.setdefault("_turned_fillets", set()):
            return False
        rows = [g for g in self.tree["features"] if not g.get("suppressed")]
        at = next((i for i, g in enumerate(rows) if g["name"] == f["name"]), len(rows))
        later = rows[at + 1] if at + 1 < len(rows) else {}
        if later.get("kind") != "fillet" or not later.get("radius") or any(
                {f["name"], later["name"]} & set(g.get("parents", ())) and ("attern" in str(g.get("type")) or "irror" in str(g.get("type")))
                for g in rows[at + 2:]):
            return False
        others = self._decoded_edges(later)
        self.__dict__.get("_named_partly", {}).pop(later["name"], None)
        if not others or set(others) & set(edges):
            return False
        self._turned_fillets.add(f["name"])
        self._fillet_waits = (later["name"], f)
        self.note(f["name"], "made after the next Fillet", kind="fillet", edges=len(edges), next=later["name"])
        return True

    def _waiting_fillet(self, after=None):
        """Makes the Fillet that _next_fillet_first left for after this feature. after None: at the end of the tree, when
        that feature was never reached."""
        name, f = self.__dict__.get("_fillet_waits") or (None, None)
        if f is None or after not in (None, name):
            return
        self._fillet_waits = None
        try:
            if after is None or getattr(self, "timed_out", None):
                raise TreeTimeout("feature tree rebuild out of time")
            self.a_fillet(f)
        except TreeTimeout as exc:
            self.timed_out = getattr(self, "timed_out", None) or f["name"]
            self.note(f["name"], "not rebuilt", kind="fillet", error=str(exc)[:200])
        except Exception as exc:
            self.note(f["name"], "failed", kind="fillet", error=(str(exc) or type(exc).__name__)[:200])

    def _combine_ahead(self, f):
        """True when a Combine that keeps only a part of the body comes after this feature. Until then the body is far
        larger than the stored one, and a right fillet can bring it further away (AX-122A Fillet1 adds to a corner that the
        Combine cuts off later)."""
        features = self.tree["features"]
        after = features[next(n for n, g in enumerate(features) if g["name"] == f["name"]) + 1:]
        return any(g.get("kind") == "combine_bodies" and g.get("operation") != "add" for g in after)

    def _edges_still_sharp(self, edges):
        """True when every one of these edges is still an edge of SOLIDWORKS' own finished body, so that body
        has no round on any of them. AbsentRoundSuppressed / FW_ABSENT_ROUND=0 turns the test off."""
        flag = os.environ.get("FW_ABSENT_ROUND")
        try:
            if flag == "0" or (flag != "1" and not App.ParamGet(
                    "User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("AbsentRoundSuppressed", True)):
                return False
            shape = self.tip_shape()
            stored = Part.makeCompound(self.ref.Edges)
            for name in edges:
                edge = shape.getElement(name)
                span = edge.LastParameter - edge.FirstParameter
                for part in (0.25, 0.5, 0.75):
                    if stored.distToShape(Part.Vertex(edge.valueAt(edge.FirstParameter + part * span)))[0] > 1e-3:
                        return False
            return bool(edges)
        except Exception:
            return False

    def incomplete_fillets(self, err):
        """The fillets that leave an edge sharp where SOLIDWORKS' body has a round of their radius. `err` is
        what the finished part is off; a part this close to the file has none (every open would pay for the search)."""
        import time
        if not self.ref_vol or err < 1e-4 * self.ref_vol or not getattr(self, "signature_fillets", None):
            return []
        if any(row.get("kind") == "fillet" and row["status"] in ("failed", "not rebuilt") for row in self.log):
            return []             # the sharp edges can be that one's, and it is named already
        names, stop = [], time.monotonic() + 10.0
        for radius, name in self.signature_fillets.items():
            try:
                if name in self.made and fillet_signature(self.tip_shape(), self.ref, radius, deadline=stop):
                    names.append(name)
            except Exception:
                pass
        return names

    def _suppress_absent_round(self, f):
        """robotlink2 Fillet4: SOLIDWORKS lists the fillet, but its own body is sharp on every edge it can be on.
        The feature stays in the tree, suppressed, and the shape stays SOLIDWORKS'."""
        fillet = self.made.get(f["name"])
        if fillet is None or fillet is not self.body.Tip or fillet.TypeId != "PartDesign::Fillet":
            return
        fillet.Suppressed = True
        if self.recompute_ok(fillet):
            self.note(f["name"], "kept suppressed", kind="fillet",
                      reason="SOLIDWORKS' own body has no round on these edges")
        else:
            fillet.Suppressed = False
            self.recompute_ok(fillet)

    def cap_edge_groups(self, f, limit=8, most=60):
        """Edge-name loops of the flat faces square to a parent Pad/Pocket's sketch normal within reach of its
        sketch plane (its caps, and faces merged with them): one list per wire, sharp edges only."""
        shape = self.tip_shape()
        if shape is None:
            return []
        groups = []
        for pname in f.get("parents", []):
            o = self.made.get(pname)
            if o is None or o.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket"):
                continue
            try:
                prof = o.Profile[0] if isinstance(o.Profile, tuple) else o.Profile
                n = prof.Placement.Rotation.multVec(V(0, 0, 1))
                base = prof.Placement.Base
                reach = 2 * max(o.Length.Value, 1e-3) + 1e-6
            except Exception:
                continue
            for fc in shape.Faces:
                try:
                    if not isinstance(fc.Surface, Part.Plane):
                        continue
                    a = V(fc.Surface.Axis)
                    if abs(abs(a.dot(n)) - a.Length) > 1e-9 or abs((fc.Surface.Position - base).dot(n)) > reach:
                        continue
                    for w in fc.Wires:
                        names = []
                        for we in w.Edges:
                            adj = shape.ancestorsOfType(we, Part.Face)
                            if len(adj) != 2:
                                continue
                            for k, e in enumerate(shape.Edges, 1):
                                if e.isSame(we):
                                    names.append("Edge%d" % k)
                                    break
                        names = sorted(set(names), key=lambda x: int(x[4:]))
                        if names and len(names) <= most and names not in groups:
                            groups.append(names)
                except Exception:
                    continue
                if len(groups) >= limit:
                    break
        if len(groups) > 1:
            union = sorted({e for g in groups for e in g}, key=lambda x: int(x[4:]))
            if len(union) <= most:
                groups.append(union)
        return groups

    def _decoded_edges(self, f):
        """filletedges r1: the edges SOLIDWORKS' own references name (swfiles/fwedges.py), or None.
        On unless FilletDecodedEdges is off or FW_FILLET_DECODED_EDGES=0."""
        if not f.get("edge_paths"):    # r3: the reader adds edge_paths only when FilletDecodedEdges is on
            return None
        try:
            from . import fwedges
            if not fwedges.enabled():
                return None
            try:
                want = self.native_edge_count(f)
            except Exception:
                want = None
            doubtful, made, drafted = [], None, None
            if self.__dict__.get("_drafted_walls"):
                from . import named_faces
                drafted = lambda name: named_faces.drafted_walls(self, name)
            if os.environ.get("FW_NAMED_FACES") != "0" and self.tree.get("named_faces"):
                from . import named_faces
                made = lambda name: named_faces.find(self, name)
            got = fwedges.decode(self.tip_shape(), self.tree.get("source_path"), f["edge_paths"], want=want,
                                 names={tuple(name) for other in self.tree["features"] for path in other.get("edge_paths") or ()
                                        for name in path}, doubtful=doubtful, made=made, drafted=drafted)
            if doubtful:
                self.__dict__.setdefault("_named_partly", {})[f["name"]] = got, doubtful
                got = None
        except Exception as exc:
            self.note(f["name"], "decoded edges failed", kind=f.get("kind"), error=f"{type(exc).__name__}: {exc}")
            return None
        if got and drafted is not None:
            got = self._not_sharp(f, got)
        self.note(f["name"], "decoded edges", kind=f.get("kind"), references=len(f["edge_paths"]),
                  decoded=len(got) if got else 0, **({"partly": len(self._named_partly[f["name"]][0])} if doubtful else {}))
        return got

    def _not_sharp(self, f, names):
        """These edges without those that the stored solid still has: beside a Parting Line draft the references of a Fillet
        also name the parting edges, which SOLIDWORKS did not round (AX-103C Fillet1: 15 of 73)."""
        try:
            sharp, shape = Part.Compound(self.ref.Edges), self.tip_shape()
            left = []
            for name in names:
                edge = shape.getElement(name)
                points = [edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * part) for part in (.3, .5, .7)]
                if any(sharp.distToShape(Part.Vertex(point))[0] > 1e-3 for point in points):
                    left.append(name)
        except Exception as exc:
            self.note(f["name"], "sharp edges not told", kind="fillet", error=str(exc)[:120])
            return names
        if len(left) < len(names):
            self.note(f["name"], "edges that stay sharp", kind="fillet", edges=len(names) - len(left))
        return left or names

    def _fillet_edges_best(self, f, signature, loose=(), extra=(), deadline=None, first=None):
        """The rolling-ball test can miss edges (8020-angle Fillet1: 1 of 3; servo_micro_longrunner_sg90
        Fillet1: R0.5 corners). Candidate edge sets: the strict signature, the signature plus edges that
        pass at 2 of 5 points along them, each with the old distance guess added, and the guess alone.
        Each distinct set is trial-built and the one whose fillet best matches the stored solid is kept
        (earlier candidates win a tie)."""
        order = lambda name: int(name[4:])
        want = self.native_edge_count(f)
        guess = self.dressup_edges(f["radius"], "fillet") or []
        if guess:
            # an edge that the stored solid shows chamfered by a later Chamfer, or rounded at another
            # Fillet's radius, is not this fillet's (pin: Fillet7's R1 guess took the shaft end that
            # Chamfer1 1 x 45 bevels; hs-485hb: Fillet2's R1.25 guess took corners rounded at R0.75)
            claimed = self._other_dressup_edges(f)
            guess = [edge for edge in guess if edge not in claimed]
        signature = list(signature)
        wide = sorted(set(signature) | set(loose), key=order)
        sides = self._fillet_sides(wide, want) if want and len(signature) != want else []
        candidates = []
        for edges in (first or [], signature, wide, sorted(set(signature) | set(guess), key=order),
                      sorted(set(wide) | set(guess), key=order), guess, *sides, *extra):
            if edges and set(edges) not in [set(c) for c in candidates]:
                candidates.append(list(edges))
        if len(candidates) <= 1:
            return candidates[0] if candidates else []
        base = self.body.Tip
        self._refresh_stale()   # r126: the test run and the trials export / stand on base's shape
        try:
            if (os.environ.get("FW_STALE_TOUCH", "1") != "0" and base is not None
                    and not base.Shape.isNull() and not base.Shape.isValid()):
                # r131: base itself (or a feature under it) went stale for the first time
                import types as _types
                self._touch_invalid_chain(_types.SimpleNamespace(BaseFeature=base))
        except Exception:
            pass
        tiny = self._fillet_sets_tiny(f, base, candidates, want)
        if tiny is not None:
            return tiny
        hurry = self._fillet_hurry(f, base, candidates, want)
        if hurry is not None:
            return hurry
        best, best_err = candidates[0], float("inf")
        built = []
        import time
        skipped = 0
        shape = getattr(base, "Shape", None)
        timing = []   # r83: (edges, build s, score s) per trial, for the log (saddle Fillet1: about 117 s in 3 trials)
        safe = _fillet_sandbox(shape, f["radius"], candidates) if shape is not None else None
        if safe is not None and not all(safe):
            # r78: pin Fillet4 (15 edges, no samples): one candidate set crashed FreeCAD inside OCC's fillet, which
            # no Python try catches. Sets that failed or crashed in a separate freecadcmd are not built here.
            self.note(f["name"], "fillet sets left out", kind="fillet", reason="they failed or crashed in a test run",
                      left_out=sum(1 for ok in safe if not ok), of=len(candidates))
            candidates = [c for c, ok in zip(candidates, safe) if ok]
            if first and safe[0] is False and candidates and os.environ.get("FW_FILLET_DECODED_SUBSET", "1") != "0":
                # filletedges r4: OCCT can't round every decoded edge at once (PhoneStand Fillet1: 22 edges);
                # the edges it can round together, in SOLIDWORKS' order, lead the trials. Only next to other sets
                # that build: when none does, the later fallbacks stay as they were (hook Fillet2: the web corner)
                sub = _decoded_subset(shape, f["radius"], list(first))
                if sub and set(sub) not in [set(c) for c in candidates]:
                    self.note(f["name"], "decoded edges built in part", kind="fillet", edges=len(sub), of=len(first))
                    candidates.insert(0, sub)
            if not candidates:
                return []
            best = candidates[0]
        for edges in candidates:
            if best_err < float("inf") and self.over_budget():
                # r65 also stopped at the feature budget; r71: trial fillets are cheap next to the rolling-ball
                # passes and saddle Fillet1 lost its good edge set (27.9 % -> 43.5 %), so only the tree budget
                skipped += 1
                continue
            before = set(o.Name for o in self.doc.Objects)
            err = float("inf")
            t_build = t_score = 0.0
            t0 = time.monotonic()
            try:
                o = self.body.newObject("PartDesign::Fillet", "FilletTrial")
                o.Base = (base, edges)
                o.Radius = f["radius"]
                # r81: a trial is scored by volume only; Refine is for the fillet that is kept (saddle Fillet1:
                # three trials on the loft took about 185 s)
                o.Refine = os.environ.get("FW_SEARCH_REFINE") == "1"
                ok = self.recompute_ok(o) and o.Shape.isValid()
                t_build = time.monotonic() - t0
                if ok:
                    err = self._local_mismatch(o.Shape, shape, edges, f["radius"])
                    if err is None:
                        err = self.mismatch(o.Shape)
                t_score = time.monotonic() - t0 - t_build
            except Exception:
                pass
            self._drop_new(before, base)
            timing.append((len(edges), round(t_build, 1), round(t_score, 1)))
            built.append((edges, err))
            if err < best_err - max(1e-9, 1e-6 * self.ref_vol):
                best, best_err = edges, err
        if want and best_err < float("inf"):
            # SOLIDWORKS stores how many edges it rounded (2025: the reference vectors are decoded, their
            # model points are withheld). A small fillet changes the volume very little, so sets within
            # 0.01 % of the part's volume of the best are a tie, and the one nearest that count wins.
            tol = max(1e-9, 1e-4 * self.ref_vol)
            close = [(abs(len(e) - want), k, e) for k, (e, err) in enumerate(built) if err <= best_err + tol]
            pick = min(close)[2]
            if pick is not best:
                best = pick
        if self.__dict__.get("_local_used") and best_err < float("inf"):
            # r88: the local score picked the set; the whole shape must also measure (saddle on r85: Fillet1-3 kept
            # sets whose full boolean failed, "guessed edges made the shape worse", guessed_mismatch None). The sets
            # are checked in score order with the full boolean until one measures; none: the first, as before.
            order = sorted(range(len(built)), key=lambda k: (0 if built[k][0] is best else 1, built[k][1]))
            for k in order:
                edges_k, err_k = built[k]
                if err_k == float("inf"):
                    continue
                full = self._full_fillet_err(f, base, edges_k)
                if full < float("inf") and full <= err_k + max(1e-6, 1e-3 * self.ref_vol):
                    best = edges_k
                    break
                timing.append(("full check failed", len(edges_k), self.pct(full)))
        self._local_used = False
        if best_err < float("inf") and os.environ.get("FW_FILLET_GREEDY", "1") != "0":
            best = self._fillet_greedy(f, base, shape, best, sorted({e for c in candidates for e in c}, key=lambda n: int(n[4:])),
                                       deadline=deadline if self._fillet_reserve_on() else None)
        if best is not candidates[0] or want or skipped:
            self.note(f["name"], "edge choice", kind="fillet", signature_edges=len(signature),
                      loose_edges=len(set(loose) - set(signature)), guessed_edges=len(guess), chosen=len(best),
                      solidworks_edge_count=want, trials=timing,
                      **({"stopped_for_time": skipped} if skipped else {}))
        return best

    FILLET_GREEDY_SECONDS = float(os.environ.get("FW_FILLET_GREEDY_SECONDS", "60"))
    # g2-F18: with the neighbour edges PhoneStand needs about 75 s (12 rounds, 0.149 %); the part budget still caps it
    FILLET_GREEDY_WIDE_SECONDS = float(os.environ.get("FW_FILLET_GREEDY_SECONDS", "120"))

    FILLET_RESEED_SECONDS = float(os.environ.get("FW_FILLET_RESEED_SECONDS", "120"))

    def _fillet_sides(self, names, want):
        """The edges `names` in sets that one fillet often takes: those where the round adds material, those where
        it takes some away, and of each the faces that are rounded all around, with the edges that end there (a
        pocket's floor and its corners). Two fillets of one radius can share a pocket, and OpenCASCADE cannot
        round both at once (AX-149B: Fillet1 has the 16 inner edges of two pockets, Fillet4 their rims and the
        feet of the bosses beside them). Only sets of about the `want` edges SOLIDWORKS lists: a much smaller one
        sends the search that adds edges one by one off from a worse start (PhoneStand: 13 edges for 19)."""
        try:
            shape = self.tip_shape()
            edges = {name: shape.getElement(name) for name in names}
            inner = [name for name, edge in edges.items() if self.ref.isInside(
                edge.valueAt(0.5 * (edge.FirstParameter + edge.LastParameter)), 1e-4, False)]
            sets = []
            for side in (inner, [name for name in names if name not in inner]):
                index = {edges[name].hashCode(): name for name in side}
                loops = set()
                for face in shape.Faces:
                    around = [index.get(edge.hashCode()) for edge in face.Edges]
                    if len(around) > 1 and all(around):
                        loops.update(around)
                ends = [v.Point for name in loops for v in edges[name].Vertexes]
                sets += [[name for name in side if name in loops or any(
                    v.Point.isEqual(p, 1e-6) for v in edges[name].Vertexes for p in ends)], side]
            return [found for found in sets if found and abs(len(found) - want) <= max(1, want // 8)]
        except Exception:
            return []

    def _fillet_greedy(self, f, base, shape, best, pool, deadline=None):
        """g2-F14 (PhoneStand Fillet1, R2 on 24 edges): every larger candidate set failed or lost its full check,
        so one edge was kept (0.869 %). Edges of the candidate sets are added to the chosen set one at a time, the
        one that lowers the full mismatch most each round, while any does (OCCT on the stored solid: 8 edges,
        0.869 -> 0.140 %). Each step is a valid fillet that measures with the full boolean. FW_FILLET_GREEDY=0 off;
        FW_FILLET_GREEDY_SECONDS caps it (60).
        filletseed r1 (PhoneStand on 1103s: 13 of 24 edges, 0.149 %):
        - the edges are kept in the order they were measured in. OCCT's fillet depends on the edge order: the 19-edge
          set below builds in the order found and fails ("command not done") once sorted by name.
        - edges that could not be added one at a time (OCCT fails on cur + that edge) are often a loop or tangent
          chain that only goes in as a group, before the edges that block it. When the rounds stop, a second search
          starts from those edges together and keeps the better result (PhoneStand: 19 edges, 0.089 %; the 3 edges
          left out cannot join that set in any order). FW_FILLET_RESEED=0 off; FW_FILLET_RESEED_SECONDS (120) caps it."""
        import time
        wide_on = os.environ.get("FW_FILLET_GREEDY_WIDE", "1") != "0"
        stop = time.monotonic() + (self.FILLET_GREEDY_SECONDS if not wide_on else self.FILLET_GREEDY_WIDE_SECONDS)
        if deadline is not None:
            # pinreserve r1: the rounds end at the edge search's deadline too (pin Fillet7 on 1.1.4: 15 rounds of
            # 3-7 s each after the trials, and Chamfer1 and both holes ran out of time)
            stop = min(stop, deadline)
        keep_order = os.environ.get("FW_FILLET_RESEED", "1") != "0"
        cur = list(best)
        cur_err = self._full_fillet_err(f, base, cur)
        if cur_err == float("inf"):
            return best
        if wide_on and cur_err <= 1e-4 * self.ref_vol:
            return best   # g2-F18: already within 0.01 %: no rounds (each tries every candidate edge)
        cur, cur_err, added, failed = self._fillet_greedy_rounds(f, base, shape, cur, cur_err, pool, stop, wide_on,
                                                                 keep_order)
        how = None
        if keep_order and failed and cur_err > 1e-4 * self.ref_vol:
            stop2 = time.monotonic() + self.FILLET_RESEED_SECONDS
            if deadline is not None:
                stop2 = min(stop2, deadline)
            # only edges of the candidate sets (the rolling-ball / distance guesses), not bare neighbours
            lost = [e for e in pool if e in failed and e not in cur and self._edge_rounded_in_ref(shape, e, f["radius"])]
            seeds = []
            if lost:
                seeds.append(lost)
                for c in sorted(self._edge_groups(shape, lost), key=len, reverse=True):
                    if c not in seeds:
                        seeds.append(c)
            pool2 = list(pool) + [e for e in cur if e not in pool]
            tried = []
            for seed in seeds:
                if time.monotonic() >= stop2 or self.over_budget():
                    break
                seed_err = self._full_fillet_err(f, base, seed)
                if seed_err == float("inf"):
                    tried.append((len(seed), "fails"))
                    continue
                alt, alt_err, alt_added, _ = self._fillet_greedy_rounds(f, base, shape, seed, seed_err, pool2, stop2,
                                                                        wide_on, True)
                tried.append((len(seed), len(alt), self.pct(alt_err)))
                if alt_err < cur_err - max(1e-9, 1e-6 * self.ref_vol):
                    self.note(f["name"], "fillet search restarted", kind="fillet", seed=len(seed), edges=len(alt),
                              mismatch=self.pct(alt_err), before=self.pct(cur_err), before_edges=len(cur))
                    cur, cur_err, added, how = alt, alt_err, len(alt), "restart"
                    break
            if tried and how is None:
                self.note(f["name"], "fillet search restart kept the first set", kind="fillet", seeds=tried)
        if added:
            self.note(f["name"], "fillet edges added one by one", kind="fillet", added=added, edges=len(cur),
                      mismatch=self.pct(cur_err), **({"from": how} if how else {}))
            return cur
        return best

    def _edge_rounded_in_ref(self, shape, name, radius):
        """filletseed r1: the stored solid shows this base edge rounded: its middle is off the stored solid's
        boundary by more than a tenth of the radius (convex: outside; concave: inside the added material)."""
        try:
            e = shape.getElement(name)
            m = e.valueAt(e.FirstParameter + 0.5 * (e.LastParameter - e.FirstParameter))
            cached = getattr(self, "_ref_skin", None)   # review F1: keyed on the stored solid in use
            if cached is None or cached[0] is not self.ref:     # the solid itself, so a reused id cannot match
                cached = self._ref_skin = (self.ref, Part.Compound(self.ref.Faces))
            skin = cached[1]
            return skin.distToShape(Part.Vertex(m))[0] > 0.1 * radius
        except Exception:
            return True

    @staticmethod
    def _edge_groups(shape, names):
        """filletseed r1: names split into groups of edges joined end to end (shared vertex), in the given order."""
        out = []
        try:
            rest = list(names)
            ends = {n: [v.Point for v in shape.getElement(n).Vertexes] for n in names}
            while rest:
                grp = [rest.pop(0)]
                grew = True
                while grew:
                    grew = False
                    for n in list(rest):
                        if any((p - q).Length < 1e-6 for g in grp for p in ends[g] for q in ends[n]):
                            grp.append(n)
                            rest.remove(n)
                            grew = True
                out.append(grp)
        except Exception:
            return []
        return out

    def _fillet_greedy_rounds(self, f, base, shape, cur, cur_err, pool, stop, wide, keep_order):
        """The rounds of _fillet_greedy from cur. Returns (edges, err, added, failed): failed = the edges whose
        trial failed to build (or the sandbox left out) in the last round."""
        import time
        tol = max(1e-9, 1e-6 * self.ref_vol)
        added = 0
        failed = []
        cur = list(cur)
        while time.monotonic() < stop and not self.over_budget():
            step = None
            tries = [e for e in pool if e not in cur]
            if wide:
                tries += [e for e in self._fillet_neighbour_edges(shape, cur) if e not in cur and e not in tries]
            # r78's sandbox first: a set that crashes OCC's fillet in a separate freecadcmd is not built here
            safe = _fillet_sandbox(shape, f["radius"], [cur + [e] for e in tries]) if tries else []
            failed = []
            if safe is not None:
                failed = [e for e, ok in zip(tries, safe) if not ok]
                tries = [e for e, ok in zip(tries, safe) if ok]
            for e in tries:
                if time.monotonic() >= stop or self.over_budget():
                    break
                err = self._full_fillet_err(f, base, cur + [e])
                if err == float("inf"):
                    failed.append(e)
                elif err < cur_err - tol and (step is None or err < step[0]):
                    step = (err, e)
            if step is None:
                break
            cur_err, e = step
            cur = cur + [e] if keep_order else sorted(cur + [e], key=lambda n: int(n[4:]))
            added += 1
        return cur, cur_err, added, failed

    @staticmethod
    def _fillet_neighbour_edges(shape, chosen):
        """g2-F18: edges of the base that share a vertex with a chosen edge, as more greedy candidates
        (PhoneStand Fillet1: the candidate sets held 11 of the 24 edges SOLIDWORKS rounds; OCCT on the stored
        solid reaches 0.14 % from the neighbours). Names "EdgeN", in order."""
        out = []
        try:
            pts = []
            for name in chosen:
                pts += [v.Point for v in shape.getElement(name).Vertexes]
            for i, e in enumerate(shape.Edges):
                name = "Edge%d" % (i + 1)
                if name in chosen:
                    continue
                if any((v.Point - p).Length < 1e-6 for v in e.Vertexes for p in pts):
                    out.append(name)
        except Exception:
            return []
        return out

    FILLET_TINY = 0.5e-4      # share of the stored volume a set may change at most to skip the trials

    def _fillet_sets_tiny(self, f, base, candidates, want):
        """r96: when no candidate set can change the part by more than FILLET_TINY of the stored volume (a round
        of radius r on edges of length L removes or adds at most about 2 r^2 L, for corners down to ~35 deg),
        any two sets score within the 0.01 % tie the trials use, and the tie goes to the set nearest
        SOLIDWORKS' edge count, else the first. That set is taken without trial builds (saddle Fillet1: about
        110 s of trials and full checks for 0.009 %). The dress-up's own "made worse" guard still checks it.
        None: trials as before. FW_FILLET_TINY=0 turns it off."""
        if os.environ.get("FW_FILLET_TINY", "1") == "0" or getattr(self, "ref", None) is None:
            return None
        try:
            shape = base.Shape
            r = float(f["radius"])
            lim = self.FILLET_TINY * self.ref_vol
            for edges in candidates:
                length = sum(shape.getElement(name).Length for name in edges)
                if 2 * r * r * length > lim:
                    return None
        except Exception:
            return None
        pick = candidates[0]
        if want:
            pick = min(((abs(len(e) - want), k, e) for k, e in enumerate(candidates)))[2]
        self.note(f["name"], "edge choice", kind="fillet", chosen=len(pick), sets=len(candidates),
                  solidworks_edge_count=want, trials="none: every set changes the part under %.4g %%"
                  % (100 * self.FILLET_TINY))
        return pick

    FILLET_SEARCH_MIN = float(os.environ.get("FW_FILLET_SEARCH_MIN", "15"))   # r101: 45 -> 15 (pin Fillet4 at 19 s
    # a feature lost its trials and came out worse on r99)

    def _time_share(self, f):
        """r99: seconds left for this part over the solid features still to build (this one included); None
        when it cannot be told."""
        import time
        try:
            now = time.monotonic()
            t0 = self.__dict__.setdefault("_tree_t0", now)
            left = self.part_budget() - (now - t0)
            shared = _SHARED_DEADLINE[0]
            if shared is not None:
                left = min(left, shared - now)
            solids = [g.get("name") for g in self.tree["features"] if not g.get("suppressed")
                      and (g.get("kind") or ("sketch" if "sketch" in g else None)) not in ("sketch", "plane", None)
                      and g.get("type") not in ("RefPlane", "ProfileFeature")]
            if f.get("name") not in solids:
                return None
            return max(left, 0.0) / max(1, len(solids) - solids.index(f["name"]))
        except Exception:
            return None

    # pinreserve r1: seconds kept for each later solid feature (pin's holes took 22-25 s each on 1.1.4; 15 s left
    # the first hole 22 s short)
    FILLET_RESERVE_SECONDS = float(os.environ.get("FW_FILLET_RESERVE_SECONDS", "30"))

    def _fillet_reserve_on(self):
        env = os.environ.get("FW_FILLET_RESERVE")
        if env == "0" or self.FILLET_SEARCH_MIN <= 0:
            return False
        if env != "1":
            try:
                return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
                    "FilletSearchReserve", True)
            except Exception:
                pass
        return True

    def _fillet_reserve_deadline(self, f):
        """pinreserve r1: with enough time left (share >= FILLET_SEARCH_MIN) the rolling-ball passes and trials ran
        with no limit (r72), and could take every second the later features needed. pin on 1.1.4: once Extrude1
        got faster (coarse common), Fillet7 started at 144 s with a 24 s share, searched 102 s, and Chamfer1 and
        both holes ran out of time (5.80 % instead of 3.87 %). The search (and the greedy rounds after the trials) now stop
        in time to leave each later solid feature FILLET_RESERVE_SECONDS; nothing changes for a fillet with no later solid feature or with
        that much room. None: no limit. Switch Mod/FreeWorks/SolidWorksFiles FilletSearchReserve (default on);
        env FW_FILLET_RESERVE=0/1."""
        if not self._fillet_reserve_on():
            return None
        import time
        try:
            now = time.monotonic()
            t0 = self.__dict__.setdefault("_tree_t0", now)
            left = self.part_budget() - (now - t0)
            shared = _SHARED_DEADLINE[0]
            if shared is not None:
                left = min(left, shared - now)
            solids = [g.get("name") for g in self.tree["features"] if not g.get("suppressed")
                      and (g.get("kind") or ("sketch" if "sketch" in g else None)) not in ("sketch", "plane", None)
                      and g.get("type") not in ("RefPlane", "ProfileFeature")]
            if f.get("name") not in solids:
                return None
            after = len(solids) - solids.index(f["name"]) - 1
            if after <= 0 or left == float("inf"):
                return None
            room = max(left - after * self.FILLET_RESERVE_SECONDS, 2 * self.FILLET_SEARCH_MIN)
            if room >= left:
                return None
            self.note(f["name"], "edge search time-limited", kind="fillet", seconds=round(room),
                      why="%d later feature(s) keep %.0f s each" % (after, self.FILLET_RESERVE_SECONDS))
            return now + room
        except Exception:
            return None

    def _fillet_hurry(self, f, base, candidates, want):
        """r99: when this fillet's share of the time left is under FILLET_SEARCH_MIN seconds, the sets are not
        trial-built: the one nearest SOLIDWORKS' edge count (else the first) is taken, each tested alone in the
        sandbox until one builds (at most 3). Saddle on r96: Fillet1 took 125 s (sandbox 64 s, trials, full check)
        for 0.009 %, and Fillet2 and Fillet3 never started. FW_FILLET_SEARCH_MIN=0 turns it off."""
        if self.FILLET_SEARCH_MIN <= 0:
            return None
        share = self._time_share(f)
        if share is None or share >= self.FILLET_SEARCH_MIN:
            return None
        order = sorted(range(len(candidates)), key=lambda k: (abs(len(candidates[k]) - want) if want else 0, k))
        shape = getattr(base, "Shape", None)
        tried = 0
        for k in order[:3]:
            tried += 1
            safe = _fillet_sandbox(shape, f["radius"], [candidates[k]], single=True) if shape is not None else None
            if safe is None or all(safe):
                self.note(f["name"], "edge choice", kind="fillet", chosen=len(candidates[k]), sets=len(candidates),
                          solidworks_edge_count=want, sandbox_tested=tried,
                          trials="none: %.0f s left per solid feature" % share)
                return candidates[k]
        # r106: none of them builds alone: no edges (base plate "smooth contour fillet": all 3 sets failed in the
        # test run on r79; on r101 an untested set built 1 of 4 edges and the Shell after it broke, 51.6 -> 167.5 %)
        self.note(f["name"], "edge choice", kind="fillet", chosen=0, sets=len(candidates), sandbox_tested=tried,
                  trials="none: %.0f s left per solid feature; every tested set failed" % share)
        return []

    def _full_fillet_err(self, f, base, edges):
        """r88: the full mismatch of a trial fillet of base's edges (built, measured, taken out)."""
        before = set(o.Name for o in self.doc.Objects)
        err = float("inf")
        try:
            o = self.body.newObject("PartDesign::Fillet", "FilletTrial")
            o.Base = (base, edges)
            o.Radius = f["radius"]
            # r96: scored by volume only, as the trials are (Refine only merges faces); the kept one gets it
            o.Refine = os.environ.get("FW_SEARCH_REFINE") == "1"
            if self.recompute_ok(o) and o.Shape.isValid() and _fillet_sane(o.Shape, base.Shape, f["radius"]):
                err = self.mismatch(o.Shape)
        except Exception:
            pass
        self._drop_new(before, base)
        return err

    def _local_mismatch(self, new, base, edges, radius):
        """r85: mismatch of a trial fillet of base's edges, measured near those edges only. Outside a box round
        the edges (grown by 2 radii) new and base are the same solid, so
        common(new) = common(base) - common(base in box) + common(new in box), and the two box booleans with the
        stored solid cut to the box are small (pin Fillet4: 8 trials, the build 0.1 s, the full boolean 9-13 s
        each). None (use the full boolean) when it cannot be measured; FW_LOCAL_SCORE=0 turns it off."""
        if os.environ.get("FW_LOCAL_SCORE", "1") == "0" or base is None or self.ref is None:
            return None
        try:
            boxes = [base.getElement(name).BoundBox for name in edges]
            grow = 2 * radius + max(1e-3, 1e-6 * self.scale)
            lo = [min(getattr(b, k) for b in boxes) - grow for k in ("XMin", "YMin", "ZMin")]
            hi = [max(getattr(b, k) for b in boxes) + grow for k in ("XMax", "YMax", "ZMax")]
            box = Part.makeBox(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2], V(lo[0], lo[1], lo[2]))
            ref_in = self.ref.common(box)
            held = self.__dict__.get("_local_base")
            if held is not None and held[0] is base:
                base_common = held[1]
            else:
                base_common = self._common(base)
                self._local_base = (base, base_common)
            c_base, c_new = self._boxed_commons(base.common(box), new.common(box), ref_in)
            common = base_common - c_base + c_new
            least = min(abs(new.Volume), self.ref_vol)
            if common < -1e-6 * max(1.0, self.ref_vol) or common > least + 5e-3 * max(1.0, self.ref_vol):
                return None
            common = min(max(common, 0.0), least)
            err = abs(new.Volume) + self.ref_vol - 2 * common
            self._local_used = True
            return max(err, 0.0)
        except Exception:
            return None

    def _boxed_commons(self, base, new, ref):
        """The common volumes with ref of two solids that differ at a few edges only: by OCC, or along lines when it
        is not asked first (one such call took it more than two minutes, Part1_sldprt Fillet1)."""
        if self._lines_first():
            from . import overlap
            held = []
            found = [overlap.common(shape, ref, held) for shape in (base, new)]
            if None not in found:
                return found
        return self._occ_common(base, ref), self._occ_common(new, ref)

    def native_edge_count(self, f):
        """How many edges SOLIDWORKS rounded, when the reader decoded the edge references but withheld their
        points (it says so in its errors: "8 native edge reference vector(s) decoded; ..."). None if unknown."""
        n = f.get("native_edge_count")
        if isinstance(n, int) and n > 0:
            return n
        for e in self.tree.get("errors") or ():
            try:
                if e.get("where") != f["name"]:
                    continue
                m = re.match(r"\s*(\d+) native edge reference vector", str(e.get("error", "")))
            except Exception:
                continue
            if m and int(m.group(1)) > 0:
                return int(m.group(1))
        return None

    def _other_dressup_edges(self, f):
        """Edges of the current shape that the stored solid shows cut by a later Chamfer, or rounded
        at the radius of another Fillet of the tree (chamfer_signature, fillet_signature)."""
        features = self.tree["features"]
        try:
            index = next(i for i, g in enumerate(features) if g is f)
        except StopIteration:
            return set()
        out = set()
        radii = {g["radius"] for g in features if g.get("type") == "Fillet" and g is not f
                 and not g.get("suppressed") and g.get("radius") and abs(g["radius"] - f["radius"]) > 1e-6}
        for radius in sorted(radii):
            try:
                out |= set(self.fillet_signature_edges(radius))
            except Exception:
                continue
        for g in features[index + 1:]:
            if g.get("type") != "Chamfer" or g.get("suppressed") or not g.get("distance"):
                continue
            d2 = g["distance"] * math.tan(g["angle"]) if g.get("angle") else g.get("distance2")
            try:
                out |= set(self.chamfer_signature_edges(g["distance"], d2))
            except Exception:
                continue
        return out

    def fillet_signature_edges(self, radius, samples=(0.2, 0.5, 0.8), deadline=None):
        """Edges of the current shape that a fillet of this radius rounded in the stored solid
        (see fillet_signature)."""
        return fillet_signature(self.tip_shape(), self.ref, radius, samples, deadline=deadline)

    def _edge_search_deadline(self):
        """r65: the fillet edge search (rolling-ball tests, then trial fillets) shares one feature budget.
        saddle.sldprt Fillet1 spent 220 s on the loft's curved faces and Fillet2/3 then ran out of time."""
        import time
        return time.monotonic() + self.feature_budget()

    def chamfer_signature_edges(self, d1, d2=None, samples=(0.2, 0.5, 0.8)):
        """Edges of the current shape that a chamfer with these legs cut in the stored solid
        (see chamfer_signature)."""
        return chamfer_signature(self.tip_shape(), self.ref, d1, d2, samples)

    def a_chamfer(self, f):
        if self.dressup_on_unbuilt(f, "chamfer"):
            return
        if f.get("native_shaft_dressup"):
            return self.a_shaft_dressup(f)
        if f.get("native_split_chamfer"):
            from .planar_split import chamfer_edge

            split = self.made[f["parents"][0]]
            if split != self.body.Tip:
                raise ValueError("The native chamfer requires the original Split results")
            edges = [chamfer_edge(split.Shape, self.ref, f["distance"])]
        elif "end_cap_owner" in f:
            edges = [self.circular_pad_end_face(f["end_cap_owner"])]
        else:
            edges = self.edges_matching(f.get("edges", []))
            guessed = not edges
            if not edges:
                edges = self._decoded_edges(f) or []
            if not edges and f.get("distance"):
                d2 = f["distance"] * math.tan(f["angle"]) if f.get("angle") else f.get("distance2")
                edges = self.chamfer_signature_edges(f["distance"], d2)
                if not edges:
                    # r54: edges chamfered over part of their length (Run B "edges not found": knee, table)
                    edges = chamfer_signature(self.tip_shape(), self.ref, f["distance"], d2,
                                              (0.1, 0.3, 0.5, 0.7, 0.9), min_hits=2)
                if not edges and os.environ.get("FW_CHAMFER_DENSE_SAMPLES") != "0":
                    # F10 (group2): an edge chamfered over a fifth of its length (con-rod Chamfer1/2: the bar's
                    # 14.6 mm corner edges, of which a later Combine common keeps only 3.175 mm at each end)
                    # meets one of the five samples: twenty samples, two hits
                    edges = chamfer_signature(self.tip_shape(), self.ref, f["distance"], d2,
                                              tuple((k + 0.5) / 20 for k in range(20)), min_hits=2)
            if not edges:
                edges = self.dressup_edges(f.get("distance", 1.0), "chamfer")

        def setup(o):
            o.Size = f.get("distance", 1.0)
            if f.get("angle") and abs(math.degrees(f["angle"]) - 45.0) < 1e-6:
                # r57: distance x 45 degrees is an equal-distance chamfer; OpenCascade's equal-distance
                # chamfer is the simpler (sturdier) build of the same shape (hook Chamfer3 0.0625 in x 45)
                o.ChamferType = "Equal distance"
            elif f.get("angle"):
                o.ChamferType = "Distance and Angle"
                o.Angle = math.degrees(f["angle"])
        self._api_dressup(f, "PartDesign::Chamfer", edges, setup, guessed=locals().get("guessed", False))
        if f["name"] not in self.made and locals().get("guessed") and _syr_switch("FW_CHAMFER_GUESS_PICK",
                                                                                 "ChamferGuessPick"):
            self.chamfer_guess_pick(f, edges, setup)
        if self.chamfer_angle_tries(f):
            self.chamfer_angle_retry(f)
        if _chamfer_per_edge_flip():
            self.chamfer_split_flip(f)
        if not f.get("angle") and not f.get("distance2") and "end_cap_owner" not in f:
            self.chamfer_refit(f)
        if "end_cap_owner" in f and f["name"] in self.made:
            self.log[-1]["native_end_cap"] = True


    CHAMFER_PICK_MAX = 40

    def _new_faces_on_stored(self, shape, base_shape):
        """chamferpick: the faces a trial dress-up made (not on the base's surface) and the share of points sampled
        on them that lie on the stored solid's surface. (faces, share); share 0.0 when nothing was sampled."""
        tol = max(1e-4, 1e-7 * float(getattr(self, "scale", 1.0) or 1.0))
        def samples(face):
            u0, u1, v0, v1 = face.ParameterRange
            out = []
            for a in (0.2, 0.5, 0.8):
                for b in (0.2, 0.5, 0.8):
                    try:
                        pt = face.valueAt(u0 + a * (u1 - u0), v0 + b * (v1 - v0))
                        if face.isInside(pt, tol, True):
                            out.append(pt)
                    except Exception:
                        pass
            return out
        new = []
        for face in shape.Faces:
            # a face the trial made: its points lie off the base's surface (a trimmed neighbour keeps them on it)
            pts = samples(face)
            try:
                off = sum(1 for pt in pts if base_shape.distToShape(Part.Vertex(pt))[0] > 10 * tol)
            except Exception:
                continue
            if pts and off * 2 > len(pts):
                new.append((face, pts))
        hits = total = 0
        for face, pts in new:
            for pt in pts:
                total += 1
                try:
                    if self.ref.distToShape(Part.Vertex(pt))[0] <= 10 * tol:
                        hits += 1
                except Exception:
                    pass
        return [x[0] for x in new], (hits / float(total) if total else 0.0)

    def chamfer_guess_pick(self, f, edges, setup):
        """ChamferGuessPick (Mod/FreeWorks/SolidWorksFiles, env FW_CHAMFER_GUESS_PICK, on): a chamfer with no
        SOLIDWORKS edge points whose guessed edges together made the shape worse is tried one edge at a time. An
        edge is kept when its chamfer alone brings the shape closer AND the face it makes lies on the stored solid's
        surface (saddle Chamfer1: 20 guessed edges, 0.202 -> 0.214 %; the two slab-top edges alone make the
        stored chamfer faces; edges whose cut-away corner a later cut removes anyway make no stored face and are
        left sharp). The flip setting most kept edges want is built; kept only when the whole shape matches better."""
        if self.ref is None or not edges or len(edges) > self.CHAMFER_PICK_MAX:
            return
        base = self.body.Tip
        if base is None:
            return
        before_objects = set(o.Name for o in self.doc.Objects)
        base_shape = base.Shape
        err0 = self.mismatch(self.tip_shape())
        # a distance-and-angle chamfer is tried with both flips (at 45 degrees on a square corner they give the
        # equal-distance shape too); the edges may want different flips (chamfer_split_flip sorts them after)
        ways = [False, True] if f.get("angle") else [None]

        def shape_way(o, way):
            setup(o)
            if way is not None:
                o.ChamferType = "Distance and Angle"
                o.Angle = math.degrees(f["angle"])
                o.FlipDirection = way
        kept = {}
        o = None
        try:
            o = self.body.newObject("PartDesign::Chamfer", "Feature")
            o.Label = f["name"]
            for e in edges:
                if self.over_budget():
                    break
                for way in ways:
                    o.Base = (base, [e])
                    shape_way(o, way)
                    if not (self.recompute_ok(o) and o.Shape.isValid()):
                        continue
                    _faces, share = self._new_faces_on_stored(o.Shape, base_shape)
                    if os.environ.get("FW_CHAMFER_PICK_TRACE"):
                        sys.stderr.write("[chpick] %s %s faces %d share %.2f areas %s\n" % (
                            e, way, len(_faces), share, [round(x.Area, 1) for x in _faces][:6]))
                    if share < 0.5:
                        continue
                    err = self.mismatch(o.Shape)
                    if err < err0 - 1e-7 * self.ref_vol:
                        kept.setdefault(way, []).append((e, err))
        except Exception as exc:
            self.note(f["name"], "chamfer edge pick failed", error=str(exc)[:200])
            kept = {}
        if o is not None:
            self._remove(o)
        self.body.Tip = base
        if not kept:
            self.note(f["name"], "chamfer edge pick", picked=0, of=len(edges))
            return
        # each edge's best way; edges that help a quarter as much as the best edge, or more; the way with the
        # most gain over them is built (saddle: the slab-top and base edges, -0.012 / -0.010 % each, flipped)
        best = {}
        for w, rows in kept.items():
            for e, err in rows:
                if e not in best or err < best[e][1]:
                    best[e] = (w, err)
        top = max(err0 - err for _w, err in best.values())
        chosen = [e for e in edges if e in best and err0 - best[e][1] >= 0.25 * top]
        gain = {}
        for e in chosen:
            gain[best[e][0]] = gain.get(best[e][0], 0.0) + err0 - best[e][1]
        way = max(gain, key=gain.get)
        picked = chosen
        o = self.body.newObject("PartDesign::Chamfer", "Feature")
        o.Label = f["name"]
        o.Base = (base, picked)
        shape_way(o, way)
        o.Refine = True
        ok = self.recompute_ok(o) and o.Shape.isValid()
        err = self.mismatch(o.Shape) if ok else float("inf")
        if not ok or err >= err0 - 1e-6 * self.ref_vol:
            self._drop_new(before_objects, base)
            self.note(f["name"], "chamfer edge pick", picked=len(picked), of=len(edges), kept=False,
                      before=self.pct(err0), with_them=self.pct(err) if err < float("inf") else None)
            return
        self.body.Tip = o
        self.made[f["name"]] = o
        self.note(f["name"], "rebuilt", kind="chamfer", edges=len(picked), guessed_of=len(edges),
                  picked_by="face on the stored solid", flip=way, mismatch=self.pct(err), before=self.pct(err0))

    @staticmethod
    def chamfer_angle_tries(f):
        """F6: the (FlipDirection) settings of "Distance and Angle" to try after a distance x 45 degrees chamfer
        was built as "Equal distance": the two are the same shape only on a square corner (knee, table: 45
        degree dovetail corners, 2.54 along the slanted face and 45 degrees from it, a vertical face in
        SOLIDWORKS). FW_CHAMFER_ANGLE_TRY=0: none."""
        if os.environ.get("FW_CHAMFER_ANGLE_TRY") == "0" or "end_cap_owner" in f:
            return ()
        if not f.get("angle") or abs(math.degrees(f["angle"]) - 45.0) >= 1e-6:
            return ()
        return (False, True)

    def chamfer_angle_retry(self, f):
        o = self.made.get(f["name"])
        if o is None or getattr(o, "TypeId", "") != "PartDesign::Chamfer" or self.ref is None:
            return
        if getattr(o, "ChamferType", "") != "Equal distance" or "FlipDirection" not in o.PropertiesList:
            return
        best = (self.mismatch(o.Shape), None)
        tried = []
        for flip in self.chamfer_angle_tries(f):
            try:
                o.ChamferType = "Distance and Angle"
                o.Angle = 45.0
                o.FlipDirection = flip
                if not (self.recompute_ok(o) and o.Shape.isValid()):
                    tried.append((flip, None))
                    continue
                err = self.mismatch(o.Shape)
            except Exception:
                tried.append((flip, None))
                continue
            tried.append((flip, self.pct(err)))
            if err < best[0] - 1e-7 * self.ref_vol:
                best = (err, flip)
        if best[1] is None:
            o.ChamferType = "Equal distance"
            o.FlipDirection = False
        else:
            o.ChamferType = "Distance and Angle"
            o.Angle = 45.0
            o.FlipDirection = best[1]
        self.recompute_ok(o)
        if best[1] is not None:
            self.note(f["name"], "chamfer built as distance and angle", flip=best[1], mismatch=self.pct(best[0]),
                      tried=tried)

    def chamfer_split_flip(self, f):
        """ChamferPerEdgeFlip: each edge of a "Distance and Angle" chamfer is tried alone with both flips; when
        the edges want different flips, the chamfer keeps the edges of one flip and a second chamfer on top of
        it takes the others. Kept only when the solid matches better; otherwise the chamfer is put back."""
        o = self.made.get(f["name"])
        if (o is None or getattr(o, "TypeId", "") != "PartDesign::Chamfer" or o != self.body.Tip
                or self.ref is None or getattr(o, "ChamferType", "") != "Distance and Angle"
                or "FlipDirection" not in o.PropertiesList):
            return
        base, edges = o.Base[0], list(o.Base[1])
        if len(edges) < 2:
            return
        flip0 = bool(o.FlipDirection)
        best = self.mismatch(o.Shape)
        if best <= 1e-6 * self.ref_vol:
            return
        want = {}
        try:
            for e in edges:
                errs = []
                for flip in (False, True):
                    o.Base = (base, [e])
                    o.FlipDirection = flip
                    ok = self.recompute_ok(o) and o.Shape.isValid()
                    errs.append(self.mismatch(o.Shape) if ok else float("inf"))
                if min(errs) == float("inf") or abs(errs[0] - errs[1]) <= 1e-7 * self.ref_vol:
                    want[e] = flip0
                else:
                    want[e] = errs[1] < errs[0]
        except Exception:
            want = {}
        first = [e for e in edges if want.get(e, flip0) == flip0]
        second = [e for e in edges if want.get(e, flip0) != flip0]

        def put_back():
            o.Base = (base, edges)
            o.FlipDirection = flip0
            self.recompute_ok(o)
        if not first or not second:
            put_back()
            return
        c = None
        try:
            o.Base = (base, first)
            o.FlipDirection = flip0
            if not (self.recompute_ok(o) and o.Shape.isValid()):
                raise ValueError("first chamfer failed")
            names = []
            for e in second:
                ed = base.Shape.getElement(e)
                ends = [v.Point for v in ed.Vertexes]
                for k, oe in enumerate(o.Shape.Edges):
                    pts = [v.Point for v in oe.Vertexes]
                    if (len(pts) == len(ends) and abs(oe.Length - ed.Length) < 1e-6
                            and all(min((p - q).Length for q in pts) < 1e-6 for p in ends)):
                        names.append("Edge%d" % (k + 1))
                        break
            if len(names) != len(second):
                raise ValueError("edges of the second chamfer not found")
            c = self.body.newObject("PartDesign::Chamfer", "Feature")
            # chamferflip r2 (N1): its own label, so the tree does not show two "Chamfer1". The SLDPRT save
            # writers take the SOLIDWORKS name from the label ("Chamfer\d+$"): this half is refused by name, and
            # an edit of the first half alone is refused by the shape check (the file's Chamfer1 has both edges).
            # Size and Angle follow the first half, as the file's one feature does.
            c.Label = "%s (other flip)" % f["name"]
            c.Base = (o, names)
            c.ChamferType = "Distance and Angle"
            c.Size = o.Size
            c.Angle = o.Angle
            try:
                c.setExpression("Size", "%s.Size" % o.Name)
                c.setExpression("Angle", "%s.Angle" % o.Name)
            except Exception:
                pass
            c.Refine = getattr(o, "Refine", False)
            # the second chamfer's faces come in its own order on the new solid: both flips are tried
            err, flip2 = float("inf"), None
            for flip in (not flip0, flip0):
                c.FlipDirection = flip
                if self.recompute_ok(c) and c.Shape.isValid():
                    e2 = self.mismatch(c.Shape)
                    if e2 < err - 1e-7 * self.ref_vol:
                        err, flip2 = e2, flip
            if flip2 is None or err >= best - 1e-7 * self.ref_vol:
                raise ValueError("no better")
            c.FlipDirection = flip2
            self.recompute_ok(c)
        except Exception:
            if c is not None:
                self._remove(c)
            put_back()
            return
        self.made[f["name"]] = c
        self.note(f["name"], "chamfer split by flip direction", edges=len(first), edges2=len(second),
                  mismatch=self.pct(err))

    def chamfer_refit(self, f):
        """An equal-distance chamfer whose second size was not read: the stored solid's cone faces give the
        chamfer's slope (food_processor drive shaft: 0.85 mm across, 3 mm along the shaft, built as 0.85 x 0.85).
        The equal chamfer is tried first and wins a tie; two-distance chamfers with each cone's slope, both ways
        round, compete with it."""
        o = self.made.get(f["name"])
        if o is None or o.TypeId != "PartDesign::Chamfer" or o != self.body.Tip or self.ref is None:
            return
        base, edges = o.Base[0], list(o.Base[1])
        d = o.Size.Value
        try:
            if self.mismatch(o.Shape) <= 1e-6 * self.ref_vol:
                return
            near = [base.Shape.getElement(e) for e in edges]
            # only cones of the stored solid next to the chamfered edges (a chamfer there, not elsewhere)
            slopes = sorted({round(abs(fc.Surface.SemiAngle), 6) for fc in self.ref.Faces
                             if isinstance(fc.Surface, Part.Cone)
                             and 0.02 < abs(fc.Surface.SemiAngle) < math.pi / 2 - 0.02
                             and abs(abs(fc.Surface.SemiAngle) - math.pi / 4) > 1e-4
                             and any(fc.distToShape(e)[0] < 1.5 * d for e in near)})[:4]
        except Exception:
            return
        if not slopes:
            return
        self._remove(o)
        self.made.pop(f["name"], None)
        variants = [None] + [(d, d2, flip) for a in slopes for d2 in (d / math.tan(a), d * math.tan(a))
                             for flip in (False, True)]

        def make(var):
            c = self.body.newObject("PartDesign::Chamfer", "Feature")
            c.Label = f["name"]
            c.Base = (base, edges)
            c.Size = d
            if var is not None:
                c.ChamferType = "Two distances"
                c.Size2 = var[1]
                c.FlipDirection = var[2]
            c.Refine = True
            return c
        obj, err, var = self.try_variants(f["name"], make, variants)
        if obj is None:
            return
        self.made[f["name"]] = obj
        if var is not None:
            self.note(f["name"], "chamfer slope from the stored solid", size=round(d, 6), size2=round(var[1], 6),
                      flip=var[2], mismatch=self.pct(err))

    def circular_pad_end_face(self, name):
        pad = self.made[name]
        if (pad != self.body.Tip or pad.TypeId != "PartDesign::Pad" or pad.Type != "Length"
                or getattr(pad, "SideType", "One side") != "One side" or pad.Midplane
                or pad.UseCustomVector or abs(pad.TaperAngle.Value) > 1e-7):
            raise ValueError("The native chamfer requires the end face of a circular blind Pad")
        sketch = pad.Profile[0]
        edge, = self.profile_edges(sketch)
        circle = edge.Curve
        if not isinstance(circle, Part.Circle) or not edge.isClosed():
            raise ValueError("The native chamfer's boss no longer has its circular profile")
        axis = sketch.Placement.Rotation.multVec(V(0, 0, -1 if pad.Reversed else 1))
        centre = sketch.Placement.multVec(circle.Center) + axis * pad.Length.Value
        faces = []
        for index, face in enumerate(pad.Shape.Faces, 1):
            if (not isinstance(face.Surface, Part.Plane) or len(face.Edges) != 1
                    or (face.CenterOfMass - centre).Length > 1e-5):
                continue
            rim = face.Edges[0].Curve
            if isinstance(rim, Part.Circle) and abs(rim.Radius - circle.Radius) <= 1e-6:
                faces.append(f"Face{index}")
        face, = faces
        return face

    def a_shaft_dressup(self, f):
        from .shaft_dressup import ShaftDressup

        shaft = self.made["Base-Extrude"]
        collar = self.made["Boss-Extrude1"]
        previous = self.body.Tip
        obj = self.body.newObject("PartDesign::FeaturePython", "ShaftDressup")
        obj.Label = f["name"]
        obj.BaseFeature = previous
        ShaftDressup(obj, f, shaft, collar, self.made.get("Fillet1"))
        if not self.recompute_ok(obj) or not obj.Shape.isValid():
            self._remove(obj)
            raise ValueError("The source-owned shaft edge operation failed to rebuild")
        previous.Visibility = False
        self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt", kind=f["kind"], native_edge=True)

    @staticmethod
    def ring_geometry(shape, e):
        """A circular edge where a cylinder of the same radius meets a plane square to its axis:
        (centre, axis towards the cylinder face, radius, radial side of the plane face)."""
        cv = _curve(e)
        if not isinstance(cv, Part.Circle):
            return None
        faces = [fc for fc in shape.Faces if any(e.isSame(x) for x in fc.Edges)]
        cyl = [fc for fc in faces if isinstance(fc.Surface, Part.Cylinder)]
        pl = [fc for fc in faces if isinstance(fc.Surface, Part.Plane)]
        if len(cyl) != 1 or len(pl) != 1:
            return None
        c, n, rad = cv.Center, V(cv.Axis), cv.Radius
        n.normalize()
        if abs(abs(V(cyl[0].Surface.Axis).normalize().dot(n)) - 1) > 1e-6 or abs(cyl[0].Surface.Radius - rad) > 1e-6:
            return None
        h = (cyl[0].CenterOfMass - c).dot(n)
        if abs(h) < 1e-9:
            return None
        ax = n * (1.0 if h > 0 else -1.0)
        u = ax.cross(V(1, 0, 0)) if abs(ax.x) < 0.9 else ax.cross(V(0, 1, 0))
        u.normalize()
        d = min(rad * 0.25, 0.05)
        out_ = pl[0].distToShape(Part.Vertex(c + u * (rad + d)))[0]
        in_ = pl[0].distToShape(Part.Vertex(c + u * (rad - d)))[0]
        if abs(out_ - in_) < 1e-9:
            return None
        side = 1.0 if out_ < in_ else -1.0     # the plane face lies outside or inside the ring
        return (c, ax, rad, side)

    @staticmethod
    def line_geometry(shape, e, r):
        """r129: a straight edge between two planar faces: (start, direction, length, tangent point 1, arc middle,
        tangent point 2, concave) of its fillet of radius r, in the plane square to the edge at its start. None for
        any other edge."""
        cv = _curve(e)
        if not isinstance(cv, Part.Line) or r <= 0:
            return None
        faces = [fc for fc in shape.Faces if any(e.isSame(x) for x in fc.Edges)]
        if len(faces) != 2 or not all(isinstance(fc.Surface, Part.Plane) for fc in faces):
            return None
        p0, p1 = e.Vertexes[0].Point, e.Vertexes[-1].Point
        d = p1 - p0
        length = d.Length
        if length < 1e-6:
            return None
        d = d * (1.0 / length)
        m = p0 + d * (0.5 * length)
        ns = []
        for fc in faces:
            u, v = fc.Surface.parameter(m)
            n = V(fc.normalAt(u, v))
            n.normalize()
            if abs(n.dot(d)) > 1e-6:
                return None
            ns.append(n)
        n1, n2 = ns
        if abs(abs(n1.dot(n2)) - 1) < 1e-6:
            return None
        # concave (inside corner): just outside wall 1 and inside wall 2 is material; at a convex edge it is air
        eps = min(1e-3, 0.01 * r)
        try:
            concave = shape.isInside(m + (n1 - n2) * eps, 1e-9, True)
        except Exception:
            return None
        # the rolling ball's centre: r from both walls, in the air (+ outward normals) at an inside corner, in the
        # material (- outward normals) at an outside edge
        sgn = 1.0 if concave else -1.0
        # centre c = p0 + a n1 + b n2 with (c - p0).n1 = sgn r, (c - p0).n2 = sgn r
        k = n1.dot(n2)
        a = sgn * r * (1 - k) / (1 - k * k)
        c = p0 + n1 * a + n2 * a
        t1 = c - n1 * (sgn * r)
        t2 = c - n2 * (sgn * r)
        w = p0 - c
        if w.Length < 1e-9:
            return None
        w.normalize()
        mid = c + w * r
        return (p0, d, length, t1, mid, t2, concave)

    @staticmethod
    def _past_the_end(shape, end, way, section):
        """How far an outside corner goes on past the end of its edge, way being the direction there: where a slanted flat
        face ends it, the walls beside the edge are longer than the edge (AX-122A Fillet4: a wedge was left at both ends).
        section: the corners of what is cut, seen from the edge. 0 when it ends square, or on another kind of face."""
        vertex, reach = Part.Vertex(end), []
        for face in shape.Faces:
            if isinstance(face.Surface, Part.Plane) and face.distToShape(vertex)[0] < 1e-6:
                normal = V(face.normalAt(0, 0))
                if normal.dot(way) > 0.05:
                    reach.append(max(-point.dot(normal) / normal.dot(way) for point in section))
        return reach[0] + 0.01 if len(reach) == 1 and reach[0] > 1e-6 else 0.0

    def line_fillet(self, f, w):
        """r129: the fillet of a straight edge OpenCASCADE rolls into an invalid solid (hook Fillet2 Edge24: the
        R12.7 inside corner that ends on Cut-Extrude4's floor; OCC made the next wall's face unorientable),
        made as what it is: the web between the two walls and the ball's arc, padded along the edge (inside
        corner) or pocketed (outside edge). Kept only when the shape is valid and closer to SOLIDWORKS'.
        FW_LINE_FILLET=0 off."""
        p0, d, length, t1, mid, t2, concave = w
        if not concave and os.environ.get("FW_LINE_FILLET_PAST") != "0" and self.tip_shape() is not None:
            front, back = (self._past_the_end(self.tip_shape(), p0 + d * at, d * way, (t1 - p0, mid - p0, t2 - p0))
                           for at, way in ((0.0, -1.0), (length, 1.0)))
            if front or back:       # the edge's own length after it, where the longer piece can't be made (PhoneStand)
                made = self._line_piece(f, (p0 - d * front, d, length + front + back,
                                            *(point - d * front for point in (t1, mid, t2)), concave))
                if made is not None:
                    return made
        return self._line_piece(f, w)

    def _line_piece(self, f, w):
        """The web or the pocket of line_fillet, kept or taken back."""
        p0, d, length, t1, mid, t2, concave = w
        tip = self.tip_shape()
        if tip is None:
            return None
        err0 = self.mismatch(tip)
        before = set(o.Name for o in self.doc.Objects)
        base_tip = self.body.Tip
        x = t1 - p0
        x = x - d * x.dot(d)
        if x.Length < 1e-9:
            return None
        x.normalize()
        pl = App.Placement(p0, App.Rotation(x, d.cross(x), d, "ZXY"))
        inv = pl.inverse()
        q0, q1, qm, q2 = (inv.multVec(p) for p in (p0, t1, mid, t2))
        q0, q1, qm, q2 = (V(p.x, p.y, 0) for p in (q0, q1, qm, q2))
        o = None
        try:
            sk = self.body.newObject("Sketcher::SketchObject", "Sketch")
            sk.Label = f["name"] + " corner"
            sk.MapMode = "Deactivated"
            sk.Placement = pl
            sk.addGeometry(Part.LineSegment(q0, q1))
            sk.addGeometry(Part.ArcOfCircle(q1, qm, q2))
            sk.addGeometry(Part.LineSegment(q2, q0))
            sk.Visibility = False
            o = self.body.newObject("PartDesign::Pad" if concave else "PartDesign::Pocket", "Feature")
            o.Label = f["name"] + " (corner)"
            o.Profile = sk
            o.Type = "Length"
            o.Length = length
            if not concave:
                o.Reversed = True     # a Pocket cuts against the sketch normal; this one runs along the edge
            o.Refine = True
            ok = self.recompute_ok(o) and o.Shape.isValid() and self.mismatch(o.Shape) < err0
            ok = ok and self._piece_agrees(tip, o.Shape, not concave)
        except Exception:
            ok = False
        if ok:
            self.note(f["name"], "corner made as a web", kind="fillet", how="pad" if concave else "pocket",
                      length=round(length, 4))
            return o
        self._drop_new(before, base_tip)
        return None

    def ring_fillet(self, f, g, r):
        """The fillet of a ring edge OpenCASCADE cannot roll, made as what it is: the corner
        between the plane and the cylinder, less the rolling ball's quarter circle, revolved
        about the cylinder's axis. Added (Revolution) or cut (Groove) depending on whether the
        corner is air or material. Kept only when the shape gets closer to SolidWorks'."""
        c, ax, rad, side = g
        u = ax.cross(V(1, 0, 0)) if abs(ax.x) < 0.9 else ax.cross(V(0, 1, 0))
        u.normalize()
        tip = self.tip_shape()
        if tip is None:
            return None
        probe = c + u * (rad + side * 0.25 * r) + ax * (0.25 * r)
        try:
            air = not tip.isInside(probe, 1e-7, True)
        except Exception:
            return None
        err0 = self.mismatch(tip)
        before = set(o.Name for o in self.doc.Objects)
        base_tip = self.body.Tip
        sk = self.body.newObject("Sketcher::SketchObject", "Sketch")
        sk.Label = f["name"] + " ring"
        sk.MapMode = "Deactivated"
        sk.Placement = App.Placement(c, App.Rotation(u, ax, u.cross(ax), "ZXY"))
        x0, x1 = rad, rad + side * r
        p0, p1, p2 = V(x0, 0, 0), V(x1, 0, 0), V(x0, r, 0)
        sk.addGeometry(Part.LineSegment(p0, p1))
        arc = Part.ArcOfCircle(Part.Circle(V(x1, r, 0), V(0, 0, 1), r),
                               *((math.pi, 1.5 * math.pi) if side > 0 else (1.5 * math.pi, 2 * math.pi)))
        sk.addGeometry(arc)
        sk.addGeometry(Part.LineSegment(p2, p0))
        sk.Visibility = False
        o = self.body.newObject("PartDesign::Revolution" if air else "PartDesign::Groove", "Feature")
        o.Label = f["name"]
        o.Profile = sk
        o.ReferenceAxis = (sk, ["V_Axis"])
        o.Angle = 360.0
        o.Refine = True
        try:
            ok = self.recompute_ok(o) and o.Shape.isValid() and self.mismatch(o.Shape) < err0
            ok = ok and self._piece_agrees(tip, o.Shape, not air)
        except Exception:
            ok = False
        if ok:
            return o
        self._drop_new(before, base_tip)
        return None

    PIECE_LINED = 0.01

    def _lined_piece(self, piece, volume):
        """What a piece shares with the stored solid, along lines, on a part where OCC is slow or wrong (_lines_first): one
        common of a ring of pipe conector's Redondeo1 did not end in five minutes, and no time limit can stop it.
        None for a piece under PIECE_LINED of the solid, where the lines are too coarse, or when they can't tell."""
        if not self._lines_first() or volume < self.PIECE_LINED * self.ref_vol:
            return None
        return self._lined_common(piece)

    def _piece_made(self, before, after, cut):
        """What the feature at the tip takes from the body (cut) or adds to it. The difference of the whole solids before
        and after is wrong now and then (cylindrical trunnion, two openings of three: all of the part, 87386 mm3 for 14),
        and cutting that by the stored solid never ends. None when no way gives the volume that has changed."""
        change = abs(after.Volume - before.Volume)
        for whole in (False, True):
            if whole:
                piece = before.cut(after) if cut else after.cut(before)
            else:
                tool = _prism(self.body.Tip)
                piece = tool.common(before) if cut else tool.cut(before)
            if abs(abs(piece.Volume) - change) <= 0.5 * change + 1e-5 * abs(after.Volume):
                return piece
        return None

    def _piece_agrees(self, before, after, cut):
        """r133: the material a made-up dress-up piece removes (cut) or adds must agree with the stored solid: at
        most 25 % of it may be stored material (removed) or air in the stored solid (added). hook on r132: a ring
        fillet R12.7 on the origin hole's rim (a guessed edge) grooved 1.5 % of stored material away, yet scored
        better because the counterbore below it was not cut yet. FW_PIECE_AGREE=0 off."""
        if os.environ.get("FW_PIECE_AGREE") == "0" or self.ref is None:
            return True
        try:
            piece = self._piece_made(before, after, cut)
            v = abs(piece.Volume) if piece is not None else 0.0
            if v <= 1e-9:
                return True
            shared = self._lined_piece(piece, v)
            if shared is not None:
                wrong = shared if cut else max(v - shared, 0.0)
            else:
                wrong = common_volume(piece, self.ref) if cut else abs(piece.cut(self.ref).Volume)
            if os.environ.get("FW_TREE_TRACE"):
                sys.stderr.write("[piece] cut=%s volume %.3f wrong %.3f\n" % (cut, v, wrong))
            return wrong <= 0.25 * v
        except Exception:
            return True

    def _dressup_subset(self, f, tid, base, edges, setup):
        """OpenCASCADE often cannot roll a whole SolidWorks fillet set at once (an edge whose
        fillet meets a vertex awkwardly): grow the set one edge at a time, keeping the edges that
        still give a valid solid. Edges that never work are left sharp."""
        kept = []
        for e in edges:
            trial = kept + [e]
            o = self.body.newObject(tid, "Feature")
            o.Base = (base, trial)
            setup(o)
            ok = self.recompute_ok(o) and o.Shape.isValid()
            self._remove(o)
            if ok:
                kept = trial
        return kept

    def _guess_made_worse(self, f, tid, before_objects, base, err0, guessed=True):
        """Edges guessed from the exact solid (SolidWorks' own edge points are withheld) can pick
        edges SolidWorks did not round. When the guess moves the shape away from SolidWorks'
        solid, it is taken out again and the feature is left as a detail that did not rebuild.
        r88: also for edges SolidWorks named, past 1 % of the stored volume: a fillet or chamfer changes the part
        only near its edges (pin Chamfer1 on r85, one edge: 18.956 % -> 60.946 %, and it was kept)."""
        err, err0 = self._measured_alike(self.tip_shape(), self.mismatch(self.tip_shape()), base.Shape, err0)
        slack = 1e-4 if guessed else 5e-2 if self._combine_ahead(f) else 1e-2
        if err <= err0 + max(1e-6, slack * self.ref_vol):
            return False
        if self.__dict__.get("_named_round") and err <= err0 + 0.01 * self.ref_vol and (
                self._shell_ahead(f) or self._round_fits(base.Shape, self.tip_shape())):
            return False
        self._drop_new(before_objects, base)
        self.note(f["name"], "not rebuilt", kind=tid.split("::")[1].lower(),
                  error=("guessed edges made the shape worse" if guessed else "the dress-up made the shape far worse"),
                  guessed_mismatch=self.pct(err), before=self.pct(err0))
        return True

    def _shell_ahead(self, f):
        """True when a later Shell hollows the solid: until then what a round adds in a hollow corner is not in the stored
        solid, although the file names the edge (base plate, smooth contour fillet)."""
        rows = [g for g in self.tree["features"] if not g.get("suppressed")]
        at = next((i for i, g in enumerate(rows) if g["name"] == f["name"]), len(rows))
        return any(g.get("kind") == "shell" for g in rows[at + 1:])

    def _round_fits(self, base, shape):
        """True when most of what a round took away is not in the stored solid, and most of what it added is. Asked before
        a Fillet on edges that the file names is refused: OCC's volume of a free-form solid can be wrong by more than the
        round is large (CrutchPart4: 0.47 %, and Fillet5 is 0.27 %)."""
        from . import cut_in_time
        better = known = 0.0
        try:
            for first, second, sign in ((base, shape, -1), (shape, base, 1)):
                pieces = cut_in_time.cut(first, second, 10.0)
                if pieces is None:
                    return False
                size = abs(pieces.Volume)
                if size > 1e-7 * self.ref_vol:
                    shared = cut_in_time.common(pieces, self.ref, 10.0)
                    if shared is None:
                        return False
                    known += size
                    better += sign * (2 * abs(shared.Volume) - size)
        except Exception:
            return False
        return known > 0 and better > 0.5 * known

    def _dressup_none_built(self, f, kind, edges, guessed):
        """r52: none of the edges took the fillet (chamfer). Edges guessed from the exact solid (SOLIDWORKS'
        own edge points withheld) are a guess that did not work, like a guess that made the shape worse: "not
        rebuilt". Edges SOLIDWORKS named that do not round are "failed". Both say why (Run B listed them
        with no reason)."""
        what = "rounded" if kind == "fillet" else "chamfered"
        unbuilt = self.unbuilt_dressup_parents(f)
        if unbuilt:
            # r57: some of the edges are likely on a feature that is not here (saddle Fillet2: Loft1)
            what += " (%s, which it also stands on, did not rebuild)" % ", ".join(unbuilt)
        if guessed:
            self.note(f["name"], "not rebuilt", kind=kind, edges=len(edges),
                      error="none of the %d guessed edges could be %s" % (len(edges), what))
        else:
            self.note(f["name"], "failed", kind=kind, edges=len(edges),
                      error="none of the %d edges could be %s" % (len(edges), what))

    @staticmethod
    def eased_radii(radius):
        """F3: radii to try, smallest ease first, when a fillet fails at exactly its radius (a full round).
        FW_FILLET_EASE_LADDER=0: only the old ease (radius - max(1e-3, 1e-4 radius))."""
        old = radius - max(1e-3, 1e-4 * radius)
        if os.environ.get("FW_FILLET_EASE_LADDER") == "0":
            return [old]
        out = [radius * (1 - k) for k in (1e-7, 1e-6, 1e-5)]
        return [r for r in out if r > old] + [old]

    def _round_whole(self, f, o, base):
        """Takes a hair less radius for a Fillet on named edges that came out broken. named_fillet tries the edges on a copy
        of the solid, read from a file, and OCC can break on the original with the same edges: "valid", with a corner
        152 mm wide for R2 (part2_sldprt Fillet1, in some runs only)."""
        def broken():
            shape = o.Shape
            return (shape.isNull() or not shape.isValid() or not _fillet_sane(shape, base.Shape, f["radius"])
                    or shape.getTolerance(1, Part.Vertex) > f["radius"])
        used = o.Radius.Value
        if not broken():
            return
        for radius in self.eased_radii(f["radius"]):
            if radius < used:
                o.Radius = radius
                if self.recompute_ok(o) and not broken():
                    self.note(f["name"], "radius eased", radius=f["radius"], used=radius)
                    return
        o.Radius = used
        self.recompute_ok(o)

    def _api_dressup(self, f, tid, edges, setup, guessed=False, kept=None):
        """kept: those of edges that are known to work together (see _fillet_named)."""
        if kept is not None and len(kept) == len(edges):
            edges = kept        # the same ones, in the order in which OCC can round them
        base = self.body.Tip
        if not edges and base is not None and not f.get("edges"):
            done = self.__dict__.get("_dressups_done", {}).get(self._dressup_key(f, tid))
            if done:
                # r48: a run of fillets (chamfers) of one size with no edge points from SOLIDWORKS: the first
                # one's search found every such edge (center.sldprt Fillet1 took all 6 R3.175 rounds, so
                # Fillet2 and Fillet3 found none and were left "not rebuilt" at 0 % off)
                self.made[f["name"]] = base
                self.note(f["name"], "rebuilt", kind=tid.split("::")[1].lower(), edges=0, merged_into=done)
                return
        if not edges or base is None:
            self.note(f["name"], "not rebuilt", kind=tid.split("::")[1].lower(), error="edges not found")
            return
        before_objects = set(o.Name for o in self.doc.Objects)
        err0 = self.mismatch(self.tip_shape())
        o = self.body.newObject(tid, "Feature")
        o.Label = f["name"]
        o.Base = (base, edges)
        setup(o)
        o.Refine = True
        named = kept is not None
        ok = not (named and len(kept) < len(edges)) and self.recompute_ok(o) and o.Shape.isValid()
        if ok and named and f.get("radius") and tid == "PartDesign::Fillet":
            self._round_whole(f, o, base)
        if ok and tid == "PartDesign::Fillet" and f.get("radius") and not _fillet_sane(o.Shape, base.Shape, f["radius"]):
            ok = False      # fillet sanity r1: "valid" but broken (CrutchPart1 Fillet3, 12 seams): scoring it hangs
        if not ok and not named and tid == "PartDesign::Fillet" and f.get("radius"):
            # A full-round fillet (radius = half the wall) often fails in OCC at exactly R;
            # a hair less builds the same shape (CrutchPart1 R15 rounds, sw2025tree050-r10).
            # F3 (tiny-diff group): the leftover band is as thick as the ease (link_plunger R6.35 -> 6.349,
            # bolt_plunger R1 -> 0.999: 0.001-0.002 % off), so the smallest ease that builds is used
            sliver_r = None
            for r in self.eased_radii(f["radius"]):
                self._remove(o)
                o = self.body.newObject(tid, "Feature")
                o.Label = f["name"]
                o.Base = (base, edges)
                setup(o)
                o.Radius = r
                o.Refine = True
                ok = self.recompute_ok(o) and o.Shape.isValid() and _fillet_sane(o.Shape, base.Shape, r)
                if ok and _ease_no_sliver() and _has_sliver(o.Shape):
                    # bolt_plunger R1 -> 0.9999999: a valid-looking fillet whose leftover band is an edge shorter
                    # than the shape's own tolerance; later booleans refused it (Cut-Extrude3 "Null shape", the
                    # slot cut half deep: 0.07 % extra). The ease is taken up until the band is a real edge.
                    if sliver_r is None:
                        sliver_r = r
                    ok = False
                if ok:
                    self.note(f["name"], "radius eased", radius=f["radius"], used=r)
                    break
            if not ok and sliver_r is not None:
                # r2: no ease without a sliver builds (CrutchPart1 R15, center R3.175: every larger ease fails), so
                # the first ease that built is used after all, as with the setting off
                self._remove(o)
                o = self.body.newObject(tid, "Feature")
                o.Label = f["name"]
                o.Base = (base, edges)
                setup(o)
                o.Radius = sliver_r
                o.Refine = True
                ok = self.recompute_ok(o) and o.Shape.isValid()
                if ok:
                    self.note(f["name"], "radius eased", radius=f["radius"], used=sliver_r, sliver=True)
                    if _full_round_on():    # (fullround r2) exact full round instead of the sliver fillet, if it
                        try:                # measures better; FullRoundFillet / FW_FULL_ROUND, off by default
                            from . import fullround     # review F1: imported only when on, and guarded
                            o = fullround.try_full_round(self, f, base, edges, o)
                        except Exception as err:
                            self.note(f["name"], "full round skipped", error=str(err)[:200])
        if not ok:
            self._remove(o)
            kind = tid.split("::")[1].lower()
            if kept is None:
                kept = self._dressup_subset(f, tid, base, edges, setup) if len(edges) > 1 else []
            # what each left-over edge looks like on the shape the dress-up was meant for
            rings = []
            webs = []
            if kind == "fillet":
                shp = base.Shape
                for name in edges:
                    if name not in kept:
                        # a ring is a whole circle: part of one in a chain of named edges is not
                        g = (self.ring_geometry(shp, shp.getElement(name))
                             if not named or len(shp.getElement(name).Vertexes) == 1 else None)
                        if g is not None:
                            rings.append((name, g))
                        elif os.environ.get("FW_LINE_FILLET") != "0":
                            w = self.line_geometry(shp, shp.getElement(name), f["radius"])
                            if w is not None:
                                webs.append((name, w))
            if not kept and not rings and not webs:
                self._dressup_none_built(f, kind, edges, guessed)
                return
            o = None
            if kept:
                o = self.body.newObject(tid, "Feature")
                o.Label = f["name"]
                o.Base = (base, kept)
                setup(o)
                o.Refine = True
                self.recompute_ok(o)
                if named and f.get("radius") and tid == "PartDesign::Fillet":
                    self._round_whole(f, o, base)
            done = self._round_in_steps(f, o, [name for name in edges if name not in kept]) if named and o is not None else ()
            made = len(kept) + len(done)
            for name, g in rings:
                if self.over_budget():
                    break
                if name not in done and self.ring_fillet(f, g, f["radius"]) is not None:
                    made += 1
            for name, w in webs:
                if self.over_budget():
                    break
                if name not in done and self.line_fillet(f, w) is not None:
                    made += 1
            if not made:
                self._dressup_none_built(f, kind, edges, guessed)
                return
            if self._guess_made_worse(f, tid, before_objects, base, err0, guessed):
                return
            if (guessed and made < len(edges) and os.environ.get("FW_PARTIAL_BEFORE_SHELL", "1") != "0"
                    and self.shelled_later(f)):
                # r106: guessed edges that only partly round break a later Shell (base plate: "Failed to make
                # thick solid", 51.6 -> 167.5 %): left out
                self._drop_new(before_objects, base)
                self.note(f["name"], "not rebuilt", kind=kind, edges=len(edges), built=made,
                          error="guessed edges only partly rounded, and a Shell follows")
                return
            self.made[f["name"]] = self.body.Tip
            self._dressup_record(f, tid)
            self.note(f["name"], "rebuilt", kind=kind, edges=made,
                      solidworks_edges=len(f.get("edges", [])), partial=len(edges) - made,
                      mismatch=self.pct(self.mismatch(self.tip_shape())))
            return
        if self._guess_made_worse(f, tid, before_objects, base, err0, guessed):
            return
        self.made[f["name"]] = o
        self._dressup_record(f, tid)
        self.note(f["name"], "rebuilt", kind=tid.split("::")[1].lower(), edges=len(edges),
                  solidworks_edges=len(f.get("edges", [])), mismatch=self.pct(self.mismatch(o.Shape)))

    MOST_FILLET_STEPS = 4

    def _round_in_steps(self, f, first, left):
        """The edges among left that got their round in Fillets of their own behind the first one. OpenCASCADE can't
        always round edges together that it can round one after the other: phase 1 Redondeo2, 50 mm on both sides of a
        20 mm wall. The radius of each step follows the first one's. A step stays only when the part comes closer to the
        stored solid. FW_FILLET_STEPS=0: never any."""
        from . import named_fillet
        features = self.tree["features"]
        if (os.environ.get("FW_FILLET_STEPS") == "0" or getattr(first, "TypeId", "") != "PartDesign::Fillet"
                or any(f["name"] in g.get("parents", ()) and ("attern" in str(g.get("type")) or "irror" in str(g.get("type")))
                       for g in features)):
            return []
        sharp = {name: first.BaseFeature.Shape.getElement(name) for name in left}
        done, step = [], self.body.Group.index(self.body.Tip) - self.body.Group.index(first) + 1
        while sharp and step < self.MOST_FILLET_STEPS and not self.over_budget():
            base, step = self.body.Tip, step + 1
            pieces = {}         # the edge of the part as it is now: the left-over edge it is, or is a piece of
            for index, edge in enumerate(base.Shape.Edges, 1):
                points = [Part.Vertex(edge.valueAt(edge.FirstParameter + part * (edge.LastParameter - edge.FirstParameter)))
                          for part in (0.2, 0.5, 0.8)]
                name = next((name for name, old in sharp.items()
                             if all(old.distToShape(point)[0] < 1e-6 * self.scale for point in points)), None)
                if name is not None:
                    pieces["Edge%d" % index] = name
            found = named_fillet.best(base.Shape, [first.Radius.Value], list(pieces), self.NAMED_FILLET_WAIT) if pieces else None
            if not found or not found[1]:
                break
            before, off = {o.Name for o in self.doc.Objects}, self.mismatch(base.Shape)
            fillet = self.body.newObject("PartDesign::Fillet", "Feature")
            fillet.Label = "%s (%d)" % (f["name"], step)
            fillet.Base = (base, found[1])
            fillet.setExpression("Radius", "%s.Radius" % first.Name)
            fillet.Refine = True
            if not (self.recompute_ok(fillet) and fillet.Shape.isValid()
                    and _fillet_sane(fillet.Shape, base.Shape, first.Radius.Value)
                    and fillet.Shape.getTolerance(1, Part.Vertex) <= first.Radius.Value
                    and self.mismatch(fillet.Shape) < off - 1e-6 * self.ref_vol):
                self._drop_new(before, base)
                break
            rounded = {pieces[name] for name in found[1]} - {pieces[name] for name in pieces if name not in found[1]}
            done += sorted(rounded)
            sharp = {name: edge for name, edge in sharp.items() if name not in rounded}
        if done:
            self.made[f["name"]] = self.body.Tip
            self.note(f["name"], "rounded in steps", kind="fillet", edges=done, left=len(sharp))
        return done

    @staticmethod
    def _dressup_key(f, tid):
        size = f.get("radius") if tid == "PartDesign::Fillet" else (f.get("distance"), f.get("distance2"), f.get("angle"))
        return (tid, repr(size))

    def _dressup_record(self, f, tid):
        if not f.get("edges"):
            self.__dict__.setdefault("_dressups_done", {})[self._dressup_key(f, tid)] = f["name"]

    def ancestors(self, name, seen=None):
        """Every feature a feature is built on, from the SolidWorks parent lists."""
        seen = set() if seen is None else seen
        rec = self.tree_by_name.get(name) if hasattr(self, "tree_by_name") else None
        if rec is None:
            self.tree_by_name = {x["name"]: x for x in self.tree["features"]}
            rec = self.tree_by_name.get(name)
        for p in (rec or {}).get("parents", []):
            if p not in seen:
                seen.add(p)
                self.ancestors(p, seen)
        return seen

    def seeds(self, f, strict=False):
        """The features a pattern copies. SolidWorks also lists the feature a seed sits on
        (e.g. ["Bolt Hole", "Boss-Extrude1"]); strict leaves out a parent that another parent
        is built on. That is not always right (two stacked bosses can both be seeds), so
        seed_sets offers both."""
        parents = f.get("parents", [])
        built_on = set()
        if strict:
            for p in parents:
                built_on |= self.ancestors(p)
        out = []
        for p in parents:
            o = self.made.get(p)
            if p in built_on:
                continue
            if o is not None and o.TypeId in TRANSFORMED:
                # center.sldprt CirPattern2 copies a Pocket and a PolarPattern: FreeCAD patterns only additive
                # and subtractive features ("Only additive and subtractive features can be transformed"),
                # so the inner pattern stands for the features it copies. r64: a pattern is never a seed
                # itself, also when its Originals read back empty (collar CirPattern2 on the PC: CirPattern1's
                # PolarPattern was passed as a seed and every variant failed)
                for g in (getattr(o, "Originals", None) or ()):
                    if g is not None and g.TypeId not in TRANSFORMED and g not in out:
                        out.append(g)
                continue
            if o is not None and o.TypeId.startswith("PartDesign::") and o.TypeId not in (
                    "PartDesign::Plane", "PartDesign::Line", "PartDesign::Point") and o not in out:
                out.append(o)
        return out

    def seed_sets(self, f):
        sets = []
        seeds = self.seeds(f)
        candidates = f.get("seed_candidates", ())
        guesses = []
        if f.get("type") == "LPattern" and f.get("D2TotalInstances", 1) == 1 and candidates:
            seed = self.made.get(candidates[0])
            if seed in seeds and seed.TypeId == "PartDesign::Pocket":
                guesses.append([seed])
        if f.get("type") in ("LPattern", "CirPattern") and candidates:
            # r55: SolidWorks lists the copied features first, then what they stand on (weldarm LPattern1:
            # Extrude4, Extrude3, Extrude2, Extrude1; the 0.5 mm fin is the seed): the leading runs too.
            # r58: circular patterns as well (collar CirPattern2: Boss-Extrude3, Hole2, Cut-Extrude4 are the
            # lug and its hole; the "strict" set also took Cut-Extrude2/3 and CirPattern1's cut, which are not
            # copied, and every variant made the shape worse)
            run = []
            for name in candidates:
                seed = self.made.get(name)
                if seed not in seeds:
                    break
                run.append(seed)
                if len(run) < len(seeds):
                    guesses.append(list(run))
        elif f.get("type") == "MirrorPattern":
            for name in candidates[:2]:
                seed = self.made.get(name)
                if seed in seeds:
                    guesses.append([seed])
            # SolidWorks lists the mirrored features first and then what they stand on, newest first: a run of
            # stacked bosses (crank web + pin) is mirrored together, so also try the leading runs of the list
            run = []
            for name in candidates:
                seed = self.made.get(name)
                if seed not in seeds:
                    break
                run.append(seed)
                if 1 < len(run) < len(seeds):
                    guesses.append(list(run))
        for s in (self.seeds(f, strict=True), seeds, *guesses):
            if s and [o.Name for o in s] not in [[o.Name for o in x] for x in sets]:
                sets.append(s)
        return sets

    def keep_if_better(self, f, obj, err, before, kind):
        """A copy feature (pattern, mirror) that makes the shape worse is dropped."""
        if obj is not None and obj.BaseFeature is not None:
            err, before = self._measured_alike(obj.Shape, err, obj.BaseFeature.Shape, before)
        if obj is not None and err > before + 1e-6 * self.ref_vol:
            self._drop_new(set(o.Name for o in self.doc.Objects) - {obj.Name}, obj.BaseFeature)
            self.cleanup_datums()
            self.note(f["name"], "failed", kind=kind, error="made the shape worse (%s%% -> %s%%)" % (self.pct(before), self.pct(err)))
            return False
        return True

    def mirror_planes(self, f):
        """Candidate mirror planes: datum planes among the parents, the origin planes, and the
        planes of the body's bounding-box faces (mirroring about a face is common, and a face
        is not in the parents)."""
        planes = [(V(), V(0, 0, 1)), (V(), V(0, 1, 0)), (V(), V(1, 0, 0))]
        for p in f.get("parents", []):
            o = self.made.get(p)
            if o is not None and o.TypeId == "PartDesign::Plane":
                planes.insert(0, (o.Placement.Base, o.Placement.Rotation.multVec(V(0, 0, 1))))
        stored = self._stored_mirror_plane(f)
        if stored is not None:
            planes.insert(0, stored)   # r110: first, so it wins a tie
        tip = self.tip_shape()
        if tip is not None:
            bb = tip.BoundBox
            for n, lo, hi in ((V(1, 0, 0), bb.XMin, bb.XMax), (V(0, 1, 0), bb.YMin, bb.YMax), (V(0, 0, 1), bb.ZMin, bb.ZMax)):
                planes += [(n * lo, n), (n * hi, n)]
            # r90: the body's middle planes too (clip2 Mirror1: Plane1, at x = 10, is read as a placeholder at the
            # origin; the part runs x -5..25 and the slot is mirrored about its middle)
            boxes = [bb]
            ref = getattr(self, "ref", None)
            try:
                boxes.append(ref.BoundBox)
            except Exception:
                pass
            tol = 1e-6 * max(1.0, float(getattr(self, "scale", 1.0) or 1.0))
            seen = []
            for b in boxes:
                for k, (n, lo, hi) in enumerate(((V(1, 0, 0), b.XMin, b.XMax), (V(0, 1, 0), b.YMin, b.YMax),
                                                 (V(0, 0, 1), b.ZMin, b.ZMax))):
                    mid = 0.5 * (lo + hi)
                    if abs(mid) <= tol or any(k == k2 and abs(mid - m2) <= tol for k2, m2 in seen):
                        continue                     # the origin planes are already there
                    seen.append((k, mid))
                    planes.append((n * mid, n))
        return planes

    _ADDING = ("PartDesign::Pad", "PartDesign::Revolution", "PartDesign::AdditivePipe", "PartDesign::AdditiveLoft",
               "PartDesign::AdditiveHelix")

    def _mirror_fits(self, f, variants):
        """r79: (seeds, plane) variants whose mirrored copy of an adding seed cannot lie in the stored solid's box
        are left out before anything is built (pin Mirror1: 91 s, each variant a full Mirrored recompute). Only
        when every seed adds material (a pocket's tool may reach outside the part) and some variant is left."""
        try:
            rb = self.ref.BoundBox
            pad = 0.01 * rb.DiagonalLength + 1e-3
        except Exception:
            return variants
        kept, dropped = [], 0
        stored = [p for p in [self._stored_mirror_plane(f)] if p is not None]
        for seeds, pl in variants:
            boxes = []
            for seed in seeds:
                tool = _tool_of(seed)
                if getattr(seed, "TypeId", "") not in self._ADDING or tool is None:
                    boxes = None
                    break
                try:
                    bb = tool.BoundBox
                except Exception:
                    boxes = None
                    break
                if not (rb.XMin - pad <= bb.XMin and bb.XMax <= rb.XMax + pad and rb.YMin - pad <= bb.YMin
                        and bb.YMax <= rb.YMax + pad and rb.ZMin - pad <= bb.ZMin and bb.ZMax <= rb.ZMax + pad):
                    boxes = None             # the seed itself reaches past the stored box (cut back later): no test
                    break
                boxes.append(bb)
            if not boxes:
                kept.append((seeds, pl))
                continue
            at, n = pl
            fits = True
            for bb in boxes:
                for x in (bb.XMin, bb.XMax):
                    for y in (bb.YMin, bb.YMax):
                        for z in (bb.ZMin, bb.ZMax):
                            q = V(x, y, z)
                            q = q - n * (2 * (q - at).dot(n) / n.dot(n))
                            if not (rb.XMin - pad <= q.x <= rb.XMax + pad and rb.YMin - pad <= q.y <= rb.YMax + pad
                                    and rb.ZMin - pad <= q.z <= rb.ZMax + pad):
                                fits = False
            if fits or (stored and self._plane_in(pl, stored)):   # r110: the file's plane stays
                kept.append((seeds, pl))
            else:
                dropped += 1
        if not kept:
            return variants
        if dropped:
            self.note(f["name"], "mirror planes left out", kind="mirror", reason="the copy would lie outside the stored solid's box",
                      left_out=dropped, of=len(variants))
        return self._mirror_rank(f, kept)

    MIRROR_KEEP = 4

    def _mirror_rank(self, f, variants):
        """r80: more than MIRROR_KEEP variants whose seeds all add material: each seed's tool is mirrored (a Part
        copy, no recompute) and the share of it inside the stored solid ranks the variants; the best
        MIRROR_KEEP, and any within 2 % of the best, are built (pin Mirror1: about 93 s, every variant fit the box).
        r83: seeds that remove material are ranked by sample points (_moved_fit)."""
        if len(variants) <= self.MIRROR_KEEP or os.environ.get("FW_MIRROR_RANK", "1") == "0":
            return variants
        scored = []
        adding = all(getattr(seed, "TypeId", "") in self._ADDING for seeds, _pl in variants for seed in seeds)
        try:
            for k, (seeds, (at, n)) in enumerate(variants):
                if not adding:
                    # r83: seeds that remove material (pin Mirror1: 50 variants, about 92 s, nothing ranked on r81):
                    # sample points of each tool, mirrored, should fall outside the stored solid but inside its box,
                    # as the linear pattern ranking does (_shift_fit)
                    nn = n.dot(n)
                    share = self._moved_fit(seeds, lambda q, at=at, n=n, nn=nn: q - n * (2 * (q - at).dot(n) / nn))
                    if share is None:
                        return variants
                    scored.append((share, k))
                    continue
                inside = total = 0.0
                for seed in seeds:
                    tool = _tool_of(seed)
                    if tool is None:
                        return variants
                    copy = tool.mirror(at, n)
                    total += copy.Volume
                    inside += common_shape(copy, self.ref).Volume
                if total <= 0:
                    return variants
                scored.append((inside / total, k))
        except Exception:
            return variants
        top = max(share for share, _ in scored)
        order = sorted(scored, key=lambda t: (-t[0], t[1]))
        keep = {k for share, k in order[:self.MIRROR_KEEP]} | {k for share, k in scored if share >= top - 0.02}
        # r91: a plane the file names (a datum plane among the parents) is always built, whatever its rank
        # (clip2 Mirror1: Plane1 at x = 10 ranked out by a through-all cut's samples)
        named = self._named_mirror_planes(f)
        forced = {k for k, (_seeds, pl) in enumerate(variants) if k not in keep and self._plane_in(pl, named)}
        keep |= forced
        if len(keep) < len(variants) or forced:
            self.note(f["name"], "mirror planes ranked", kind="mirror", built=len(keep), of=len(variants),
                      best_inside=round(top, 4), named_kept=len(forced))
        return [v for k, v in enumerate(variants) if k in keep]

    def _stored_mirror_plane(self, f):
        """r110: the mirror plane the reader stored (model mm; a face or plane that is not a parent). 4.craftshaft
        Mirror1: x = 38, the end face of Boss-Extrude1; the box and origin planes all missed it (42.3 %).
        FW_STORED_MIRROR_PLANE=0 turns it off."""
        mp = f.get("mirror_plane")
        if not mp or os.environ.get("FW_STORED_MIRROR_PLANE", "1") == "0":
            return None
        try:
            at, n = V(*[float(x) for x in mp["origin"]]), V(*[float(x) for x in mp["normal"]])
            if n.Length <= 1e-12:
                return None
            return at, n
        except Exception:
            return None

    def _file_mirror_plane(self, f):
        """(the plane's object or None, (point, normal)) of the mirror plane that the file names, or whose place it stores
        (a face), or None. The object only when it lies there: a plane that couldn't be read stands at the origin.
        FW_NAMED_MIRROR_PLANE=0: never any."""
        named, stored = f.get("named_plane"), self._stored_mirror_plane(f)
        if os.environ.get("FW_NAMED_MIRROR_PLANE") == "0" or not (named or stored):
            return None
        if not named:
            return None, stored
        o = self.made.get(named["name"])
        o = o if getattr(o, "TypeId", "") == "PartDesign::Plane" else None
        there = None if o is None else (o.Placement.Base, o.Placement.Rotation.multVec(V(0, 0, 1)))
        if named["normal"] is None:
            return None if o is None or o.Placement.isIdentity() else (o, there)
        plane = V(), V(*named["normal"])
        return (o if there is not None and self._plane_in(there, [plane]) else None), plane

    def _named_mirror_planes(self, f):
        out = []
        stored = self._stored_mirror_plane(f)
        if stored is not None:
            out.append(stored)
        for p in f.get("parents", []):
            o = self.made.get(p)
            if o is not None and getattr(o, "TypeId", "") == "PartDesign::Plane":
                try:
                    out.append((o.Placement.Base, o.Placement.Rotation.multVec(V(0, 0, 1))))
                except Exception:
                    pass
        return out

    def _plane_in(self, pl, planes):
        at, n = pl
        tol = 1e-6 * max(1.0, float(getattr(self, "scale", 1.0) or 1.0))
        for a2, n2 in planes:
            try:
                ln = n.Length * n2.Length
                if ln <= 0 or abs(abs(n.dot(n2)) - ln) > 1e-9 * ln:
                    continue
                if abs((a2 - at).dot(n)) / n.Length <= tol:
                    return True
            except Exception:
                continue
        return False

    def only_adds_after(self, f):
        """True when every solid feature after f only adds material (bosses, mirrors, patterns)."""
        later = self.tree["features"][self.tree["features"].index(f) + 1:]
        for g in later:
            if g.get("suppressed") or g.get("type") in ("RefPlane", "ProfileFeature") or "sketch" in g:
                continue
            if g.get("kind") == "extrude" and g.get("type") == "Extrusion":
                continue
            if g.get("type") in ("MirrorPattern", "MirrorSolid", "LPattern", "CirPattern"):
                continue
            return False
        return True

    def _strict_choice_score(self, shape):
        return self._choice_score(shape, strict=True)

    def _mirrored_at(self, f, make, variants, before):
        """(the Mirror, how far the part is off with it) at the plane that the file names, or (None, None) when it brings the
        part no closer to the stored solid. The plane is sure, so what a later cut takes away counts as much as what is
        added right, not double as in a search (PIPE CONNECTOR Mirror1: holes go through the copy)."""
        strict = "choice_score" in self.__dict__
        if not strict:
            self.choice_score = self.mismatch
            self._score_floor = lambda shape: abs(abs(shape.Volume) - self.ref_vol) - 2e-6 * self.ref_vol
        try:
            obj, err, _variant = self.try_variants(f["name"], make, variants)
        finally:
            if not strict:
                del self.choice_score, self._score_floor
        if obj is None or err < before + 1e-6 * self.ref_vol:    # AX 106 B Mirror1: the part was even already
            return obj, err
        self._drop_new({o.Name for o in self.doc.Objects} - {obj.Name}, obj.BaseFeature)
        return None, None

    def a_MirrorPattern(self, f):
        sets = self.seed_sets(f)
        if not sets:
            self.note(f["name"], "not rebuilt", kind="mirror", error="seed features not found")
            return
        if os.environ.get("FW_MIRROR_BASE_LAST") != "0":
            # g2-F13 (1.Piston Mirror1): seed sets that hold the body's first solid feature go last. Its mirror copy
            # fills back what later cuts took out (Revolve1 under Cut-Extrude1: 7.6 %), and the 46 variants ran out
            # of time before Boss-Extrude1 alone was tried about z = 0 (the missing 2.05 %)
            def _has_base(s):
                return any(getattr(o, "BaseFeature", 1) is None for o in s)
            sets = [s for s in sets if not _has_base(s)] + [s for s in sets if _has_base(s)]
        told = self._file_mirror_plane(f)

        def make(var):
            seeds, pl = var
            dp = told[0] if told and pl is told[1] else None
            if dp is None:
                dp = self.body.newObject("PartDesign::Plane", "MirrorPlane")
                dp.MapMode = "Deactivated"
                dp.Placement = App.Placement(pl[0], App.Rotation(V(0, 0, 1), pl[1]))
                dp.Visibility = False
            m = self.body.newObject("PartDesign::Mirrored", "Feature")
            m.Label = f["name"]
            m.Originals = seeds
            m.MirrorPlane = (dp, [""])
            m.Refine = True
            return m
        before = self.mismatch(self.tip_shape())
        if self.only_adds_after(f):
            # nothing later in the tree removes material, so a mirror copy that pokes outside the saved solid is
            # never cut back: rank such variants last (a crank web mirrored without the journal under it)
            self.choice_score = self._strict_choice_score
        try:
            obj, err = self._mirrored_at(f, make, [(s, told[1]) for s in sets], before) if told else (None, None)
            if obj is None:
                planes = self._mirror_fits(f, [(s, pl) for s in sets for pl in self.mirror_planes(f)])
                obj, err, var = self.try_variants(f["name"], make, planes)
        finally:
            self.__dict__.pop("choice_score", None)
        self.cleanup_datums()
        if not self.keep_if_better(f, obj, err, before, "mirror"):
            return
        if obj is not None:
            self.made[f["name"]] = obj
            plane = obj.MirrorPlane[0] if isinstance(obj.MirrorPlane, tuple) and obj.MirrorPlane else None
            if (plane is not None and plane.TypeId == "PartDesign::Plane" and str(plane.MapMode) == "Deactivated"
                    and not (told and plane == told[0])):       # a plane of the file keeps its name and its place
                # a mirror about a pad's end face moves with that face when the pad's depth changes
                plane.Label = "MirrorPlane " + f["name"]
                self.follow_pad_cap(plane)
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="mirror", mismatch=self.pct(err))

    def a_LPattern(self, f):
        """Linear pattern, one or two directions. r55: the second direction (table, base_plunger: 2 x 2 and
        3 x 2 grids; it was left out, so the copies were missing), a spacing in inches when the file's own value
        is shown in inches and not converted (base_plunger D3 "1.75"), the leading runs of the seed list, and
        the variants ranked by moving each seed's tool one step (see rank_linear_variants)."""
        sets = self.seed_sets(f)
        n = int(f.get("D1TotalInstances") or 0)
        sp = f.get("D1Spacing") or 0
        n2 = int(f.get("D2TotalInstances") or 1)
        sp2 = f.get("D2Spacing") or 0
        if not sets or n < 2 or not sp:
            self.note(f["name"], "not rebuilt", kind="linear pattern", error="seeds, count or spacing missing")
            return
        axes = (V(1, 0, 0), V(-1, 0, 0), V(0, 1, 0), V(0, -1, 0), V(0, 0, 1), V(0, 0, -1))
        grid = n2 >= 2 and sp2
        spacings = self.pattern_spacings(f, sp, "D3")
        spacings2 = self.pattern_spacings(f, sp2, "D4") if grid else [0.0]
        dirs = []
        for s_ in sets:
            for d in axes:
                for d2 in (axes if grid else (None,)):
                    if d2 is not None and abs(d.dot(d2)) > 1e-9 and d.dot(d2) > -1 + 1e-9:
                        # r73: the second direction may run the opposite way along the same axis (table LPattern1:
                        # 2 x 2 at 63.5 mm, +z and -z, three T-slots at -63.5, 0 and 63.5); any other slant is not tried
                        continue
                    for a in spacings:
                        for b in spacings2:
                            dirs.append((s_, d, d2, a, b))

        def make(var):
            seeds, d, d2, a, b = var
            ln = self.body.newObject("PartDesign::Line", "PatternDirection")
            ln.MapMode = "Deactivated"
            ln.Placement = App.Placement(V(), App.Rotation(V(0, 0, 1), d))
            ln.Visibility = False
            m = self.body.newObject("PartDesign::LinearPattern", "Feature")
            m.Label = f["name"]
            m.Originals = seeds
            m.Direction = (ln, [""])
            m.Length = a * (n - 1)
            m.Occurrences = n
            if (d2 is not None and abs(d.dot(d2) + 1) < 1e-9
                    and os.environ.get("FW_LP_OPPOSITE_SPLIT") == "1"):
                # r84: a second direction back along the first (table LPattern1: T-slots at -63.5, 0, 63.5). FreeCAD's
                # two-direction LinearPattern did not cut the -z slot (r82 picked this variant and the slot was still
                # missing, 412k mm3), so the second direction is its own pattern of the same seeds, after the first.
                # r85: off unless FW_LP_OPPOSITE_SPLIT=1 (table on r84: 2.393 % -> 4.772 %)
                m.Label = "%s (first direction)" % f["name"]
                m.Refine = False
                # r86: Body.newObject leaves the Tip on the seed for a LinearPattern, so without this the second
                # pattern went in before the first (SLDPRT thread's FreeCAD 1.1 test; r84's 4.772 % on table)
                self.body.Tip = m
                ln2 = self.body.newObject("PartDesign::Line", "PatternDirection")
                ln2.MapMode = "Deactivated"
                ln2.Placement = App.Placement(V(), App.Rotation(V(0, 0, 1), d2))
                ln2.Visibility = False
                m2 = self.body.newObject("PartDesign::LinearPattern", "Feature")
                m2.Label = f["name"]
                m2.Originals = seeds
                m2.Direction = (ln2, [""])
                m2.Length = b * (n2 - 1)
                m2.Occurrences = n2
                m2.Refine = True
                return m2
            if d2 is not None:
                ln2 = self.body.newObject("PartDesign::Line", "PatternDirection")
                ln2.MapMode = "Deactivated"
                ln2.Placement = App.Placement(V(), App.Rotation(V(0, 0, 1), d2))
                ln2.Visibility = False
                m.Direction2 = (ln2, [""])
                m.Mode2 = "Spacing"          # as a_native_linear_grid sets the second direction
                m.Offset2 = b
                m.Occurrences2 = n2
                m.Spacings2 = [-1.0] * (n2 - 1)
            m.Refine = True
            # Diagnostic only. Make this newly created simple trial the active feature.
            # try_variants captures the original tip and restores it for a failed trial.
            if d2 is None and self.body.Tip != m:
                self.body.Tip = m
            return m
        before = self.mismatch(self.tip_shape())
        preferred_seed = self.made.get(f.get("preferred_seed"))
        preferred_direction = f.get("preferred_direction")
        obj = None
        if preferred_direction is not None and not grid:
            preferred = ([preferred_seed], V(*preferred_direction), None, sp, 0.0)
            if any(v[0] == preferred[0] and v[1] == preferred[1] and v[3] == sp for v in dirs):
                prior_objects = {item.Name for item in self.doc.Objects}
                prior_tip = self.body.Tip
                obj, err, _ = self.try_variants(f["name"], make, [preferred])
                if obj is not None and abs(err) > max(1e-8, self.ref_vol*1e-12):
                    self._drop_new(prior_objects, prior_tip)
                    obj = None
        if obj is None:
            ranked, rest = self.rank_linear_variants(dirs, n, n2)
            base_tip = self.body.Tip
            obj, err, _ = self.try_variants(f["name"], make, ranked)
            if rest and (obj is None or err > before - max(1e-6, 1e-4 * self.ref_vol)):
                if obj is not None:
                    self._drop_new(set(o.Name for o in self.doc.Objects) - {obj.Name}, base_tip)
                    self.cleanup_datums()
                obj, err, _ = self.try_variants(f["name"], make, rest)
            won = _
            back = [v for v in dirs if grid and v[2] is not None and abs(v[1].dot(v[2]) + 1) < 1e-9]
            if back and obj is not None and (won[2] is None or abs(won[1].dot(won[2]) + 1) > 1e-9):
                # r82: table LPattern1 (three T-slots at -63.5, 0, 63.5: +z then -z) lost its -z slot on r79 and
                # nothing in the log said why. The back-along-the-same-axis variants on the winner's own axes (at
                # most 4) are searched on their own, in place of the winner, and the outcome logged; the better
                # of the two is kept.
                axes_won = [a for a in (won[1], won[2]) if a is not None]
                back = [v for v in back if v[0] == won[0] and v[3] == won[3]
                        and any(abs(abs(v[1].dot(a)) - 1) < 1e-9 for a in axes_won)][:4]
            if back and obj is not None and (won[2] is None or abs(won[1].dot(won[2]) + 1) > 1e-9):
                self._drop_new(set(o.Name for o in self.doc.Objects) - {obj.Name}, base_tip)
                self.cleanup_datums()
                alt, alt_err, _v = self.try_variants(f["name"], make, back)
                self.note(f["name"], "opposite second direction", built=alt is not None,
                          mismatch=self.pct(alt_err), winner=self.pct(err),
                          errors=list(getattr(self, "variant_errors", ()))[:2])
                if alt is not None and alt_err < err - max(1e-6, 1e-6 * self.ref_vol):
                    obj, err, _ = alt, alt_err, _v
                else:
                    if alt is not None:
                        self._drop_new(set(o.Name for o in self.doc.Objects) - {alt.Name}, base_tip)
                        self.cleanup_datums()
                    obj, err, _ = self.try_variants(f["name"], make, [won])
        self.cleanup_datums()
        if not self.keep_if_better(f, obj, err, before, "linear pattern"):
            return
        if obj is not None:
            self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="linear pattern",
                  mismatch=self.pct(err), directions=2 if grid else 1, **self._pattern_won(locals().get("_")))

    def cleanup_datums(self):
        """Remove helper datums whose feature was discarded. r87: a datum line used as a pattern's Direction2
        counts as used (Rebuilder.cleanup_datums only looked at MirrorPlane and Direction, so it deleted the
        second direction's line and FreeCAD folded it onto the first: table LPattern1's -z T-slot, 412k mm3,
        2.393 %; every two-direction grid lost its second direction the same way)."""
        used = set()
        for o in self.body.Group:
            for prop in ("MirrorPlane", "Direction", "Direction2", "Axis"):
                v = getattr(o, prop, None)
                if isinstance(v, tuple) and v and hasattr(v[0], "Name"):
                    used.add(v[0].Name)
        for o in list(self.body.Group):
            if o.Label.startswith(("MirrorPlane", "PatternDirection")) and o.Name not in used:
                self.body.removeObject(o)
                self.doc.removeObject(o.Name)

    @staticmethod
    def _pattern_won(var):
        """r85: the winning linear pattern variant for the log: direction(s), spacing(s), seeds."""
        try:
            seeds, d, d2, a, b = var
            out = {"direction": [round(d.x, 6), round(d.y, 6), round(d.z, 6)], "spacing": a,
                   "seeds": [getattr(o, "Label", getattr(o, "Name", "?")) for o in seeds]}
            if d2 is not None:
                out.update(direction2=[round(d2.x, 6), round(d2.y, 6), round(d2.z, 6)], spacing2=b)
            return out
        except Exception:
            return {}

    def inch_part(self):
        """True when the file's dimensions show inches: a shown number x 25.4 is the stored value in mm."""
        cached = self.__dict__.get("_inch_part")
        if cached is not None:
            return cached
        hits = total = 0
        for g in self.tree.get("features", ()):
            for d in g.get("dimensions") or ():
                if d.get("type") != 2 or not d.get("system_value"):
                    continue
                try:
                    shown = float(re.sub(r"^<[^>]*>", "", str(d.get("text", ""))))
                except ValueError:
                    continue
                if shown <= 0:
                    continue
                total += 1
                hits += abs(shown * 25.4 - d["system_value"] * 1000.0) < 1e-6 * max(1.0, shown * 25.4)
        self._inch_part = total > 0 and hits * 2 > total
        return self._inch_part

    def pattern_spacings(self, f, spacing, dim):
        """The spacing to try: the reader's, and in an inch part whose spacing dimension (D3 first direction,
        D4 second) has no stored value and shows the same number unconverted, that number in inches."""
        out = [spacing]
        rec = next((d for d in f.get("dimensions") or () if str(d.get("name", "")).split("@")[0] == dim), None)
        if rec is not None and not rec.get("system_value") and self.inch_part():
            try:
                shown = float(rec.get("text"))
            except (TypeError, ValueError):
                shown = None
            if shown and abs(shown - spacing) < 1e-9:
                out.append(spacing * 25.4)
        return out

    LINEAR_RANK_KEEP = 4

    def rank_linear_variants(self, variants, n, n2):
        """(ranked, rest): each variant's seeds' tools moved one step along each direction should land inside
        the file's shape (a boss) or outside it (a cut), as for circular patterns (r46). The variants within
        0.15 of the best fit, at most LINEAR_RANK_KEEP, are tried first; the rest, best first, only when those
        do not bring the shape closer. FW_PATTERN_RANK=0: all in order."""
        if os.environ.get("FW_PATTERN_RANK", "1") == "0" or self.ref is None or len(variants) <= self.LINEAR_RANK_KEEP:
            return variants, []
        try:
            scored = []
            cache = {}
            for idx, var in enumerate(variants):
                seeds, d, d2, a, b = var
                fits = []
                for vec in ([d * a] + ([d2 * b] if d2 is not None else [])):
                    key = (tuple(o.Name for o in seeds), round(vec.x, 6), round(vec.y, 6), round(vec.z, 6))
                    if key not in cache:
                        cache[key] = self._shift_fit(seeds, vec)
                    fits.append(cache[key])
                sc = None if any(x is None for x in fits) else sum(fits) / len(fits)
                scored.append((sc, idx, var))
            if all(sc is None for sc, _i, _v in scored):
                return variants, []
            scored.sort(key=lambda t: (-(t[0] if t[0] is not None else -1.0), t[1]))
            top = scored[0][0] or 0.0
            keep = [v for sc, _i, v in scored if sc is not None and sc >= top - 0.15][:self.LINEAR_RANK_KEEP]
            if not keep:
                return variants, []
            rest = [v for _sc, _i, v in scored if not any(v is k for k in keep)]
            return keep, rest
        except Exception:
            return variants, []

    def _shift_fit(self, seeds, vec):
        """Share of sample points of the seeds' tools, moved by vec, that fall on the right side of the stored
        solid (inside for an added tool, outside it but inside its box for a removed one). None: no tool."""
        return self._moved_fit(seeds, lambda p: p + vec)

    def _clip_to_box(self, sols, bb):
        """r91: the solids' parts inside bb (grown a little), at most 4; [] when that fails or nothing is left."""
        try:
            pad = 1e-3 + 1e-6 * bb.DiagonalLength
            box = Part.makeBox(bb.XLength + 2 * pad, bb.YLength + 2 * pad, bb.ZLength + 2 * pad,
                             V(bb.XMin - pad, bb.YMin - pad, bb.ZMin - pad))
            return [c for sol in sols for c in sol.common(box).Solids if c.Volume > 0][:4]
        except Exception:
            return []

    def _moved_fit(self, seeds, move):
        """As _shift_fit, for any move of the points (r83: a mirror)."""
        ref = self.ref
        bb = ref.BoundBox
        good = total = own = 0
        self_skip = os.environ.get("FW_MOVED_FIT_OWN", "1") != "0"
        for o in seeds:
            tool = _tool_of(o)
            if tool is None or not tool.Solids:
                continue
            removed = any(k in o.TypeId for k in ("Pocket", "Subtractive", "Groove", "Hole"))
            sols = tool.Solids[:4]
            if removed and os.environ.get("FW_MOVED_FIT_CLIP", "1") != "0":
                # r91: sample only the part of a cut's tool inside the stored box (clip2 Cut-Extrude1 is through
                # all: its raw tool runs far past the part, so most mirrored samples fell outside the box)
                sols = self._clip_to_box(sols, bb) or sols
            for sol in sols:
                c = sol.CenterOfMass
                pts = [c] + [c + (v.Point - c) * 0.6 for v in sol.Vertexes[:24]]
                pts = [p for p in pts if sol.isInside(p, 1e-6, False)][:12]
                for p in pts:
                    q = move(p)
                    if self_skip and sol.isInside(q, 1e-6, True):
                        # r97: a point moved into its own tool says nothing (base_plunger LPattern1 on r94: a 1.75 mm
                        # step of a counterbore lands mostly in the same hole, "outside the stored solid", and won)
                        own += 1
                        continue
                    inside = ref.isInside(q, 1e-6, True)
                    if removed:
                        good += (not inside) and (bb.XMin <= q.x <= bb.XMax and bb.YMin <= q.y <= bb.YMax
                                                  and bb.ZMin <= q.z <= bb.ZMax)
                    else:
                        good += inside
                    total += 1
        if not total and own:
            return 0.0           # every point landed in its own tool: the move does nothing to it
        return good / total if total else None

    def a_native_corner_linear_pattern(self, f):
        from .native_corner_pattern_append import rebuild
        rebuild(self, f)

    def a_native_obround_linear_pattern(self, f):
        from .native_corner_pattern_append import rebuild
        from .native_obround_pocket_profile import pattern_axis
        rebuild(self, f, axis=lambda pad: pattern_axis(pad,f.get("upper_edge_mm")))

    def a_native_obround_pattern_mirror(self, f):
        from .native_pattern_mirror import rebuild
        rebuild(self, f)

    def a_native_corner_pattern_mirror(self, f):
        from .native_pattern_mirror import rebuild
        rebuild(self, f)

    def a_native_linear_grid(self, f):
        seed, pad = (self.made[name] for name in f["parents"])
        directions = []
        for first, last in f["axis_ends"]:
            start, end = V(*first), V(*last)
            matches = []
            for i, edge in enumerate(pad.Shape.Edges, 1):
                if len(edge.Vertexes) != 2 or not isinstance(edge.Curve, Part.Line):
                    continue
                p, q = (v.Point for v in edge.Vertexes)
                if (((p - start).Length < 1e-7 and (q - end).Length < 1e-7)
                        or ((p - end).Length < 1e-7 and (q - start).Length < 1e-7)):
                    matches.append((f"Edge{i}", edge.Curve.Direction.dot(end - start) < 0))
            direction, = matches
            directions.append(direction)
        skipped = f.get("skipped_cells", ())
        custom_grid = bool(skipped or f.get("seed_only"))
        if custom_grid:
            from .native_grid_pattern import SkippedGridPattern

            obj = self.body.newObject("PartDesign::FeaturePython", "LinearPattern")
            seed_only = f.get("seed_only") if f["kind"] == "native_corner_two_direction_pattern" else None
            SkippedGridPattern(obj, seed_only=seed_only)
            obj.SkippedInstances = [column * f["D2TotalInstances"] + row for column, row in skipped]
        else:
            obj = self.body.newObject("PartDesign::LinearPattern", "LinearPattern")
        obj.Label = f["name"]
        obj.Originals = [seed]
        for i, (edge, reversed_edge) in enumerate(directions, 1):
            suffix = "" if i == 1 else "2"
            count = f[f"D{i}TotalInstances"]
            setattr(obj, "Direction" + suffix, (pad, [edge]))
            setattr(obj, "Reversed" + suffix, reversed_edge != (i == 2 and f["reverse_second"]))
            if not custom_grid:
                setattr(obj, "Mode" + suffix, "Spacing")
            setattr(obj, "Offset" + suffix, f[f"D{i}Spacing"])
            setattr(obj, "Occurrences" + suffix, count)
            if not custom_grid:
                setattr(obj, "Spacings" + suffix, [-1.] * (count - 1))
        obj.Refine = True
        self.body.Tip = obj
        if not self.recompute_ok(obj):
            raise ValueError(self.status_text(obj))
        seed.Visibility = False
        self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt", kind="two-direction linear pattern")

    # Both native layouts supply the two selected Pad edges and their orientation.
    a_native_corner_two_direction_pattern = a_native_linear_grid

    def a_native_grid_mirror(self, f):
        seed, datum = (self.made[name] for name in f["parents"])
        obj = self.body.newObject("PartDesign::Mirrored", "Mirrored")
        obj.Label = f["name"]
        obj.Originals = [seed]
        obj.MirrorPlane = (datum, [""])
        obj.Refine = True
        self.body.Tip = obj
        if not self.recompute_ok(obj):
            raise ValueError(self.status_text(obj))
        seed.Visibility = False
        datum.Visibility = False
        self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt", kind="mirror")

    def a_native_corner_pocket_mirror(self, f):
        self.a_native_grid_mirror(f)
        feature = self.made[f["name"]]
        feature.addProperty("App::PropertyBool", "GeometryPattern", "Source file",
                            "Mirror the source geometry without solving the feature again")
        feature.GeometryPattern = f["geometry_pattern"]

    def a_CirPattern(self, f):
        """Circular pattern: the axis is not in the export, so the origin axes and the axes of the
        shape's cylinders are tried, and the one that matches SolidWorks' shape is kept."""
        sets = self.seed_sets(f)
        n = int(f.get("TotalInstances") or 0)
        sp = f.get("Spacing")
        if not sp and n >= 2:
            # 2025 files: no Spacing record, but the pattern's angle dimension (D2, "5.54°") is the step
            # between instances (food_processor middle-gear: 65 teeth at 360/65, shaft gear: 78 teeth and
            # 4 ribs at 90°). Taken as unequal spacing of that step; a full turn when n steps make 360°.
            for d in f.get("dimensions") or ():
                if str(d.get("text", "")).endswith("°") and d.get("system_value"):
                    step = math.degrees(float(d["system_value"]))
                    if 0 < step <= 360.0:
                        f = dict(f, Spacing=math.radians(step) * 1000.0, EqualSpacing=False)
                        if abs(step * n - 360.0) < 1e-3 * n:
                            f["Spacing"] = math.radians(360.0 / n) * 1000.0
                        sp = f["Spacing"]
                    break
        empty = self.__dict__.get("_empty_in_file", set())
        if f.get("parents") and f["parents"][0] in empty:
            # its seed built nothing in the file (left out above): nothing to copy, nothing missing
            self.note(f["name"], "left out", kind="circular pattern",
                      reason="its seed %s built nothing in the file" % f["parents"][0])
            return
        if not sets or n < 2 or not sp:
            self.note(f["name"], "not rebuilt", kind="circular pattern", error="seeds, count or angle missing")
            return
        step = math.degrees(sp / 1000.0)          # the export scales every *Spacing by 1000
        total = step if f.get("EqualSpacing") else step * (n - 1)
        if f.get("EqualSpacing") and abs(step - 360.0) > 1e-6:
            total = step
        full = abs(total - 360.0) < 1e-6 or (not f.get("EqualSpacing") and abs(step * n - 360.0) < 1e-6)
        axes = []
        for d in (V(0, 0, 1), V(0, 1, 0), V(1, 0, 0)):
            axes.append((V(), d))
        tip = self.tip_shape()
        if tip is not None:
            for fc in tip.Faces:
                if isinstance(fc.Surface, Part.Cylinder):
                    a = (V(fc.Surface.Center), V(fc.Surface.Axis))
                    if not any((a[0] - b[0]).cross(a[1]).Length < 1e-6 and abs(abs(a[1].dot(b[1])) - 1) < 1e-9
                               for b in axes):
                        axes.append(a)
                if len(axes) >= 9:
                    break
        # r46: a full turn of equal steps is the same pattern either way round: no Reversed copy
        # (middle-gear 65 teeth: each variant took ~74 s, and 3 of 18 fitted in the budget)
        revs = (False,) if full else (False, True)
        if not f.get("EqualSpacing"):
            one = step
        else:
            one = 360.0 / n if full else total / max(n - 1, 1)
        variants = self._without_turn_invariant_seeds(f["name"], sets, axes, revs, one)
        self._pattern_rest = []
        variants = self.rank_pattern_axes(variants, one)
        rest, self._pattern_rest = self._pattern_rest, []

        def make(var):
            seeds, (pt, d), rev = var
            ln = self.body.newObject("PartDesign::Line", "PatternAxis")
            ln.MapMode = "Deactivated"
            ln.Placement = App.Placement(pt, App.Rotation(V(0, 0, 1), d))
            ln.Visibility = False
            m = self.body.newObject("PartDesign::PolarPattern", "Feature")
            m.Label = f["name"]
            m.Originals = seeds
            m.Axis = (ln, [""])
            m.Angle = 360.0 if full else total
            m.Occurrences = n
            m.Reversed = rev
            # r46: the variant search scores by volume only, so Refine (a slow face merge on 65-78 teeth)
            # waits for the winner
            m.Refine = not getattr(self, "_searching", False)
            if not m.Refine:
                self.__dict__.setdefault("_refine_after", set()).add(m.Name)
            return m
        before = self.mismatch(self.tip_shape())
        base_tip = self.body.Tip
        obj, err, var = self.try_variants(f["name"], make, variants)
        if rest and (obj is None or err > before - max(1e-6, 1e-4 * self.ref_vol)):
            # r52: shaft gear insert "copy grip ribs" (24 ribs): the ribs reach into the insert, so every axis
            # kept the turned rib inside the part and the ranking kept two wrong ones (29.273% -> 29.273%,
            # opened imported; A2 searched all and matched at 0 %). The others are tried before giving up.
            if obj is not None:
                self._drop_new(set(o.Name for o in self.doc.Objects) - {obj.Name}, base_tip)
                self.cleanup_datums()
            obj, err, var = self.try_variants(f["name"], make, rest)
        self.cleanup_datums()
        if not self.keep_if_better(f, obj, err, before, "circular pattern"):
            return
        if obj is not None:
            self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="circular pattern", mismatch=self.pct(err))

    PATTERN_RANK_KEEP = 2

    def _without_turn_invariant_seeds(self, name, sets, axes, revs, step_deg):
        """sgpattern r1: the (seeds, axis, reversed) variants of a circular pattern, without the seeds that one
        step about the axis leaves where they were (a disc on its own axis): their copies coincide, so they add
        nothing, but FreeCAD still fuses every copy (shaft gear "tooth copies": 78 coincident gear discs, about
        160-230 s for one variant, and the tree ran out of time). A set left empty is dropped; sets that become
        equal are tried once. Nothing changes when every variant would be dropped.
        FW_PATTERN_SKIP_INVARIANT=0 = the old variants."""
        every = [(s_, a, r) for s_ in sets for a in axes for r in revs]
        if os.environ.get("FW_PATTERN_SKIP_INVARIANT", "1") == "0":
            return every
        cache = {}

        def still(o, pt, d):
            key = (o.Name, round(pt.x, 6), round(pt.y, 6), round(pt.z, 6), round(d.x, 9), round(d.y, 9), round(d.z, 9))
            if key not in cache:
                cache[key] = False
                try:
                    tool = _tool_of(o)
                    if tool is not None and tool.Solids and abs(tool.Volume) > 1e-9:
                        turned = tool.copy()
                        turned.rotate(pt, d, step_deg)
                        a, b = tool.BoundBox, turned.BoundBox
                        tol = 1e-6 * max(a.DiagonalLength, 1.0)
                        if all(abs(x - y) <= tol for x, y in zip(
                                (a.XMin, a.YMin, a.ZMin, a.XMax, a.YMax, a.ZMax),
                                (b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax))):
                            same = tool.common(turned).Volume
                            cache[key] = abs(same - tool.Volume) <= 1e-6 * abs(tool.Volume)
                except Exception:
                    cache[key] = False
            return cache[key]

        out, seen, dropped = [], set(), set()
        for s_ in sets:
            for a in axes:
                pt, d = a
                kept = [o for o in s_ if not still(o, pt, d)]
                dropped.update(o.Label for o in s_ if o not in kept)
                key = (tuple(o.Name for o in kept), id(a))
                if not kept or key in seen:
                    continue
                seen.add(key)
                out.extend((kept, a, r) for r in revs)
        if not out:
            return every
        if dropped:
            self.note(name, "pattern seeds left out", kind="circular pattern",
                      seeds=sorted(dropped), why="one step about the axis leaves them where they are")
        return out

    def rank_pattern_axes(self, variants, step_deg):
        """r46: order circular-pattern variants (seeds, axis, reversed) by a cheap test instead of
        building each one (a 65-tooth PolarPattern is ~74 s per build). Each seed's added or removed
        tool (AddSubShape) is turned one step about the axis; points inside it should land inside the
        file's shape for a boss and outside it for a cut. Variants whose score is within 0.15 of the best
        come first and, when the best fits at least 80 % of the points, only the best PATTERN_RANK_KEEP are
        kept; otherwise all are kept in score order. FW_PATTERN_RANK=0 turns it off."""
        if os.environ.get("FW_PATTERN_RANK", "1") == "0" or self.ref is None or len(variants) < 2:
            return variants
        try:
            ref = self.ref
            scored = []
            cache = {}
            for idx, var in enumerate(variants):
                seeds, (pt, d), rev = var
                key = (tuple(o.Name for o in seeds), round(pt.x, 6), round(pt.y, 6), round(pt.z, 6),
                       round(d.x, 9), round(d.y, 9), round(d.z, 9), rev)
                if key not in cache:
                    cache[key] = self._pattern_fit(seeds, pt, d, -step_deg if rev else step_deg, ref)
                scored.append((cache[key], idx, var))
            if all(sc is None for sc, _i, _v in scored):
                return variants
            scored.sort(key=lambda t: (-(t[0] if t[0] is not None else -1.0), t[1]))
            top = scored[0][0] or 0.0
            if top < 0.8:
                return [v for _sc, _i, v in scored]
            keep = [v for sc, _i, v in scored if sc is not None and sc >= top - 0.15][:self.PATTERN_RANK_KEEP]
            if keep:
                # r52: the rest, best first, are tried when the kept ones do not bring the shape closer
                self._pattern_rest = [v for _sc, _i, v in scored if not any(v is k for k in keep)]
            return keep or variants
        except Exception:
            return variants

    def _pattern_fit(self, seeds, pt, d, step_deg, ref):
        """Share of sample points of the seeds' tools, turned step_deg about (pt, d), that fall on the
        right side of ref (inside for an added tool, outside for a removed one). None: no tool."""
        good = total = 0
        rot = App.Rotation(d, step_deg)
        bb = ref.BoundBox
        for o in seeds:
            tool = _tool_of(o)
            if tool is None or not tool.Solids:
                continue
            removed = any(k in o.TypeId for k in ("Pocket", "Subtractive", "Groove", "Hole"))
            for sol in tool.Solids[:4]:
                c = sol.CenterOfMass
                pts = [c] + [c + (v.Point - c) * 0.6 for v in sol.Vertexes[:24]]
                pts = [p for p in pts if sol.isInside(p, 1e-6, False)][:12]
                size = max([(v.Point - c).Length for v in sol.Vertexes[:24]] or [0.0])
                if (pt + rot.multVec(c - pt) - c).Length < 0.5 * size:
                    total += len(pts)  # an axis through the seed turns it onto itself: proves nothing
                    continue
                for p in pts:
                    q = pt + rot.multVec(p - pt)
                    inside = ref.isInside(q, 1e-6, True)
                    if removed:
                        # a cut lands outside the shape almost anywhere: count it only inside the shape's box
                        good += (not inside) and (bb.XMin <= q.x <= bb.XMax and bb.YMin <= q.y <= bb.YMax
                                                  and bb.ZMin <= q.z <= bb.ZMax)
                    else:
                        good += inside
                    total += 1
        return good / total if total else None

    def faces_matching(self, pts, tol=1e-3):
        shape = self.tip_shape()
        out = []
        if shape is None:
            return out
        for p in pts:
            v = Part.Vertex(V(*p))
            for i, fc in enumerate(shape.Faces):
                if fc.distToShape(v)[0] < tol:
                    out.append("Face%d" % (i + 1))
                    break
        return out

    def a_shell(self, f):
        """Build the standalone Shell whose one cap identity was decoded."""
        selected = f.get("native_cylinder_shell")
        if not selected and f.get("thickness") and not f.get("faces"):
            # no decoded cap and no removed faces (food_processor drive shaft plate, 2017-era file): search
            # the removed faces against the stored solid, as for 2025 shells
            return self.a_Shell(dict(f, face_search=True))
        if not selected:
            raise ValueError("No authenticated native Shell face selector")
        pad = self.made.get(f["parents"][0])
        if pad is None or pad != self.body.Tip or pad.TypeId != "PartDesign::Pad":
            raise ValueError("The Shell's original Pad did not rebuild")
        shape = pad.Shape
        base = Part.makeCylinder(10, 15)
        if len(shape.Solids) != 1 or len(shape.Faces) != 3 or not shape.isValid() or not shape.isClosed() or (
                shape.cut(base).Volume + base.cut(shape).Volume >= 1e-8):
            raise ValueError("The preceding Pad does not match the measured cylinder")
        centre = V(*selected["point"])
        if (centre - V(0, 0, 15)).Length >= 1e-7:
            raise ValueError("The decoded removed cap is not on the measured Pad end")
        point = Part.Vertex(centre)
        faces = [f"Face{index}" for index, face in enumerate(shape.Faces, 1)
                 if isinstance(face.Surface, Part.Plane) and (face.CenterOfMass - centre).Length < 1e-7
                 and face.distToShape(point)[0] < 1e-7 and abs(face.Area - math.pi * 100) < 1e-7]
        if len(faces) != 1 or not selected["reversed"]:
            raise ValueError("The native selector did not bind one inward Shell cap")
        feature = self.body.newObject("PartDesign::Thickness", "Feature")
        feature.Label = f["name"]
        feature.Base = (pad, faces)
        feature.Value = f["thickness"]
        feature.Reversed = True
        feature.Join = "Intersection"
        if not self.recompute_ok(feature):
            raise ValueError(self.status_text(feature))
        result = feature.Shape
        if (len(result.Solids) != 1 or len(result.Faces) != 5 or not result.isValid() or not result.isClosed()
                or result.cut(self.ref).Volume + self.ref.cut(result).Volume >= 1e-8):
            raise ValueError("The editable Shell does not match the stored native solid")
        self.body.Tip = feature
        pad.Visibility = False
        self.made[f["name"]] = feature
        self.note(f["name"], "rebuilt", kind="shell", selected=faces[0], inward=True)

    def a_Shell(self, f):
        faces = self.faces_matching(f.get("faces") or [])
        base = self.body.Tip
        choices = [faces] if faces else []
        off = []
        if not faces and f.get("face_search") and base is not None and self.tip_shape() is not None:
            # sw2025-features: removed faces not decoded; try one or two planar faces
            single = self.planar_face_candidates(self.tip_shape(), 10)
            choices = [[a] for a in single] + [[a, b] for i, a in enumerate(single) for b in single[i + 1:8]]
            off = self.shell_open_faces(self.tip_shape(), f["thickness"])
            if off and off not in choices:
                choices.insert(0, off)
        if not choices or base is None or not f.get("thickness"):
            self.note(f["name"], "not rebuilt", kind="shell", error="removed faces not found")
            return

        def make(var):
            rev, join, chosen = var[:3]
            o = self.body.newObject("PartDesign::Thickness", "Feature")
            o.Label = f["name"]
            o.Base = (base, chosen)
            o.Value = f["thickness"]
            o.Reversed = rev
            o.Join = join
            if len(var) > 3 and "Intersection" in o.PropertiesList:
                o.Intersection = var[3]
            return o
        if f.get("open_faces") and self._shell_named(f, make):
            return
        joins = ("Intersection", "Arc") if faces else ("Intersection",)
        rev_first = (False, True) if faces else (True, False)  # SOLIDWORKS shells inward by default
        variants = [(r, j, c) for c in choices for j in joins for r in rev_first]
        if not faces and off:
            # OCC thickness on swept tubes may need the "Arc" join: try it for the off-surface set too
            variants += [(r, "Arc", off) for r in rev_first]
            variants += [(r, j, off, True) for j in ("Intersection", "Arc") for r in rev_first]
        if not faces and off and _syr_switch("FW_SHELL_OPEN_FIRST", "ShellOpenFirst"):
            # The stored solid has nothing near the faces in off: the Shell opened them, or a later feature cut them away.
            # One that opens a face whose wall the stored solid has lacks that wall. So those that open faces of off come
            # first, and the others only when none of these comes near it (base plate: 56 Shells tried for one feature)
            before, stands = self.mismatch(self.tip_shape()), {}
            faces_now = {"Face%d" % (i + 1): face for i, face in enumerate(self.tip_shape().Faces)}
            asked = set(n for v in variants for n in v[2])
            asked.update(sorted(faces_now, key=lambda n: -faces_now[n].Area)[:20])     # they tell on which side the walls are
            for name in asked - set(off):
                for inward in (True, False):
                    stands[name, inward] = self._wall_stands(faces_now[name], f["thickness"], inward)
            sides = [sum(part for (_n, inward), part in stands.items() if inward is way) for way in (True, False)]
            first = [v for v in variants if v[2] and (set(off) <= set(v[2]) or set(v[2]) <= set(off))
                     and sides[not v[0]] > 0.3 * sides[bool(v[0])] and not any(stands.get((n, v[0]), 0.0) > 0.25 for n in v[2])]
            obj, err, var = self.try_variants(f["name"], make, self._shells_in_time(f, first)[0]) if first else (None, 0, None)
            if obj is None or not err < 0.25 * before:      # (0.16 for the base plate, 0.12 and 0.001 for others)
                was = (err, variants.index(var), var) if obj is not None else None
                if was:
                    self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj), obj.BaseFeature)
                rest = self._shells_in_time(f, [v for v in variants if v not in first])[0]
                obj, err, var = self.try_variants(f["name"], make, rest)
                if was and (obj is None or was[:2] < (err, variants.index(var))):       # the first ones were better after all
                    if obj is not None:
                        self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj), obj.BaseFeature)
                    obj, err, var = self.try_variants(f["name"], make, [was[2]])
        else:
            obj, err, var = self.try_variants(f["name"], make, self._shells_in_time(f, variants)[0])
        bored = None
        if not faces and f.get("face_search") and (obj is None or err > 1e-3 * self.ref_vol):
            self._bore_took = False
            bored = self.tube_bore(f, base, err, obj)
            if bored is not None:
                obj, err = bored
            elif obj is not None and (self._bore_took or os.environ.get("FW_SHELL_NO_DUP") == "0"):
                # r125: only when tube_bore really took it out (drive shaft plate: no sweeps, tube_bore returned
                # at once and a second "plate shell" Thickness was made next to the first)
                # tube_bore took the Thickness out to try the bore on the same base: put it back
                obj = make(var)
                if self.body.Tip != obj:
                    self.body.Tip = obj
                self.recompute_ok(obj)
        opened = None
        if (obj is not None and not faces and off and bored is None and var is not None and var[2] != off
                and _syr_switch("FW_SHELL_OPEN_CAPS", "ShellOpenCaps")):
            opened = self.shell_open_caps(f, obj, err, [n for n in off if n not in var[2]], var[2])
            if opened is not None:
                obj, err = opened
        if obj is not None:
            self.made[f["name"]] = obj
        extra = {"tube_bore": True} if bored is not None else {}
        if opened is not None:
            extra = {"open_caps": True}
        elif not faces and off and bored is None:
            extra = {"open_faces": len(off), "open_faces_used": var is not None and var[2] == off}
            if not extra["open_faces_used"]:
                errs = [e for e in self.variant_errors if str(off) in e]
                if errs:
                    extra["open_faces_error"] = errs[0][-160:]
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="shell", mismatch=self.pct(err), **extra)

    def _shell_named(self, f, make):
        """Build the Shell open at the faces the file names. False when one isn't found or the solid gets worse."""
        from . import open_faces
        try:
            chosen = open_faces.faces_for(self, f)
        except Exception as exc:
            self.note(f["name"], "named open faces failed", error="%s: %s" % (type(exc).__name__, exc))
            return False
        if not chosen:
            self.note(f["name"], "named open faces not found")
            return False
        before = self.mismatch(self.tip_shape())
        plain_make, multishell = make, self._swstyle("multishell")

        def make(var):
            o = plain_make(var)
            if multishell is not None:
                multishell.keep_as_saved(o, False)
            return o
        inward = open_faces.inward(self, f)
        ways = (True, False) if inward is None else (inward,)
        plain, lost, obj = [(r, j, chosen) for j in ("Intersection", "Arc") for r in ways], [], None
        if ways == (True,) and multishell is not None and self._round_as_thick(f["thickness"]):
            # FreeCAD can't move a round in by its own radius, FreeWorks' own Shell can (model mania 2006)
            obj, err, var = self.try_variants(f["name"], lambda var: self._own_shell(f, *var), [(True, chosen)])
        if obj is None:
            plain, lost = self._shells_in_time(f, plain)
            obj, err, var = self.try_variants(f["name"], make, plain)
        if obj is None:         # OCC's other way of joining the walls (PIPE CONNECTOR)
            across, _lost = self._shells_in_time(f, [(r, j, chosen, True) for j in ("Intersection", "Arc") for r in ways])
            obj, err, var = self.try_variants(f["name"], make, across)
        ways = [r for r in ways if r not in [way[0] for way in lost]]       # FreeWorks' own Shell asks FreeCAD for the same first
        broken = (err, var) if obj is not None and not obj.Shape.isValid() else None    # AX-122B: no Fillet can follow
        if (obj is None or broken) and ways and os.environ.get("FW_OWN_SHELL") != "0":
            if broken:
                self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj), obj.BaseFeature)
            obj, err, var = self.try_variants(f["name"], lambda var: self._own_shell(f, *var), [(r, chosen) for r in ways])
            if obj is None and broken:
                err, var = broken
                obj = make(var)
                self.recompute_ok(obj)
        if obj is None or not err < before:
            self.note(f["name"], "named open faces not used", faces=chosen, errors=self.variant_errors[:4], mismatch=self.pct(err))
            if obj is not None:
                self._drop_new(set(o.Name for o in self.doc.Objects) - self.new_names(obj), obj.BaseFeature)
            return False
        if obj.TypeId == "PartDesign::Thickness" and multishell is not None:
            multishell.keep_as_saved(obj, True)
        self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt", kind="shell", mismatch=self.pct(err), named=chosen, inward=bool(var[0]),
                  told=inward is not None)
        return True

    def _round_as_thick(self, thickness):
        """Whether the last feature is a Fillet with the radius of this wall."""
        tip = self.body.Tip
        return os.environ.get("FW_OWN_SHELL") != "0" and tip.TypeId == "PartDesign::Fillet" \
            and abs(tip.Radius.Value - thickness) < 1e-6

    SHELL_WAIT = 60.0

    def _shells_in_time(self, f, ways):
        """Those of ways (inward, join, open faces[, Intersection]) that FreeCAD can make, and those from which it does not
        come back, see shell_in_time. FW_SHELL_TRIAL=0: all of them, untried."""
        from . import shell_in_time
        tried = None
        if ways and os.environ.get("FW_SHELL_TRIAL") != "0" and not self.over_budget():
            tried = shell_in_time.holding(self.body.Tip.Shape, f["thickness"], ways, self.SHELL_WAIT)
        if tried is None:
            return ways, []
        if tried[1]:
            self.note(f["name"], "shells given up", kind="shell", ways=[str(way) for way in tried[1]])
        return tried

    def _own_shell(self, f, inward, chosen):
        """The Shell that FreeWorks' own page makes where FreeCAD's Thickness can't: AX-122A's walls are thicker than the
        room between its outline and its bores, and Thickness only makes shells with one new face for each old one."""
        from swstyle import multishell
        base = self.body.Tip
        o = multishell.new(self.body)
        o.Label = f["name"]
        o.Base = (base, chosen)
        o.Value = f["thickness"]
        o.Reversed = inward
        o.SharpCorners = True
        return o

    def tube_bore(self, f, base, err, obj):
        """A shell of round tubes swept along paths, open at the tube ends (CrutchPart2: two D20 sweeps,
        4 mm wall, three open end caps). OCC Thickness does not manage it, but the result is each sweep's
        circle shrunk by the wall, swept along the same path and cut away. Tried on the same base as the
        Thickness and kept only when closer to the stored solid; returns (last cut, mismatch) or None.
        Takes obj (the Thickness found, if any) out first; the caller rebuilds it on None."""
        t = f.get("thickness") or 0.0
        sweeps = [g for g in self.tree["features"] if g.get("circular_profile") and g.get("kind") == "sweep"
                  and g.get("type") != "SweepCut" and g["name"] in self.made and not g.get("suppressed")]
        if not sweeps or t <= 0 or base is None:
            return None
        paths = []
        for g in sweeps:
            p = self.made.get((g.get("parents") or [None])[0])
            if p is None or p.TypeId != "Sketcher::SketchObject" or g["circular_profile"] / 2 - t <= 1e-6:
                return None
            paths.append((g, p))
        if obj is not None:
            self._remove(obj)
            self._bore_took = True
        self.body.Tip = base
        before = set(o.Name for o in self.doc.Objects)
        last, new = None, float("inf")
        try:
            for g, p in paths:
                self.doc.recompute()
                sk = self.circular_sweep_profile(dict(g, name="%s bore (%s)" % (f["name"], g["name"]),
                                                      circular_profile=g["circular_profile"] - 2 * t), p)
                o = self.body.newObject("PartDesign::SubtractivePipe", "Feature")
                o.Label = "%s bore (%s)" % (f["name"], g["name"])
                o.Profile = sk
                o.Spine = (p, ["Edge%d" % (i + 1) for i in range(len(p.Shape.Edges))])
                o.Transition = getattr(self.made[g["name"]], "Transition", "Transformed")
                o.Refine = True
                if not self.recompute_ok(o):
                    raise ValueError(self.status_text(o))
                last = o
            new = self.mismatch(last.Shape)
        except Exception as exc:
            self.note(f["name"], "tube bore not kept", error=str(exc)[:150])
            last = None
        if last is not None and new < err - max(1e-9, 1e-6 * self.ref_vol):
            last.Label = f["name"]
            self.note(f["name"], "tube bore", sweeps=[g["name"] for g, _p in paths], wall=t,
                      mismatch_thickness=self.pct(err))
            return last, new
        if last is not None:
            self.note(f["name"], "tube bore not kept", mismatch=self.pct(new), mismatch_thickness=self.pct(err))
        self._drop_new(before, base)
        self.body.Tip = base
        return None

    def shell_open_caps(self, f, obj, err, rest, used):
        """syringe1: OCC Thickness fails when a round tip's end face is removed with the base face, so the
        Shell is made with the faces that work and each other open planar end face is cut through as
        SOLIDWORKS leaves it: the cavity's round end cap (one thickness inside the face) cut out to past the
        face, a cone that follows the cavity wall. Kept only when closer to the stored solid; (tip, err) or None."""
        import Part
        t = float(f.get("thickness") or 0.0)
        base = obj.BaseFeature if hasattr(obj, "BaseFeature") else None
        try:
            tip_before = obj.Base[0].Shape if obj.Base else None
        except Exception:
            tip_before = None
        trace = os.environ.get("FW_SHELL_CAPS_TRACE") == "1"   # refvolume r1: debug notes only on request
        if trace:
            self.note(f["name"], "open caps", kind="shell", rest=str(rest), used=str(used), base_ok=tip_before is not None)
        if t <= 0 or tip_before is None:
            return None
        shell = obj.Shape
        last = obj
        best = err
        made = []
        for name in rest:
            try:
                face = tip_before.getElement(name)
                if face.Surface.__class__.__name__ != "Plane":
                    continue
                n = face.normalAt(0, 0)
                p0 = face.CenterOfMass
                caps = [g for g in shell.Faces if g.Surface.__class__.__name__ == "Plane"
                        and abs(abs(g.normalAt(0, 0).dot(n)) - 1) < 1e-6 and abs((g.CenterOfMass - p0).dot(n) + t) < 1e-4 * max(1.0, t) + 1e-6]
                if len(caps) != 1 or len(caps[0].Edges) != 1 or not hasattr(caps[0].Edges[0].Curve, "Radius"):
                    if trace:
                        self.note(f["name"], "open cap skipped", kind="shell", face=name, caps=len(caps))
                    continue
                cap = caps[0]
                r = cap.Edges[0].Curve.Radius
                c = cap.Edges[0].Curve.Location
                walls = [g for g in shell.ancestorsOfType(cap.Edges[0], Part.Face) if not g.isSame(cap)]
                ang = abs(getattr(walls[0].Surface, "SemiAngle", 0.0)) if walls else 0.0
                h = 1.5 * t
                # the wall narrows towards the open face when the outside does (draft): follow it
                o_axis = walls[0].Surface.Axis if walls and hasattr(walls[0].Surface, "Axis") else n
                apex_side = getattr(walls[0].Surface, "Apex", None) if walls else None
                shrink = apex_side is not None and (apex_side - c).dot(n) > 0
                r2 = r - h * math.tan(ang) if shrink else r + h * math.tan(ang)
                cone = self.body.newObject("PartDesign::SubtractiveCone", "Feature")
                cone.Label = f["name"] + " open"
                cone.Radius1 = r
                cone.Radius2 = max(r2, 1e-3)
                cone.Height = h
                cone.MapMode = "Deactivated"
                cone.Placement = App.Placement(c, App.Rotation(V(0, 0, 1), n))
                ok_ = self.recompute_ok(cone)
                e2 = self.mismatch(cone.Shape) if ok_ else float("inf")
                # the boolean score is unreliable on OCCT 8 for a 2 mm3 cut (it went up 0.1 % for a cut that is
                # all extra): sampled points of the cut, the stored solid must be empty there
                empty = self._cut_empty_in_ref(Part.makeCone(r, max(r2, 1e-3), h, c, n)) if ok_ else 0.0
                if trace:
                    self.note(f["name"], "open cap tried", kind="shell", face=name, r=round(r, 4), r2=round(r2, 4),
                              ok=ok_, mismatch=self.pct(e2) if ok_ else "-", before=self.pct(best), empty=round(empty, 3))
                if ok_:
                    if empty >= 0.95:
                        best = min(best, e2)
                        best, last = e2, cone
                        made.append(cone)
                        continue
                self.body.removeObject(cone)
                self.doc.removeObject(cone.Name)
                self.body.Tip = last
            except Exception as exc:
                self.note(f["name"], "open cap error", kind="shell", face=name, error=str(exc)[:160])
                # merge point: a cone that raised (drive shaft plate: "creation of cone failed") stayed in the body
                # as its tip, so the part went from exact to 39.7 % off. Taken out again, the tip put back.
                stray = locals().get("cone")
                if stray is not None and stray not in made:
                    try:
                        self.body.removeObject(stray)
                        self.doc.removeObject(stray.Name)
                    except Exception:
                        pass
                try:
                    self.body.Tip = last
                except Exception:
                    pass
            cone = None
        if not made:
            self.body.Tip = obj
            return None
        self.body.Tip = last
        return last, best

    def _cut_empty_in_ref(self, tool, n=400):
        """Share of points inside tool (what a cut takes away, model coordinates) where the stored solid has
        no material."""
        import random
        try:
            bb = tool.BoundBox
            rnd = random.Random(7)
            inside = empty = 0
            for _ in range(20 * n):
                p = V(rnd.uniform(bb.XMin, bb.XMax), rnd.uniform(bb.YMin, bb.YMax), rnd.uniform(bb.ZMin, bb.ZMax))
                if not tool.isInside(p, 1e-7, False):
                    continue
                inside += 1
                if not self.ref.isInside(p, 1e-6, False):
                    empty += 1
                if inside >= n:
                    break
            return empty / inside if inside else 0.0
        except Exception:
            return 0.0

    def _wall_stands(self, face, thickness, inward):
        """The share of the points looked at where the stored solid has a wall behind the face (inward), or in front of it."""
        u0, u1, v0, v1 = face.ParameterRange
        there = seen = 0
        way = -0.5 * thickness if inward else 0.5 * thickness
        for i in range(1, 5):
            for j in range(1, 5):
                u, v = u0 + (u1 - u0) * i / 5.0, v0 + (v1 - v0) * j / 5.0
                try:
                    if face.isPartOfDomain(u, v):
                        there += self.ref.isInside(face.valueAt(u, v) + face.normalAt(u, v) * way, 1e-6, True)
                        seen += 1
                except Exception:           # no normal at a cone's tip
                    continue
        return there / seen if seen else 0.0

    def shell_open_faces(self, shape, thickness, limit=12):
        """Faces of the unshelled solid that the stored solid has no surface near: those are the
        faces the shell removed (CrutchPart2: three end caps, none of them a single planar pick)."""
        if shape is None or self.ref is None or self.ref.isNull():
            return []
        surface = _ref_surface(self.ref)
        out = []
        for i, face in enumerate(shape.Faces):
            try:
                c = face.CenterOfMass
                u0, u1, v0, v1 = face.ParameterRange
                q = face.valueAt((u0 + u1) / 2, (v0 + v1) / 2)
                pts = [p for p in (c, q) if face.isInside(p, 1e-4, True)] or [q]
                if all(surface.distToShape(Part.Vertex(p))[0] > 0.5 * thickness for p in pts):
                    out.append("Face%d" % (i + 1))
            except Exception:
                continue
        return out if 0 < len(out) <= limit and len(out) < len(shape.Faces) else []

    def a_draft(self, f):
        if not f.get("native_draft"):
            self.note(f["name"], "not rebuilt", kind=f["type"])
            return
        from .native_draft import build
        build(self, f)

    def a_Draft(self, f):
        faces = self.faces_matching(f.get("faces") or [])
        base = self.body.Tip
        nt = f.get("neutral") or {}
        if not faces or base is None or f.get("angle") is None:
            self.note(f["name"], "not rebuilt", kind="draft", error="draft faces not found")
            return
        neutral = []
        if nt.get("point"):
            neutral = self.faces_matching([nt["point"]])
        planes = []
        if neutral:
            planes.append((base, neutral))
        if nt.get("normal") and nt.get("point"):
            dp = self.body.newObject("PartDesign::Plane", "DraftPlane")
            dp.MapMode = "Deactivated"
            dp.Placement = App.Placement(V(*nt["point"]), App.Rotation(V(0, 0, 1), V(*nt["normal"])))
            dp.Visibility = False
            self.body.Tip = base
            planes.append((dp, [""]))
        if not planes:
            self.note(f["name"], "not rebuilt", kind="draft", error="neutral plane not found")
            return

        def make(var):
            pl, rev = var
            o = self.body.newObject("PartDesign::Draft", "Feature")
            o.Label = f["name"]
            o.Base = (base, faces)
            o.NeutralPlane = pl
            o.Angle = math.degrees(f["angle"])
            o.Reversed = rev
            return o
        obj, err, var = self.try_variants(f["name"], make, [(p, r) for p in planes for r in (False, True)])
        if obj is not None:
            self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="draft", mismatch=self.pct(err))

    def a_loft(self, f):
        if f.get("native_loft_profiles") or f["type"] in ("Blend", "BlendCut"):
            self.a_Blend(f)
        else:
            self.note(f["name"], "not rebuilt", kind="loft", error="native profile selections are unresolved")

    def a_Blend(self, f):
        """Loft through the selected profile sketches."""
        names = []
        for p in (f.get("loft_profiles") or f.get("parents", [])):
            if "<" in p and p.split("<")[0] in self.made and not getattr(self.made.get(p), "Geometry", None):
                # "Sketch28<2>": a contour of an earlier sketch used again (ValveTransparentPart2 Loft4 starts
                # from Sketch28's circle, which Boss-Extrude15 used first). A one-region sketch is that contour.
                base = self.made[p.split("<")[0]]
                if base.TypeId == "Sketcher::SketchObject" and len(self.sketch_regions(base)) == 1:
                    self.note(f["name"], "loft profile from the reused sketch", profile=p, sketch=p.split("<")[0])
                    p = p.split("<")[0]
            names.append(p)
        sks = [self.made[p] for p in names if p in self.made
               and self.made[p].TypeId == "Sketcher::SketchObject"]
        cut = f["type"] == "BlendCut"
        if f.get("loft_guides"):
            self.guided_loft(f, sks, cut)
            return
        if f.get("loft_profile_candidates") and self.loft_candidates(f, sks, cut):
            return
        if len(sks) == 1 and f.get("loft_face_profile"):
            self.loft_from_face(f, sks[0], cut)
            return
        if len(sks) < 2:
            self.note(f["name"], "not rebuilt", kind="loft", error="needs two profile sketches")
            return
        if f.get("native_loft_profiles") and len(f["parents"]) == 3:
            from .native_three_section_loft import RECIPE, ThreeSectionLoft

            if len(sks) != 3 or RECIPE not in f:
                self.note(f["name"], "not rebuilt", kind="loft", error="the three-profile spline is unverified")
                return
            obj = self.body.newObject("PartDesign::FeaturePython", "Loft")
            obj.Label = f["name"]
            ThreeSectionLoft(obj, sks, f[RECIPE])
            if not self.recompute_ok(obj):
                self.note(f["name"], "failed", kind="loft", error="the three-profile loft did not recompute")
                return
            self.made[f["name"]] = obj
            self.note(f["name"], "rebuilt", kind="loft", mismatch=self.pct(self.mismatch(obj.Shape)))
            return
        if "native_off_axis_loft" in f:
            from .native_off_axis_loft import OffAxisLoft

            lower, upper = sks
            obj = self.body.newObject("PartDesign::FeaturePython", "Loft")
            obj.Label = f["name"]
            OffAxisLoft(obj, lower, upper, f["native_off_axis_loft"])
            if not self.recompute_ok(obj):
                self.note(f["name"], "failed", kind="loft", error="the off-axis loft did not recompute")
                return
            self.made[f["name"]] = obj
            self.note(f["name"], "rebuilt", kind="loft", mismatch=self.pct(self.mismatch(obj.Shape)))
            return
        order = [o for o in self.doc.Objects if o in sks]

        def make(var):
            seq, ruled = var
            o = self.body.newObject("PartDesign::SubtractiveLoft" if cut else "PartDesign::AdditiveLoft", "Feature")
            o.Label = f["name"]
            o.Profile = seq[0]
            o.Sections = list(seq[1:])
            o.Ruled = ruled
            o.Refine = True
            return o
        if f.get("native_loft_profiles"):
            seqs = [sks]
        else:
            seqs = [order] if len(order) > 2 else [order, order[::-1]]
        # Two sections: ruled and smooth give the same solid; ruled first, so two coaxial circles give an
        # analytic cone that later fillets can round (CrutchPart4 Fillet4: one of its two rims failed on
        # the B-spline side face). A tie keeps the earlier variant.
        senses = (True, False) if len(sks) == 2 else (False, True)
        obj, err, var = self.try_variants(f["name"], make, [(q, r) for q in seqs for r in senses])
        if obj is not None:
            self.made[f["name"]] = obj
            if len(sks) == 2 and var is not None and var[1] and not cut:
                obj, err = self.loft_twist(f, obj, err, var[0])
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="loft", mismatch=self.pct(err))

    def guided_loft(self, f, sks, cut):
        """A loft along guide curves, as the file names them: FreeWorks' own Loft (swstyle/guideloft.py)."""
        self.doc.recompute()            # the Shape of a sketch is empty until then
        guides, problem = [], ""
        for name, count in f["loft_guides"]:
            sketch = self.made.get(name)
            edges = sketch.Shape.Edges if sketch is not None and sketch.TypeId == "Sketcher::SketchObject" else []
            wires = [Part.Wire(chain) for chain in Part.sortEdges(edges)] if edges else []
            if len(wires) != count or any(wire.isClosed() for wire in wires):
                problem = "its guide curves are not clear"
            guides.append((sketch, ["Edge%d" % (i + 1) for i in range(len(edges))], wires))
        if len(sks) != 2 or problem:
            self.note(f["name"], "not rebuilt", kind="loft", error=problem or "needs two profile sketches")
            return
        gap = max(wire.distToShape(sketch.Shape)[0] for sketch in sks for guide in guides for wire in guide[2])
        if gap > 0.05 * min(sketch.Shape.Length for sketch in sks):
            self.note(f["name"], "not rebuilt", kind="loft", error="a guide curve ends %.2f mm from a profile" % gap)
            return

        def setup(o, _var):
            o.addProperty("App::PropertyFloat", "FwGuideGap", "SWStyle", "", 4)
            o.FwGuideGap = max(1e-3, 1.001 * gap)
            o.Profiles = [(sketch, [""]) for sketch in sks]
            o.Guides = [guide[:2] for guide in guides]
            o.GuideInfluence = "To Next Guide"
            for used in sks + [guide[0] for guide in guides]:
                used.Visibility = False
        self._sf_run(f, "loft", self._sf_feature(f, "loftsweep", "CUT_LOFT" if cut else "LOFT", setup), [None])

    def loft_candidates(self, f, fixed, cut):
        """The reader names the profile it is sure of and lists the other possible ones
        (loft_profile_candidates: earlier unused sketches coaxial with and parallel to it, nearest first, and
        "face" for a body face). ValveTransparentPart2: Loft1 = Sketch34 + [Sketch32, face], Loft3 = Sketch55 +
        [Sketch32]. Every candidate is trial-built and the stored solid decides. False if nothing could be tried."""
        base = self.body.Tip
        variants = []
        if len(fixed) >= 2:
            variants += [("seq", tuple(fixed), r) for r in (True, False)]
        for c in f["loft_profile_candidates"]:
            if c == "face":
                if len(fixed) != 1 or base is None or self.tip_shape() is None:
                    continue
                normal = fixed[0].Placement.Rotation.multVec(V(0, 0, 1))
                for q in self.planar_face_candidates(self.tip_shape(), 12, normal):
                    variants += [("face", q, r) for r in (True, False)]
                continue
            sk = self.made.get(c)
            if sk is None or sk.TypeId != "Sketcher::SketchObject" or sk in fixed:
                continue
            seq = [o for o in self.doc.Objects if o in fixed or o is sk]
            variants += [("seq", tuple(seq), r) for r in (True, False)]
        if not variants:
            return False

        def make(var):
            kind, what, ruled = var
            o = self.body.newObject("PartDesign::SubtractiveLoft" if cut else "PartDesign::AdditiveLoft", "Feature")
            o.Label = f["name"]
            if kind == "face":
                o.Profile = (base, [what])
                o.Sections = list(fixed)
            else:
                o.Profile = what[0]
                o.Sections = list(what[1:])
            o.Ruled = ruled
            o.Refine = True
            return o
        obj, err, var = self.try_variants(f["name"], make, variants)
        if obj is None:
            self.note(f["name"], "failed", kind="loft", tried=len(variants), from_candidates=True)
            return True
        self.made[f["name"]] = obj
        start = var[1] if var[0] == "face" else var[1][0].Label
        if var[0] == "seq" and len(var[1]) == 2 and var[2] and not cut:
            obj, err = self.loft_twist(f, obj, err, list(var[1]))
        self.note(f["name"], "rebuilt", kind="loft", mismatch=self.pct(err), profile_from=start,
                  tried=len(variants))
        return True

    def _single_circle(self, sk):
        """(centre, unit axis, radius, seam point) of a sketch that is one full circle, else None."""
        try:
            edges = sk.Shape.Edges
            if len(edges) != 1 or not edges[0].isClosed() or not isinstance(edges[0].Curve, Part.Circle):
                return None
            c = edges[0].Curve
            return V(c.Center), V(c.Axis).normalize(), c.Radius, V(edges[0].Vertexes[0].Point)
        except Exception:
            return None

    def loft_twist(self, f, obj, err, seq):
        """A ruled loft between two coaxial circles is twisted in SOLIDWORKS when the circles' start points do
        not line up (CrutchPart4 Loft1: about 16 degrees, a ruled B-spline wall, not a cone; its R5 fillet then
        meets the base at r 14.414 where FreeCAD's cone gave 14.476). The twist is measured on the stored
        solid's ruled face between the two circles; the second sketch is turned about the axis so its seam
        sits that far round from the first one's. Kept only when the shape gets closer to the file."""
        a, b = (self._single_circle(k) for k in seq[:2])
        if a is None or b is None or self.ref is None:
            return obj, err
        axis = a[1]
        if abs(abs(axis.dot(b[1])) - 1) > 1e-9 or (b[0] - a[0]).cross(axis).Length > 1e-6:
            return obj, err

        def angle(p):
            v = p - a[0]
            v = v - axis * v.dot(axis)
            ref = a[3] - a[0]
            ref = ref - axis * ref.dot(axis)
            if v.Length < 1e-9 or ref.Length < 1e-9:
                return None
            return math.atan2(ref.cross(v).dot(axis), ref.dot(v))

        def on(p, c):
            v = p - c[0]
            h = v.dot(c[1])
            return abs(h) < 1e-4 and abs((v - c[1] * h).Length - c[2]) < 1e-4
        twists = []
        # g2-F15: the wall's ends may be cut back by later fillets (CrutchPart4 Fillet4/Fillet5), so its edges
        # are no longer on the circles; a straight ruling is then carried on to the two circle planes.
        extend = os.environ.get("FW_LOFT_TWIST_EXTEND", "1") != "0"
        for fc in self.ref.Faces:
            srf = fc.Surface
            if "BSpline" not in type(srf).__name__:
                continue
            try:
                u0, u1, v0, v1 = fc.ParameterRange
                rows = []
                for k in range(5):
                    u = u0 + (u1 - u0) * (k + 0.5) / 5
                    p, q = V(srf.value(u, v0)), V(srf.value(u, v1))
                    if extend and not (on(p, a) or on(p, b)):
                        p, q = self._ruling_ends(srf, u, v0, v1, a, b)
                        if p is None:
                            rows = []
                            break
                    if on(q, a) and on(p, b):
                        p, q = q, p
                    if not (on(p, a) and on(q, b)):
                        rows = []
                        break
                    ta, tb = angle(p), angle(q)
                    if ta is None or tb is None:
                        rows = []
                        break
                    rows.append(math.remainder(tb - ta, 2 * math.pi))
            except Exception:
                continue
            if rows and max(rows) - min(rows) < 1e-4:
                twists.append(sum(rows) / len(rows))
        twists = [t for t in twists if abs(t) > 1e-4]
        if not twists:
            return obj, err
        twist = twists[0]
        sk = seq[1]
        if getattr(sk, "MapMode", "Deactivated") != "Deactivated":
            return obj, err      # an attached sketch's placement is rewritten on recompute
        start = sk.Placement
        seam = angle(b[3]) or 0.0
        turn = math.degrees(twist - seam)
        base = obj.BaseFeature
        before = set(o.Name for o in self.doc.Objects)
        try:
            sk.Placement = App.Placement(V(), App.Rotation(axis, turn), b[0]).multiply(start)
            self.doc.recompute()
            new = self.mismatch(obj.Shape) if self.recompute_ok(obj) and obj.Shape.isValid() else float("inf")
        except Exception:
            new = float("inf")
        if new < err - max(1e-9, 1e-6 * self.ref_vol):
            self.note(f["name"], "loft twist from the stored solid", degrees=round(math.degrees(twist), 4),
                      mismatch_before=self.pct(err))
            return obj, new
        sk.Placement = start
        try:
            self.doc.recompute()
        except Exception:
            pass
        return obj, err

    @staticmethod
    def _ruling_ends(srf, u, v0, v1, a, b):
        """g2-F15: the straight line along v at u, carried to the planes of circles a and b (centre, axis,
        radius, seam); (point on a's plane, point on b's plane), or (None, None) when the line is not straight
        or not across the planes."""
        p, m, q = V(srf.value(u, v0)), V(srf.value(u, (v0 + v1) / 2)), V(srf.value(u, v1))
        d = q - p
        if d.Length < 1e-9:
            return None, None
        if ((m - p) - d * ((m - p).dot(d) / d.dot(d))).Length > 1e-5 * max(1.0, d.Length):
            return None, None
        axis = a[1]
        hp, hd = (p - a[0]).dot(axis), d.dot(axis)
        if abs(hd) < 1e-9:
            return None, None
        hb = (b[0] - a[0]).dot(axis)
        return p + d * ((0.0 - hp) / hd), p + d * ((hb - hp) / hd)

    def loft_from_face(self, f, sk, cut):
        """sw2025-features: a loft from a planar face of the body to one sketch. The face is not
        decoded, so the faces parallel to the sketch are tried and the stored solid decides."""
        base = self.body.Tip
        shape = self.tip_shape()
        if base is None or shape is None:
            self.note(f["name"], "not rebuilt", kind="loft", error="no body face to loft from")
            return
        normal = sk.Placement.Rotation.multVec(V(0, 0, 1))
        faces = self.planar_face_candidates(shape, 12, normal)
        if not faces:
            self.note(f["name"], "not rebuilt", kind="loft", error="no planar face parallel to the profile")
            return

        def make(var):
            face, ruled = var
            o = self.body.newObject("PartDesign::SubtractiveLoft" if cut else "PartDesign::AdditiveLoft", "Feature")
            o.Label = f["name"]
            o.Profile = (base, [face])
            o.Sections = [sk]
            o.Ruled = ruled
            o.Refine = True
            return o
        obj, err, var = self.try_variants(f["name"], make, [(q, r) for q in faces for r in (False, True)])
        if obj is not None:
            self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="loft", mismatch=self.pct(err),
                  **({"start_face": var[0]} if obj is not None else {}))

    def a_rib(self, f):
        """The SLDPRT reader's Rib (type "Feature", kind "rib": shaft gear "boss rib") gives the thickness only
        as the feature's D1 dimension and no direction; until r41 the kind matched no builder and the rib was
        "not rebuilt". Thickness from D1 (metres -> mm), both directions tried, then the Rib builder."""
        if not f.get("thickness"):
            dim = next((d for d in f.get("dimensions") or () if str(d.get("name", "")).startswith("D1@")
                        and d.get("system_value")), None)
            if dim is not None:
                f = dict(f, thickness=float(dim["system_value"]) * 1000.0)
        lean = next((d["system_value"] for d in f.get("dimensions") or () if str(d.get("name", "")).startswith("D3@")
                     and str(d.get("text", "")).endswith("\u00b0") and 0.0 < (d.get("system_value") or 0.0) < math.pi / 4), None)
        if lean is None or "EnableDraft" in f or os.environ.get("FW_RIB_DRAFT") == "0":
            return self.a_Rib(f)
        return self._drafted_rib(f, lean)

    def _drafted_rib(self, f, lean):
        """A Rib whose walls lean (AX-110C Rib1: 4 degrees). The file gives the angle; which way the walls lean and from
        where the thickness counts comes from the stored solid, once the side and direction are known."""
        base, before = self.body.Tip, set(o.Name for o in self.doc.Objects)
        rows = len(self.log)
        self.a_Rib(f)
        plain = self.made.get(f["name"])
        if plain is None or getattr(plain, "DraftOn", None) is None:
            return None
        found = (plain.ThicknessSide, plain.Flip, plain.ExtrusionDirection == "Normal")
        lines = sum(1 for edge in plain.Sketch.Shape.Edges if isinstance(edge.Curve, Part.Line))
        plain_off = self.mismatch(plain.Shape)
        del self.made[f["name"]], self.log[rows:]
        self._drop_new(before, base)
        self._rib_draft = [(outward, reference, index) for reference in ("At sketch plane", "At wall interface")
                           for index in range(min(max(lines, 1), 3)) for outward in (False, True)]
        try:
            self.a_Rib(dict(f, DraftAngle=lean, found=found))
        finally:
            self._rib_draft = None
        drafted = self.made.get(f["name"])
        if drafted is None or self.mismatch(drafted.Shape) >= plain_off:
            self.note(f["name"], "draft of the rib not found", kind="rib", angle=round(math.degrees(lean), 3))
            self.made.pop(f["name"], None)
            self._drop_new(before, base)
            return self.a_Rib(f)
        return None

    def a_Rib(self, f):
        """FreeWorks' own Rib (SWStyle_Rib) on the rib's open sketch; the side and fill direction
        are tried until the volume matches SolidWorks'."""
        sks = [self.made[p] for p in f.get("parents", []) if p in self.made
               and self.made[p].TypeId == "Sketcher::SketchObject"]
        if not sks or self.body.Tip is None or not f.get("thickness"):
            self.note(f["name"], "not rebuilt", kind="rib", error="no rib sketch or nothing to attach to")
            return
        rib = None
        why = []
        for name in ("swstyle.rib", "freeworks.rib", "SolidWorksStyle.swstyle.rib", "FreeWorks.swstyle.rib"):
            try:
                rib = __import__(name, fromlist=["RibFeature"])
                break
            except Exception as exc:
                # r113: say why (shaft gear "boss rib": "FreeCAD Rib not available" and nothing more)
                why.append("%s: %s: %s" % (name, type(exc).__name__, str(exc)[:120]))
                continue
        if rib is None:
            self.note(f["name"], "not rebuilt", kind="rib", error="FreeCAD Rib not available", why=why[:4])
            return
        sk = sks[0]
        normals = [bool(f.get("ExtrusionDirection"))] if "ExtrusionDirection" in f else [False, True]

        def make(var):
            side, flip, normal, *lean = var
            o = self.body.newObject(rib.TYPE, "Rib")
            rib.RibFeature(o)
            try:
                if App.GuiUp:
                    rib.RibView(o.ViewObject)
            except Exception:
                pass
            o.Label = f["name"]
            o.Sketch = sk
            o.Thickness = f["thickness"]
            o.ThicknessSide = side
            o.Flip = flip
            o.ExtrusionDirection = "Normal" if normal else "Parallel"
            if f.get("EnableDraft") and f.get("DraftAngle"):
                o.DraftOn = True
                o.DraftAngle = math.degrees(f["DraftAngle"])
                o.DraftOutward = bool(f.get("DraftOutward"))
            if lean:
                o.DraftOn, o.DraftAngle = True, math.degrees(f["DraftAngle"])
                o.DraftOutward, o.DraftReference, o.DraftReferenceIndex = lean
            sk.Visibility = False
            return o
        ways = [(sd, fl, nm) for nm in normals for sd in ("Both", "First", "Second") for fl in (False, True)]
        if self.__dict__.get("_rib_draft"):
            ways = [(*f["found"], *lean) for lean in self._rib_draft]
        obj, err, var = self.try_variants(f["name"], make, ways)
        if obj is not None:
            self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="rib", mismatch=self.pct(err))

    # FreeWorks' own SolidWorks features (swstyle): Dome, Variable Size Fillet, Wrap, Boundary
    @staticmethod
    def _swstyle(name):
        for pkg in ("swstyle", "freeworks"):
            try:
                return __import__("%s.%s" % (pkg, name), fromlist=["x"])
            except Exception:
                continue
        return None

    def _sf_feature(self, f, module, spec_name, setup):
        sf = self._swstyle("simplefeature")
        mod = self._swstyle(module)
        spec = getattr(mod, spec_name, None) if mod is not None else None
        if sf is None or spec is None:
            return None

        def make(var):
            o = self.body.newObject(spec.type, spec.internal)
            sf.Feature(o, spec)
            try:
                if App.GuiUp:
                    sf.View(o.ViewObject)
            except Exception:
                pass
            o.Label = f["name"]
            setup(o, var)
            return o
        return make

    def _sf_run(self, f, kind, make, variants):
        if make is None:
            self.note(f["name"], "not rebuilt", kind=kind, error="FreeCAD %s not available" % kind)
            return
        obj, err, var = self.try_variants(f["name"], make, variants)
        if obj is not None:
            self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind=kind, mismatch=self.pct(err))

    def a_Dome(self, f):
        faces = self.faces_matching(f.get("faces") or [])
        base = self.body.Tip
        choices = [faces] if faces else []
        if not faces and f.get("face_search") and base is not None and self.tip_shape() is not None:
            # sw2025-features: dome face not decoded; try each planar face
            choices = [[a] for a in self.planar_face_candidates(self.tip_shape(), 12)]
        if not choices or base is None or not f.get("height"):
            self.note(f["name"], "not rebuilt", kind="dome", error="dome faces not found")
            return

        def setup(o, var):
            rev, chosen = var
            o.Faces = [(base, chosen)]
            o.Distance = f["height"]
            o.Reverse = rev
            o.Elliptical = bool(f.get("elliptical"))
        r = bool(f.get("reverse"))
        self._sf_run(f, "dome", self._sf_feature(f, "directfeatures", "DOME", setup),
                     [(v, c) for c in choices for v in (r, not r)])

    def a_VarFillet(self, f):
        rows = f.get("edges") or []
        edges = self.edges_matching([e["points"] for e in rows])
        base = self.body.Tip
        cps = f.get("cp_radii") or []
        if f.get("control_points") and len(cps) != f["control_points"]:
            cps = None
        if not edges or base is None or cps is None:
            self.note(f["name"], "not rebuilt", kind="variable fillet",
                      error="control points" if f.get("control_points") else "edges not found")
            return
        shape = self.tip_shape()
        r0, r1 = rows[0].get("start_radius"), rows[0].get("end_radius")
        # FreeCAD's start is the edge's first vertex: match it to SolidWorks' start vertex
        e = shape.getElement(edges[0])
        if e.valueAt(e.FirstParameter).distanceToPoint(V(*rows[0]["start"])) > \
                e.valueAt(e.FirstParameter).distanceToPoint(V(*rows[0]["end"])):
            r0, r1 = r1, r0

        def setup(o, var):
            o.Edges = [(base, edges)]
            o.StartRadius, o.EndRadius = var
            if cps:
                o.ControlPoints = len(cps)
                o.PointRadii = ", ".join("%g" % round(r, 6) for r in cps)
        self._sf_run(f, "variable fillet", self._sf_feature(f, "directfeatures", "VARIABLE_FILLET", setup),
                     [(r0, r1), (r1, r0)])

    def a_Wrap(self, f):
        base = self.body.Tip
        radius = f.get("native_wrap_cylinder")
        if radius is not None and base is not None and base == self.made.get(f["parents"][-1]):
            faces = [f"Face{i}" for i, face in enumerate(base.Shape.Faces, 1)
                     if isinstance(face.Surface, Part.Cylinder) and abs(face.Surface.Radius - radius) < 1e-8]
            faces = faces if len(faces) == 1 else []
        else:
            faces = self.faces_matching(f.get("faces") or [])
        sk = self.made.get(f.get("profile")) or self.profile(f)
        if not faces or base is None or sk is None:
            self.note(f["name"], "not rebuilt", kind="wrap", error="wrap face or sketch not found")
            return

        def setup(o, rev):
            o.Sketch = sk
            o.Face = [(base, faces[:1])]
            o.WrapType = f.get("wrap_type", "Emboss")
            o.Thickness = max(float(f.get("thickness") or 0.0), 1e-3)
            o.Reverse = rev
            sk.Visibility = False
        r = bool(f.get("reverse"))
        self._sf_run(f, "wrap", self._sf_feature(f, "wrap", "SPEC", setup), [r] if radius is not None else [r, not r])

    def a_Boundary(self, f):
        names = f.get("profiles") or []
        sks = [self.made[n] for n in names if n in self.made] or \
            [self.made[p] for p in f.get("parents", []) if p in self.made
             and self.made[p].TypeId == "Sketcher::SketchObject"]
        bb = self._swstyle("boundaryboss")
        if len(sks) < 2 or bb is None or f.get("guides"):
            self.note(f["name"], "not rebuilt", kind="boundary", error="needs two profiles, no guides")
            return
        kind = "BoundaryCut" if f["type"] == "BoundaryCut" else "BoundaryBoss"

        def make(seq):
            o = self.body.newObject("PartDesign::FeatureSubtractivePython" if kind == "BoundaryCut"
                                    else "PartDesign::FeatureAdditivePython", kind)
            bb.Feature(o, kind)
            try:
                if App.GuiUp:
                    bb.View(o.ViewObject)
            except Exception:
                pass
            o.Label = f["name"]
            o.Direction1 = [(sk, "") for sk in seq]
            for sk in seq:
                sk.Visibility = False
            return o
        obj, err, var = self.try_variants(f["name"], make, [sks, sks[::-1]])
        if obj is not None:
            self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt" if err < float("inf") else "failed", kind="boundary", mismatch=self.pct(err))

    def a_imported(self, f):
        """An imported (dumb) solid in SolidWorks: the exact shape becomes the body's base feature."""
        if self.body.Tip is not None or self.body.BaseFeature is not None:
            first = self.__dict__.get("_imported_exact")
            if (first is not None and self.body.BaseFeature is self.made.get(first)
                    and (self.body.Tip is None or getattr(self.body.Tip, "TypeId", "") == "PartDesign::FeatureBase")
                    and os.environ.get("FW_IMPORTED_MERGE", "1") != "0"):
                # importmerge: a later imported body while the body is still only the first imported body. That one
                # holds the whole stored solid (every imported body of the part), so this one is in it already
                # (linear_block_hiwin: Imported1, Imported4, Imported5; the part was exact but read "2 features
                # missing"). FW_IMPORTED_MERGE=0: "not rebuilt" as before.
                self.made[f["name"]] = self.made[first]
                self.note(f["name"], "rebuilt", kind="imported body (exact shape)", merged_into=first,
                          solids=len(self.ref.Solids) if self.ref is not None else None)
                return
            self.note(f["name"], "not rebuilt", kind="imported body", error="imported body after other features")
            return
        base = self.doc.addObject("Part::Feature", "Imported")
        base.Label = f["name"]
        base.Shape = self.ref
        base.Visibility = False
        self.body.BaseFeature = base
        self.doc.recompute()
        self.made[f["name"]] = base
        self._imported_exact = f["name"]
        self.note(f["name"], "rebuilt", kind="imported body (exact shape)")

    MIRROR_PART_NORMALS = {"XY": (0.0, 0.0, 1.0), "XZ": (0.0, 1.0, 0.0), "YZ": (1.0, 0.0, 0.0)}

    def _mirror_part_source(self, f):
        """The source part of a SOLIDWORKS Mirror Part: source_file in the folder of the part being opened
        (tree native_part_path), else source_path as stored in the file. None when neither exists."""
        names = []
        here = self.tree.get("native_part_path") or f.get("native_part_path")
        if here and f.get("source_file"):
            names.append(os.path.join(os.path.dirname(here), f["source_file"]))
        if f.get("source_path"):
            names.append(f["source_path"])
        for n in names:
            if n and os.path.isfile(n):
                return n
        return None

    def _mirror_part_shape(self, path):
        """The source part's stored solid (exact geometry, as when it is opened)."""
        from . import part as _part
        return _part.reference_shape(_part.exact_bodies(path))

    def a_mirror_part(self, f):
        """r127: a SOLIDWORKS Mirror Part (arm right = arm left mirrored about XY, reader050-aj "mirror_part"). The
        source part is read from the same folder, mirrored about each candidate origin plane, and the plane whose
        mirror matches the stored solid is kept: a hidden copy of the source shape, a Part Mirroring of it, and
        the Mirroring as the body's base feature. FW_MIRROR_PART=0 off."""
        if os.environ.get("FW_MIRROR_PART") == "0":
            self.note(f["name"], "not rebuilt", kind="mirror part", error="FW_MIRROR_PART=0")
            return
        if self.body.Tip is not None or self.body.BaseFeature is not None:
            self.note(f["name"], "not rebuilt", kind="mirror part", error="mirror part after other features")
            return
        src = self._mirror_part_source(f)
        if src is None:
            self.note(f["name"], "not rebuilt", kind="mirror part",
                      error="source part %s not found next to this part" % (f.get("source_file") or "?"))
            return
        try:
            shape = self._mirror_part_shape(src)
        except Exception as exc:
            shape = None
            err_text = str(exc)[:150]
        if shape is None or shape.isNull():
            self.note(f["name"], "not rebuilt", kind="mirror part",
                      error="source part not read (%s)" % (locals().get("err_text") or "no solid"))
            return
        planes = [f["mirror_plane"]] if f.get("mirror_plane") in self.MIRROR_PART_NORMALS else [
            p for p in (f.get("mirror_plane_candidates") or ("XY", "XZ", "YZ")) if p in self.MIRROR_PART_NORMALS]
        best = None
        for p in planes:
            try:
                err = self.mismatch(shape.mirror(V(0, 0, 0), V(*self.MIRROR_PART_NORMALS[p])))
            except Exception:
                continue
            if best is None or err < best[0]:
                best = (err, p)
        if best is None or best[0] > 1e-3 * max(self.ref_vol, 1e-9):
            self.note(f["name"], "not rebuilt", kind="mirror part", source=os.path.basename(src),
                      error="no plane's mirror of the source matches",
                      mismatch=None if best is None else self.pct(best[0]))
            return
        err, plane = best
        base = self.doc.addObject("Part::Feature", "MirrorSource")
        base.Label = "%s (source)" % (f.get("source_name") or os.path.splitext(os.path.basename(src))[0])
        base.Shape = shape
        base.Visibility = False
        mir = self.doc.addObject("Part::Mirroring", "MirrorPart")
        mir.Label = f["name"]
        mir.Source = base
        mir.Base = V(0, 0, 0)
        mir.Normal = V(*self.MIRROR_PART_NORMALS[plane])
        mir.Visibility = False
        self.doc.recompute()
        self.body.BaseFeature = mir
        self.doc.recompute()
        self.made[f["name"]] = mir
        self.note(f["name"], "rebuilt", kind="mirror part", source=os.path.basename(src), plane=plane,
                  mismatch=self.pct(err))

    # ------------------------------------------------ r47: multi-body steps in the middle of the tree
    @staticmethod
    def _multibody_flow(tree):
        return any(g.get("merge") is False or g.get("kind") in ("move_bodies", "combine_bodies")
                   for g in tree.get("features", ()) if not g.get("suppressed"))

    def _stage_references(self, tree, ref):
        """The stored solid is the shape after the whole tree. Before a mid-tree Move Body (not a copy) the
        moved bodies sat elsewhere: the features up to the move are scored against the stored solid
        together with its copy moved back (a superset that holds both places), and each move switches
        back to the shape after it (clamp: Body-Move/Copy1, a 180 deg turn placed by mates)."""
        self._stage_refs = {}
        moves = [g for g in tree.get("features", ()) if g.get("kind") == "move_bodies"
                 and not g.get("suppressed") and not g.get("copy") and g.get("transform")]
        if not moves or ref is None or ref.isNull():
            return ref
        from .body_flow import matrix_of, moved
        cur = ref
        for g in reversed(moves):
            self._stage_refs[g["name"]] = cur
            t = g["transform"]
            try:
                back = moved(cur, matrix_of(t["rotation"], t["translation_mm"]).inverse())
                cur = cur.fuse(back).removeSplitter()
            except Exception:
                break
        return cur

    def _use_reference(self, ref):
        self.ref = ref
        self.ref_vol = 0.0 if ref is None or ref.isNull() else abs(ref.Volume)
        self._common_last = None

    REFINE_TOL_FLOOR = 0.01      # mm; vertex tolerances above max(floor, share x box diagonal) are a blow-up
    REFINE_TOL_SHARE = 1e-3

    def _refine_tolerance_guard(self, f):
        """vtrefine r1: Refine (merging faces) on a solid with a self-intersecting piece can raise its vertex
        tolerances to millimetres, and it does that IN PLACE, on vertices the earlier features share with it.
        ValveTransparentPart2 Cut-Extrude13: the cut is clean (4e-05 mm), refining it raised the vertices of
        Cut-Extrude9 .. Boss-Extrude22 to 4.7-13.7 mm; the solid then read invalid, its volume grew from 836 to
        1126 mm3, and every loft and sweep after it failed (OCC sees everything as touching). isValid() does
        not catch it. Each feature's largest vertex tolerance is remembered when it is built. When the tip is
        above the limit and an EARLIER feature now holds tolerances above the limit and 10x what it had (its
        shape was changed under it), the feature's Refine goes off and those features are recomputed (fresh
        shapes); kept if none is left raised. A feature that is itself built with large tolerances (an OCC
        fillet, CrutchPart1 Fillet1 0.18 mm) is left alone. Setting Mod/FreeWorks/SolidWorksFiles
        RefineToleranceGuard (on by default) or FW_REFINE_TOL_GUARD=0 turns it off."""
        if not refine_tolerance_guard_on():
            return False
        seen = self.__dict__.setdefault("_tol_seen", {})
        def top(o):
            try:
                if (o.TypeId.startswith("PartDesign::") and hasattr(o, "Shape") and not o.Shape.isNull()
                        and o.Shape.Vertexes):
                    return max(v.Tolerance for v in o.Shape.Vertexes)
            except Exception:
                pass
            return None
        try:
            t = self.body.Tip
            tip = self.tip_shape()
            if t is None or tip is None or tip.isNull() or not tip.Vertexes:
                return False
            lim = max(self.REFINE_TOL_FLOOR, self.REFINE_TOL_SHARE * tip.BoundBox.DiagonalLength)
            worst = max(v.Tolerance for v in tip.Vertexes)
            def raised():
                out = []
                for o in self.body.Group:
                    if o is t or o.Name not in seen:
                        continue
                    now = top(o)
                    if now is not None and now > lim and now > 10.0 * seen[o.Name]:
                        out.append(o)
                return out
            hit = raised() if worst > lim else []
            if hit:
                self._tol_guard_fired = True
                _valid_forget()   # sgbudget r2: the shapes it repairs changed in place
                was_refined = bool(getattr(t, "Refine", False))
                if was_refined:
                    t.Refine = False
                for o in hit:
                    o.touch()
                t.touch()
                self.doc.recompute()
                if not raised():
                    self.note(f["name"], "refine turned off", kind="check",
                              why="refining spread large tolerances into earlier features",
                              tolerance=round(worst, 3), features_recomputed=len(hit))
                else:
                    if was_refined:
                        t.Refine = True
                        self.recompute_ok(t)
                    self.note(f["name"], "large tolerances", kind="check", tolerance=round(worst, 3),
                              features=len(hit))
            now = top(t)
            if now is not None and t.Name not in seen:
                seen[t.Name] = max(now, 1e-7)
            return bool(hit)
        except Exception:
            return False

    def _note_validity(self, f):
        """r119: the first feature after which the tip's solid is no longer valid is logged ("made the solid
        invalid"); volumes of an invalid solid are not to be trusted (hook on r118: the rebuilt solid's volume is
        48099 but its common with the stored solid plus what lies outside it is 45892, so 6.1 % reads where the
        pieces add up to 1.3 %). FW_VALID_LOG=0 turns it off."""
        if self.__dict__.get("_invalid_from"):
            return
        try:
            tip = self.tip_shape()
            if tip is None or tip.isNull():
                return
            if not _valid(tip) and os.environ.get("FW_INVALID_UNREFINE", "1") != "0":
                # r120: Refine (merging coplanar faces) often breaks a solid whose cut shares faces with it (hook
                # Cut-Extrude4: a pocket the arm's exact outline, its walls on the arm's sides; invalid from there
                # on, the fillets after it all failed). Refine off on the tip, kept if that makes it valid.
                t = self.body.Tip
                if self._fresh_if_invalid(t):
                    self.note(f["name"], "recomputed fresh", kind="check", why="the kept shape was not valid")
                    return
                if getattr(t, "Refine", False):
                    t.Refine = False
                    if self.recompute_ok(t) and _valid(t.Shape):
                        self.note(f["name"], "refine turned off", kind="check", why="the refined solid was not valid")
                        return
                    t.Refine = True
                    self.recompute_ok(t)
                tip = self.tip_shape()
            if not _valid(tip):
                self._invalid_from = f["name"]
                self.note(f["name"], "made the solid invalid", kind="check",
                          volume=round(abs(tip.Volume), 3), faces=len(tip.Faces))
                if self.__dict__.get("_tol_guard_fired") and refine_tolerance_guard_on():
                    # vtrefine r2 (review F1): after the tolerance guard has repaired the body, a solid that goes
                    # invalid again is not built on. ValveTransparentPart2: Loft2 invalid at 158 s, then
                    # Cut-Extrude15's boolean on it never returned (killed at 1500 s; a frozen FreeCAD on open).
                    # Before the guard Loft2 failed and that boolean never ran. The tree stops here (as at the time
                    # budget) and the part opens as the imported body.
                    self._stop_invalid = f["name"]
                    self.note(f["name"], "feature tree stopped", kind="check",
                              why="the solid is not valid after a tolerance repair; a boolean on it can hang")
        except Exception:
            pass

    def _fresh_if_invalid(self, obj):
        """r123: a feature whose kept shape is not valid is recomputed once from scratch (touch + recompute) before
        anything else. hook on r122: Cut-Extrude4 stayed INVALID and "Up-to-date" with Refine on or off; its base
        and tool were valid and a touch + recompute made it, Hole1 and Cut-Extrude5 valid with Refine on (a shape
        left from a variant-search trial). True when the fresh shape is valid. FW_STALE_TOUCH=0 turns it off."""
        if os.environ.get("FW_STALE_TOUCH", "1") == "0":
            return False
        try:
            if obj is None or obj.Shape.isNull() or _valid(obj.Shape):
                return False
            obj.touch()
            self.doc.recompute()
            ok = (not obj.Shape.isNull()) and _valid(obj.Shape)
            if ok and getattr(obj, "Name", None):
                self.__dict__.setdefault("_stale_seen", set()).add(obj.Name)
            return ok
        except Exception:
            return False

    def _refresh_stale(self):
        """r126: a feature once found stale goes stale again in later recomputes (hook on r123: Cut-Extrude4 fresh
        before Fillet2, stale again by Chamfer2, so every Fillet2 trial stood on an invalid solid). After each
        recompute, the features seen stale are checked and touched again when invalid. FW_STALE_TOUCH=0 off."""
        seen = self.__dict__.get("_stale_seen")
        if not seen or os.environ.get("FW_STALE_TOUCH", "1") == "0" or self.__dict__.get("_refreshing"):
            return False
        self._refreshing = True
        hit = False
        try:
            for name in list(seen):
                o = self.doc.getObject(name)
                if o is None:
                    seen.discard(name)
                    continue
                try:
                    if not o.Shape.isNull() and not o.Shape.isValid():
                        o.touch()
                        hit = True
                except Exception:
                    pass
            if hit:
                self.doc.recompute()
                self._stale_hits = self.__dict__.get("_stale_hits", 0) + 1
        finally:
            self._refreshing = False
        return hit

    STALE_VALID_TYPES = ("PartDesign::Fillet", "PartDesign::Chamfer", "PartDesign::Draft", "PartDesign::Thickness")

    def recompute_ok(self, obj):
        if filletguard.ends_freecad(obj, self.__dict__.setdefault("_rounds_tried", {}), _fillet_sandbox):
            return False    # OpenCASCADE would crash on this round, and FreeCAD with it
        ok = self._recompute_kept(obj)
        if self._refresh_stale():
            ok = self._recompute_kept(obj)      # the touched features and obj after them, again
        if os.environ.get("FW_STALE_TOUCH", "1") != "0" and not self.__dict__.get("_refreshing"):
            try:
                # r134: the validity check (slow on big bodies: middle-gear lost about 19 s to it and went over the
                # 240 s budget) only for a failed recompute or a dress-up (hook Fillet2). FW_STALE_VALID_ALL=1: all.
                bad = not ok or ((os.environ.get("FW_STALE_VALID_ALL") == "1"
                                  or getattr(obj, "TypeId", "") in self.STALE_VALID_TYPES)
                                 and not _valid(obj.Shape))
            except Exception:
                bad = False
            if bad and self._touch_invalid_chain(obj):
                ok = self._recompute_kept(obj)
        return ok

    def _recompute_kept(self, obj):
        """Recompute, and a Fillet or Chamfer that fails leaves the solid below as it was: this is what made features
        stale in _refresh_stale and _touch_invalid_chain. FW_KEEP_TOLERANCES=0 turns it off."""
        kept = kept_tolerances.keep(obj) if os.environ.get("FW_KEEP_TOLERANCES") != "0" else None
        ok = rb.Rebuilder.recompute_ok(self, obj)
        kept_tolerances.put_back(kept)
        return ok and self._ended_on_next(obj)

    def _ended_on_next(self, obj):
        """FreeCAD can hand the solid back unchanged for a boss that goes up to all its faces from a profile that lies
        partly in it (model mania 2006, ribs drawn into the walls of its Shell). In the window swstyle.uptoends then makes
        the boss once more; here it is asked to. False when it can't."""
        if getattr(obj, "FwUpToNext", 0) <= 0 or obj.TypeId != "PartDesign::Pad" or obj.BaseFeature is None:
            return True
        before = obj.BaseFeature.Shape.Volume
        if abs(obj.Shape.Volume - before) > 1e-9 * before:
            return True
        ends = self._swstyle("uptoends")
        if ends is None or ends.check(obj) or abs(obj.Shape.Volume - before) <= 1e-9 * before:
            return False
        ends.install()          # without a window nobody would look after it at the next rebuild
        return True

    def _touch_invalid_chain(self, obj):
        """r131: obj failed or is invalid: the features it stands on are checked, and any whose shape is invalid
        is touched (and remembered as stale) before obj is recomputed once more. hook on r130: Cut-Extrude4 went
        stale for the first time during Fillet2 (no earlier fresh recompute, so r126 did not watch it) and
        Fillet2 kept 1 edge of 4."""
        hit = False
        self._refreshing = True
        try:
            o, n = getattr(obj, "BaseFeature", None), 0
            while o is not None and n < 60:
                n += 1
                try:
                    if o.TypeId.startswith("PartDesign::") and not o.Shape.isNull() and o.Shape.Solids \
                            and not _valid(o.Shape):
                        o.touch()
                        self.__dict__.setdefault("_stale_seen", set()).add(o.Name)
                        hit = True
                except Exception:
                    pass
                o = getattr(o, "BaseFeature", None)
            if hit:
                self.doc.recompute()
                self._stale_hits = self.__dict__.get("_stale_hits", 0) + 1
        finally:
            self._refreshing = False
        return hit

    def _drop_new(self, before, tip):
        rb.Rebuilder._drop_new(self, before, tip)
        self._refresh_stale()

    def _remove(self, obj):
        rb.Rebuilder._remove(self, obj)
        self._refresh_stale()

    def _unrefine_if_loose(self, name, obj):
        """Refine off when it leaves a corner far wider than the solid before it had. Merging two pieces of a cylinder
        can leave an edge 0.72 mm wide on a solid that still reads valid; its common volume with the stored solid is
        then 0 (ValveBluePart1 Cut-Extrude24). Switch and limit: as _refine_tolerance_guard."""
        def widest():
            wide = obj.Shape.getTolerance(1, Part.Vertex)
            limit = max(self.REFINE_TOL_FLOOR, self.REFINE_TOL_SHARE * obj.Shape.BoundBox.DiagonalLength,
                        10 * base.Shape.getTolerance(1, Part.Vertex))
            return wide if wide > limit else 0.0

        try:
            base = getattr(obj, "BaseFeature", None)
            if (not getattr(obj, "Refine", False) or base is None or base.Shape.isNull() or obj.Shape.isNull()
                    or not refine_tolerance_guard_on()):
                return False
            loose = widest()
            if not loose:
                return False
            obj.Refine = False
            if self.recompute_ok(obj) and not widest():
                self.note(name, "refine turned off", kind="check", why="it left a corner %.3g mm wide" % loose)
                return True
            obj.Refine = True
            self.recompute_ok(obj)
        except Exception:
            pass
        return False

    def _unrefine_if_invalid(self, name, obj):
        """r121: the search's winner, built with Refine on, is checked; not valid -> Refine off when that makes it
        valid (hook Cut-Extrude4; the fillets after it failed on the invalid solid). FW_INVALID_UNREFINE=0 off."""
        if os.environ.get("FW_INVALID_UNREFINE", "1") == "0":
            return
        if self._fresh_if_invalid(obj):
            self.note(name, "recomputed fresh", kind="check", why="the kept shape was not valid")
            return
        if not getattr(obj, "Refine", False) or self._unrefine_if_loose(name, obj):
            return
        try:
            if obj.Shape.isNull() or _valid(obj.Shape):
                return
            obj.Refine = False
            if self.recompute_ok(obj) and _valid(obj.Shape):
                self.note(name, "refine turned off", kind="check", why="the refined solid was not valid")
                return
            obj.Refine = True
            self.recompute_ok(obj)
        except Exception:
            pass

    def _final_unrefine(self, before=None):
        """r121: after the whole tree, the body's features are walked in order; the first refined one whose solid is
        not valid gets Refine off and the document is recomputed, again until none is left (at most 5). hook on
        r120: Cut-Extrude4 (a pocket on the arm's exact outline) is valid with Refine off and not with it on; the
        check after each feature saw it valid (the winner's Refine came back later), Hole1 and Cut-Extrude5
        inherited it and the part read 6.1 %."""
        fixed = False
        for _round in range(5):
            bad = None
            try:
                for o in self.body.Group:
                    if not getattr(o, "TypeId", "").startswith("PartDesign::") or not hasattr(o, "Shape"):
                        continue
                    if o.TypeId in ("PartDesign::Plane", "PartDesign::Line", "PartDesign::Point",
                                    "PartDesign::ShapeBinder", "PartDesign::SubShapeBinder"):
                        continue
                    sh = o.Shape
                    if sh.isNull() or not sh.Solids:
                        continue
                    if not _valid(sh):
                        bad = o
                        break
            except Exception:
                return fixed
            if bad is None:
                return fixed
            if self._fresh_if_invalid(bad):
                self.note(bad.Label, "recomputed fresh", kind="check", why="the kept shape was not valid",
                          at=("before %s" % before) if before else "end of tree")
                fixed = True
                continue
            if not getattr(bad, "Refine", False):
                return fixed
            bad.Refine = False
            try:
                self.doc.recompute()
                ok = _valid(bad.Shape)
            except Exception:
                ok = False
            if not ok:
                bad.Refine = True
                try:
                    self.doc.recompute()
                except Exception:
                    pass
                return fixed
            self.note(bad.Label, "refine turned off", kind="check", why="the refined solid was not valid",
                      at=("before %s" % before) if before else "end of tree")
            fixed = True
        return fixed

    def _tip_bodies(self):
        tip = self.body.Tip
        return [] if tip is None or tip.Shape.isNull() else list(tip.Shape.Solids)

    def start_new_body(self, f, join=False):
        """A boss with SOLIDWORKS 'Merge result' off: it was built and scored on the tree as usual (the
        compound of bodies and the fused result hold the same material); an AddBody after it keeps the
        bodies before it and the boss's own solid as separate bodies. join: see JoinBody."""
        from .body_flow import AddBody, JoinBody
        boss = self.made[f["name"]]
        previous = getattr(boss, "BaseFeature", None)
        if previous is None or boss != self.body.Tip:
            return  # the first body, or the boss did not end up as the tip
        feature = self.body.newObject("PartDesign::FeaturePython", "NewBody")
        feature.Label = f["name"] + " (body)"
        (JoinBody if join else AddBody)(feature, boss, previous)
        self.body.Tip = feature
        if not self.recompute_ok(feature):
            err = self.status_text(feature)
            self._drop_new(set(o.Name for o in self.doc.Objects) - {feature.Name}, boss)
            raise ValueError(err)
        self.note(f["name"], "bodies kept apart" if join else "new body", bodies=len(feature.Shape.Solids))

    def a_move_bodies(self, f):
        """Move/Copy Body in the middle of the tree with the stored transform (placed by mates or by
        values). The bodies to move come from f["bodies"] when the reader names them, else each body (and
        all of them) is tried and the one that lands on the stored solid is kept."""
        from .body_flow import MoveBodies, CombineBodies, matrix_of, inner_point, feature_piece
        t = f.get("transform")
        if not t:
            self.note(f["name"], "not rebuilt", kind="move/copy body", error="no stored transform")
            return
        bodies = self._tip_bodies()
        if not bodies:
            self.note(f["name"], "not rebuilt", kind="move/copy body", error="no body to move")
            return
        matrix = matrix_of(t["rotation"], t["translation_mm"])
        named = [self.made.get(n) for n in f.get("bodies") or ()]
        named = [o for o in named if o is not None]
        variants = []
        if named:
            pts = []
            for o in named:
                for s in bodies:
                    try:
                        if abs(s.common(o.Shape).Volume) > 1e-6 * max(abs(s.Volume), 1e-9):
                            pts.append(inner_point(s))
                            break
                    except Exception:
                        pass
            if pts:
                variants.append(pts)
        if len(bodies) > 1:
            variants += [[inner_point(s)] for s in bodies]
        variants.append([])  # every body
        listed = f.get("native_part_body_ids") or ()
        moved = f.get("native_body_ids") or ()
        # r52: SOLIDWORKS moved some of several bodies (clamp: body 107 of 107, 106, 105, 104, 101) but here they
        # are one solid: moving all of it is a guess, kept only when it brings the shape closer
        joined = len(bodies) == 1 and len(listed) > 1 and 0 < len(moved) < len(listed)
        guess_all = joined and not f.get("copy")
        before = self.mismatch(self.tip_shape()) if guess_all and self.ref is not None else None
        if joined:
            # r53: move only the body SOLIDWORKS moved. Here it is part of the one solid; the material one
            # feature added is taken as that body, newest feature first, and the one that lands on the file's
            # solid wins (clamp Body-Move/Copy1: body 107 of 5)
            variants[-1:-1] = [("piece", o) for o in self.piece_candidates(feature_piece)]
            if not f.get("copy") and os.environ.get("FW_MOVE_OVERLAP_COPY", "1") != "0":
                # r109: in SOLIDWORKS the moved body may have overlapped the bodies that stay (separate bodies
                # may share room; clamp body 107 sat on the right jaw and is turned 180 deg onto the left one).
                # Here they are one solid, so moving it empties room the others still fill: the whole solid
                # kept in place plus a moved copy is tried too (clamp r108: x 0..26.5 missing, 49 %)
                variants.append(("overlap",))
        base = self.body.Tip
        after = self._stage_refs.get(f["name"])
        if after is not None:
            self._use_reference(after)

        def make(points):
            feature = self.body.newObject("PartDesign::FeaturePython", "MoveBodies")
            feature.Label = f["name"]
            if isinstance(points, tuple) and points and points[0] == "piece":
                MoveBodies(feature, matrix, bool(f.get("copy")), (), piece_of=points[1])
            elif isinstance(points, tuple) and points and points[0] == "overlap":
                MoveBodies(feature, matrix, True, ())
                if os.environ.get("FW_MOVE_OVERLAP_FUSE", "1") != "0":
                    # g2-F17: the kept solid and its moved copy overlap, so as two solids they were scored
                    # twice over (clamp: 15883 mm3 of a 12540 mm3 part, common larger than the shape, scored
                    # inf) and "all moved" won at 48 %. They are added here, as the Combine after the move
                    # does in SOLIDWORKS; that Combine then finds one body.
                    feature.BaseFeature = base
                    added = self.body.newObject("PartDesign::FeaturePython", "CombineBodies")
                    added.Label = f["name"]
                    CombineBodies(added, "Add", None)
                    added.BaseFeature = feature
                    return added
            else:
                MoveBodies(feature, matrix, bool(f.get("copy")), points)
            feature.BaseFeature = base
            return feature
        # moveown (review r4 F1): a mid-tree Move/Copy Body has a handful of variants and decides where a whole
        # body sits; on a slow machine clamp's search hit the feature budget before "a moved copy" (the winner) was
        # built and the part ended 44.3 % off. Neither the feature budget nor the slow-variant stop (a variant over
        # SLOW_VARIANT s; at half speed each move variant takes ~27 s) ends it: only the tree budget does.
        # FW_MOVE_OWN_BUDGET=0: as before.
        own = os.environ.get("FW_MOVE_OWN_BUDGET", "1") != "0"
        if own:
            self._no_feature_cap = True
        try:
            obj, err, var = self.try_variants(f["name"], make, variants)
        finally:
            self._no_feature_cap = False
        if obj is None:
            self.note(f["name"], "failed", kind="move/copy body", error="; ".join(self.variant_errors[:3])[:200])
            return
        if before is not None and err > before + max(1e-6, 1e-4 * self.ref_vol):
            self._drop_new(set(o.Name for o in self.doc.Objects) - {obj.Name}, base)
            self.note(f["name"], "not rebuilt", kind="move/copy body",
                      error="the moved body (%d of %d) is joined to the others here; no choice of it (one "
                            "feature's material, or the whole part) brought the shape closer (%s%% -> %s%%)"
                            % (len(moved), len(listed), self.pct(before), self.pct(err)))
            return
        self.made[f["name"]] = obj
        if isinstance(var, tuple) and var and var[0] == "overlap":
            self.note(f["name"], "rebuilt", kind="move/copy body", copy=False, placed_by=f.get("placed_by"),
                      moved_body="the whole solid, a copy (the moved body overlapped the others)",
                      mismatch=self.pct(err))
            return
        if isinstance(var, tuple) and var and var[0] == "piece":
            self.note(f["name"], "rebuilt", kind="move/copy body", copy=bool(f.get("copy")),
                      placed_by=f.get("placed_by"), moved_body="added by %s" % var[1].Label, mismatch=self.pct(err))
            return
        self.note(f["name"], "rebuilt", kind="move/copy body", copy=bool(f.get("copy")),
                  placed_by=f.get("placed_by"), bodies_moved=len(var) or "all", mismatch=self.pct(err))

    PIECE_CANDIDATES = 8

    def piece_candidates(self, feature_piece):
        """r53: features built so far that added material (newest first, at most PIECE_CANDIDATES), as the
        body a Move/Copy moves when the bodies are one solid here."""
        out, seen = [], set()
        for o in reversed(list(self.made.values())):
            if o is None or o.Name in seen:
                continue
            seen.add(o.Name)
            tid = getattr(o, "TypeId", "")
            if not tid.startswith("PartDesign::") or tid in (
                    "PartDesign::Plane", "PartDesign::Line", "PartDesign::Point", "PartDesign::ShapeBinder"):
                continue
            try:
                piece = feature_piece(o)
                if piece.isNull() or not piece.Solids or abs(piece.Volume) < 1e-6 * max(self.ref_vol or 1.0, 1.0):
                    continue
            except Exception:
                continue
            out.append(o)
            if len(out) >= self.PIECE_CANDIDATES:
                break
        return out

    def a_combine_bodies(self, f):
        """Combine (Add / Subtract / Common) in the middle of the tree. The main body for Subtract and
        Common comes from f["main_body"] when the reader names it, else each body is tried."""
        from .body_flow import CombineBodies, inner_point
        op = {"add": "Add", "subtract": "Subtract", "common": "Common"}.get(str(f.get("operation", "add")).lower())
        if op is None:
            self.note(f["name"], "not rebuilt", kind="combine", error="operation %r" % f.get("operation"))
            return
        bodies = self._tip_bodies()
        if len(bodies) < 2:
            if op == "Add" and len(bodies) == 1 and self.body.Tip is not None:
                # r52: Add on bodies that are already one solid here (clamp Combine1) leaves the shape as it is
                self.made[f["name"]] = self.body.Tip
                self.note(f["name"], "already one body", kind="combine", operation=op)
                return
            self.note(f["name"], "not rebuilt", kind="combine", error="fewer than two bodies before it")
            return
        if op == "Add":
            variants = [None]
        else:
            variants = []
            main = self.made.get(f.get("main_body") or "")
            if main is not None:
                for s in bodies:
                    try:
                        if abs(s.common(main.Shape).Volume) > 1e-6 * max(abs(s.Volume), 1e-9):
                            variants.append(inner_point(s))
                            break
                    except Exception:
                        pass
            variants += [inner_point(s) for s in bodies]
        base = self.body.Tip

        def make(main_point):
            feature = self.body.newObject("PartDesign::FeaturePython", "CombineBodies")
            feature.Label = f["name"]
            CombineBodies(feature, op, main_point)
            feature.BaseFeature = base
            return feature
        obj, err, var = self.try_variants(f["name"], make, variants)
        if obj is None:
            self.note(f["name"], "failed", kind="combine", error="; ".join(self.variant_errors[:3])[:200])
            return
        self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt", kind="combine", operation=op, bodies=len(obj.Shape.Solids),
                  mismatch=self.pct(err))

    def a_MirrorSolid(self, f):
        if self.body.Tip is None:
            self.note(f["name"], "not rebuilt", kind="mirror body", error="nothing to mirror")
            return
        told = self._file_mirror_plane(f)

        def make(pl):
            dp = told[0] if told and pl is told[1] else None
            if dp is None:
                dp = self.body.newObject("PartDesign::Plane", "MirrorPlane")
                dp.MapMode = "Deactivated"
                dp.Placement = App.Placement(pl[0], App.Rotation(V(0, 0, 1), pl[1]))
                dp.Visibility = False
            m = self.body.newObject("PartDesign::Mirrored", "Feature")
            m.Label = f["name"]
            m.TransformMode = "Whole shape"
            m.MirrorPlane = (dp, [""])
            m.Refine = True
            return m
        before = self.mismatch(self.tip_shape())
        obj, err = self._mirrored_at(f, make, [told[1]], before) if told else (None, None)
        if obj is None:
            obj, err, var = self.try_variants(f["name"], make, self.mirror_planes(f))
        self.cleanup_datums()
        if not self.keep_if_better(f, obj, err, before, "mirror body"):
            return
        if obj is not None:
            self.made[f["name"]] = obj
        self.note(f["name"], "rebuilt" if obj is not None else "failed", kind="mirror body", mismatch=self.pct(err))

    def _body_transform_input(self, feature):
        from .body_transform import matches_body_set

        previous = self.made.get(feature["parents"][0])
        if (previous is None or previous != self.body.Tip
                or not matches_body_set(previous.Shape,self.ref,len(self.ref.Solids))):
            raise ValueError("The editable input history did not match the native body geometry")
        return previous

    def _finish_body_transform(self, f, feature, previous):
        from .body_transform import matches_body_set

        feature.BaseFeature = previous
        self.body.Tip = feature
        if not self.recompute_ok(feature):
            raise ValueError(self.status_text(feature))
        if self.composed_body_stages:
            reference = self.composed_body_stages[f["name"]]
            if not matches_body_set(feature.Shape,reference,len(reference.Solids)):
                raise ValueError("The rebuilt solid set disagrees with the native operation result")
        else:
            reference = self.body_transform_reference
        previous.Visibility = False
        self.ref = reference
        self.ref_vol = abs(self.ref.Volume)
        self.made[f["name"]] = feature

    def a_move_copy_body(self, f):
        from .body_transform import MoveCopyBody, rotation_vertex_name

        previous = self._body_transform_input(f)
        vertex = None
        if "rotation_vertex" in f:
            anchor = f["rotation_vertex"]
            if self.made.get(anchor["parent"]) != previous or previous.TypeId != "PartDesign::Pocket":
                raise ValueError("The native rotation vertex does not belong to the rebuilt Cut")
            vertex = (previous, [rotation_vertex_name(previous, anchor["point_mm"])])
        self.body.AllowCompound = True
        feature = self.body.newObject("PartDesign::FeaturePython", "MoveCopyBody")
        feature.Label = f["name"]
        rotation = f if "rotation_axis" in f else None
        MoveCopyBody(feature,f["translation_mm"],f["copy"],selection=f.get("selected_body_roles"),
                     rotation=rotation,vertex=vertex)
        self._finish_body_transform(f, feature, previous)
        self.note(f["name"], "rebuilt", kind="move/copy body", copy=f["copy"])

    def a_uniform_scale(self, f):
        from .body_transform import UniformScale

        previous = self._body_transform_input(f)
        feature = self.body.newObject("PartDesign::FeaturePython", "UniformScale")
        feature.Label = f["name"]
        UniformScale(feature,f["uniform_factor"],selection=f.get("selected_body_roles"))
        self._finish_body_transform(f, feature, previous)
        self.note(f["name"], "rebuilt", kind="uniform scale", factor=f["uniform_factor"])

    def a_body_mirror(self, f):
        from .body_transform import BodyMirror

        previous = self._body_transform_input(f)
        plane = self.made.get(f["parents"][1])
        if plane is None:
            raise ValueError("The original mirror plane did not rebuild")
        self.body.AllowCompound = True
        feature = self.body.newObject("PartDesign::FeaturePython", "BodyMirror")
        feature.Label = f["name"]
        BodyMirror(feature,plane)
        self._finish_body_transform(f, feature, previous)
        self.note(f["name"],"rebuilt",kind="body mirror",plane=plane.Label)

    def a_planar_split(self, f):
        from .planar_split import PlanarSplit

        stock, plane = (self.made[name] for name in f["parents"])
        if stock != self.body.Tip or stock.TypeId != "PartDesign::Pad" or plane.TypeId != "PartDesign::Plane":
            raise ValueError("The native Split requires its original stock and datum plane")
        self.body.AllowCompound = True
        feature = self.body.newObject("PartDesign::FeaturePython", "SplitBody")
        feature.Label = f["name"]
        feature.BaseFeature = stock
        PlanarSplit(feature, plane)
        self.body.Tip = feature
        if not self.recompute_ok(feature):
            raise ValueError("The native datum did not split the original stock")
        stock.Visibility = False
        self.made[f["name"]] = feature
        self.note(f["name"], "rebuilt", kind="split", bodies=len(feature.Shape.Solids))

    def a_delete_patch(self, f):
        from .body_transform import matches_solid
        from .delete_patch import DeletePatch, MODE_NAMES, face_name

        previous = self.made.get(f["parents"][0])
        if previous is None or previous!=self.body.Tip or not matches_solid(previous.Shape,self.ref):
            raise ValueError("The original editable cut disagrees with the native seed")
        subname = face_name(previous.Shape,self.delete_patch_face)
        feature = self.body.newObject("PartDesign::FeaturePython","DeletePatch")
        feature.Label = f["name"]
        mode = f.get("delete_face_mode", 1)
        DeletePatch(feature,previous,subname,mode)
        self.body.Tip = feature
        self.doc.recompute()
        if not feature.isValid() or feature.Shape.isNull():
            raise ValueError(self.status_text(feature))
        previous.Visibility = False
        self.ref = self.body_transform_reference
        self.ref_vol = abs(self.ref.Volume)
        self.made[f["name"]] = feature
        self.note(f["name"],"rebuilt",kind=MODE_NAMES[mode].lower(),selected=subname)

    def a_plane(self, f):
        p = self.body.newObject("PartDesign::Plane", "Plane")
        p.Label = f["name"]
        p.MapMode = "Deactivated"
        r = f["rotation"]
        p.Placement = App.Placement(V(*f["origin"]), App.Rotation(V(*r[0:3]), V(*r[3:6]), V(*r[6:9]), "ZXY"))
        if "native_coincident_plane" in f:
            p.AttachmentSupport = (self.made[f["native_coincident_plane"]], [""])
            p.MapMode = "ObjectXY"
        offset = f.get("native_split_offset", f.get("native_wrap_offset", f.get("native_x_offset")))
        axis = "x"
        if "native_z_offset" in f:
            offset = f["native_z_offset"]
            axis = "z"
        if offset is not None:
            p.addProperty("App::PropertyDistance", "D1", "Datum", "Original driving datum offset")
            p.D1 = offset
            p.setExpression(f"Placement.Base.{axis}", "D1")
        p.Visibility = False
        self.made[f["name"]] = p
        self.note(f["name"], "rebuilt", kind="plane")


def main(argv):
    tree_path, ref_path, out, rep = argv[:4]
    tree = json.load(open(tree_path, encoding="utf-8"))
    ref = Part.Shape()
    if ref_path.lower().endswith(".brep"):
        ref.read(ref_path)
    else:
        ref = Part.read(ref_path)
    # An open shell from the reader closes into a meaningless solid: no match can be claimed against it
    closed = bool(ref.Shells) and all(sh.isClosed() for sh in ref.Shells)
    ref = rb.as_solid(ref)
    ref = ref.Solids[0] if len(ref.Solids) == 1 else Part.makeCompound(ref.Solids)
    r = ApiRebuilder(tree, ref)
    r.run()
    res = r.finish(out, ref_path)
    res["reference_closed"] = closed
    if not closed:
        res["tree_matches_solidworks"] = False
    json.dump(res, open(rep, "w", encoding="utf-8"), indent=1)
    print("RESULT", out, res["final_mismatch_pct"], res["counts"])


if os.environ.get("SWA_ARGS"):
    main(os.environ["SWA_ARGS"].split("|"))


def _edge_frames(shape, tol, samples, partial=False):
    """Yield (index, edge, [(p, n1, n2)]) for sharp two-face edges of shape, sampled along the edge.
    n1/n2 are the outward normals of the two faces at p (face orientation applied by normalAt).
    With partial=True a sample that has no sharp corner gives None instead of dropping the edge."""
    for index, edge in enumerate(shape.Edges, 1):
        faces = shape.ancestorsOfType(edge, Part.Face)
        if len(faces) != 2 or edge.Length < 2 * tol:
            continue
        rows = []
        for t in samples:
            p = edge.valueAt(edge.FirstParameter + t * (edge.LastParameter - edge.FirstParameter))
            try:
                n1, n2 = (fc.normalAt(*fc.Surface.parameter(p)) for fc in faces)
            except Exception:
                if partial:
                    rows.append(None)
                    continue
                rows = None
                break
            cos = n1.dot(n2)
            if cos > 1 - 1e-6 or cos < -1 + 1e-6:     # tangent faces: no sharp edge here
                if partial:
                    rows.append(None)
                    continue
                rows = None
                break
            rows.append((p, n1, n2))
        if rows and any(row is not None for row in rows):
            yield index, edge, rows


def _ref_surface(ref):
    return ref.Shells[0] if len(ref.Shells) == 1 else Part.Compound(ref.Shells)


_FACE_BOXES = [None, None]   # (ref, [(face, box)]): the stored solid's faces and their boxes, made once


def _near_test(ref, surface, tol):
    """on(q): q lies within tol of the stored solid's surface. r80: measured against only the faces whose box
    (grown by tol) holds q, not the whole shell (saddle Fillet1: 194 s of rolling-ball tests on the loft's
    faces). The same answer: a point within tol of the shell is within tol of one face, whose grown box holds
    it. FW_NEAR_FACES=0: the whole shell, as before."""
    if os.environ.get("FW_NEAR_FACES", "1") == "0":
        return lambda q: surface.distToShape(Part.Vertex(q))[0] <= tol
    try:
        if _FACE_BOXES[0] is not ref:
            _FACE_BOXES[0], _FACE_BOXES[1] = ref, [(face, face.BoundBox) for face in ref.Faces]
        boxes = _FACE_BOXES[1]
    except Exception:
        return lambda q: surface.distToShape(Part.Vertex(q))[0] <= tol

    def on(q):
        point = None
        for face, bb in boxes:
            if (bb.XMin - tol <= q.x <= bb.XMax + tol and bb.YMin - tol <= q.y <= bb.YMax + tol
                    and bb.ZMin - tol <= q.z <= bb.ZMax + tol):
                if point is None:
                    point = Part.Vertex(q)
                if face.distToShape(point)[0] <= tol:
                    return True
        return False
    return on


def _boss_reach(o):
    """(ahead, back): how far the body before a Pad reaches from its sketch plane along the sketch normal, and
    against it (SOLIDWORKS "Through All" on a boss). None without a body or a profile."""
    base = getattr(o, "BaseFeature", None)
    profile = o.Profile[0] if isinstance(o.Profile, tuple) else o.Profile
    try:
        if base is None or base.Shape.isNull() or profile is None:
            return None
        local = base.Shape.copy()
        local.Placement = profile.Placement.inverse().multiply(local.Placement)
        try:
            bb = local.optimalBoundingBox()
        except Exception:
            bb = local.BoundBox
        return bb.ZMax, -bb.ZMin
    except Exception:
        return None


def _curve(edge):
    """The edge's curve, or None for one FreeCAD does not wrap ("undefined curve type": an offset curve, as a blend
    that runs into another leaves). One such edge must not end a search over all of them."""
    try:
        return edge.Curve
    except Exception:
        return None


def _face_axes(axes, z):
    """In-plane sketch x axes to try on a face with normal z: the model axes that lie in it (as before r71),
    then the other model axes projected onto it. r71 (SLDPRT thread, arm left Sketch6): on the arm's slanted top
    face, normal (0.1739, 0.9848, 0), SOLIDWORKS' x is the model's -X projected onto the face; no model axis
    but Z lies in it, so the sketch landed on another face (about 137 % off; 14.8 % with the projected axis)."""
    out = [a for a in axes if abs(a.dot(z)) <= 1e-6]
    for a in axes:
        k = a.dot(z)
        if 1e-6 < abs(k) < 1 - 1e-6:
            p = a - z * k
            length = p.Length
            if length > 1e-6:
                p = p * (1.0 / length)
                if not any(abs(abs(p.dot(c)) - 1) < 1e-6 for c in out):
                    out.append(p)
    return out


def _fillet_sane(made, shape, radius):
    """fillet sanity r1: False for a fillet OCCT built "valid" but broken (CrutchPart1 Fillet3: volume 1e10 on a
    170 cm3 part): it changes the volume by half the part or more. (Volume only: OCCT's bounding boxes are loose on
    curved faces, so a box test can refuse a good fillet.) FW_FILLET_SANE=0 off."""
    if os.environ.get("FW_FILLET_SANE", "1") == "0":
        return True
    try:
        return abs(made.Volume - shape.Volume) < 0.5 * abs(shape.Volume)
    except Exception:
        return True


_FILLET_TRIAL_SCRIPT = named_fillet.TAKE_OVER + r"""
import json, os, sys
job = json.load(open(os.environ["FW_FILLET_JOB"]))
out = open(job["out"], "a")
def say(text):
    out.write(text + "\n"); out.flush(); os.fsync(out.fileno())
try:
    shape = take_over(job["brep"])
except Exception as e:
    say("load failed %s" % e)
    os._exit(0)
for k in job["todo"]:
    say("%d start" % k)
    ok = made = False
    try:
        picks = job["sets"][k]
        if isinstance(picks[0], str):
            sizes = job["radius"] if isinstance(job["radius"], list) else [job["radius"]]     # or (at the start, at the end)
            made = shape.makeFillet(*sizes, [shape.getElement(n) for n in picks])
        else:       # (edge, radius at its start, at its end): only Part's own feature takes them
            import FreeCAD
            doc = FreeCAD.newDocument()
            base, fillet = doc.addObject("Part::Feature", "Base"), doc.addObject("Part::Fillet", "Fillet")
            base.Shape, fillet.Base = shape, base
            fillet.Edges = [(int(n[4:]), a, b) for n, a, b in picks]
            doc.recompute()
            made = fillet.Shape
        ok = (not made.isNull()) and made.isValid() and made.Volume > 0
        if ok and os.environ.get("FW_FILLET_SANE", "1") != "0":
            # fillet sanity r1: OCCT can return a "valid" fillet that is garbage (CrutchPart1 Fillet3 on all 12
            # seams: volume 1e10 on a 170 cm3 part); scoring it hangs the boolean. A fillet changes the volume
            # by less than half the part
            ok = abs(made.Volume - shape.Volume) < 0.5 * abs(shape.Volume)
    except Exception:
        ok = False
    say("%d %s" % (k, "ok" if ok else "bad" if made and not made.isNull() else "fail"))
os._exit(0)
"""


def _freecad_cmd():
    """The console FreeCAD next to this one (None if not found)."""
    try:
        import FreeCAD
        home = FreeCAD.getHomePath()
    except Exception:
        return None
    for name in ("freecadcmd.exe", "FreeCADCmd.exe", "freecadcmd", "FreeCADCmd"):
        path = os.path.join(home, "bin", name)
        if os.path.isfile(path):
            return path
    return None


def _fillet_sandbox(shape, radius, sets, wait=None, single=False, lost=None, made=None):
    """r78: which candidate edge sets OCC can fillet, found in a separate freecadcmd so that a crash inside OCC
    (pin Fillet4: SIGSEGV in PartDesign::Fillet's recompute) takes down only that process. Each set is tried
    in turn; after a crash the run goes on in a new process from the set after the one that crashed.
    A list of True/False per set, or None when there is no freecadcmd or FW_FILLET_SANDBOX=0 (all built here
    as before). A run that takes longer than wait seconds is left to finish on its own (never stopped); the
    sets it has not reported are treated as failed.
    lost: a list that gets the number of each set that crashed or did not end in time.
    made: one for the number of each set that OCC made, broken ones too."""
    if os.environ.get("FW_FILLET_SANDBOX", "1") == "0" or (len(sets) < 2 and not single):
        return None   # r106: single=True tests one set too (r99's hurry path passed one set and was never tested)
    exe = _freecad_cmd()
    if exe is None:
        return None
    import shutil, subprocess, tempfile, time
    wait = wait or float(os.environ.get("FW_FILLET_SANDBOX_WAIT", "120"))
    folder = tempfile.mkdtemp(prefix="fw-fillet-")
    try:
        brep = os.path.join(folder, "base.brep")
        named_fillet.hand_over(shape, brep)
        script = os.path.join(folder, "fillet_trial.py")
        with open(script, "w") as fh:
            fh.write(_FILLET_TRIAL_SCRIPT)
        result = [None] * len(sets)
        todo = list(range(len(sets)))
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        runs = 0
        while todo and runs <= len(sets):
            runs += 1
            out = os.path.join(folder, "out%d.txt" % runs)
            job = os.path.join(folder, "job%d.json" % runs)
            with open(job, "w") as fh:
                json.dump({"brep": brep, "radius": radius, "sets": sets, "todo": todo, "out": out}, fh)
            env = dict(os.environ, FW_FILLET_JOB=job)
            proc = subprocess.Popen([exe, script], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL, creationflags=flags)
            end = time.monotonic() + wait
            from .import_wait import asked
            while proc.poll() is None and time.monotonic() < end and not asked():
                time.sleep(0.05)
            finished = proc.poll() is not None
            started = None
            try:
                lines = open(out).read().split("\n")
            except Exception:
                lines = []
            if any(line.startswith("load failed") for line in lines):
                return None
            for line in lines:
                bits = line.split()
                if len(bits) == 2 and bits[0].isdigit():
                    k = int(bits[0])
                    if bits[1] == "start":
                        started = k
                    else:
                        result[k] = bits[1] == "ok"
                        if made is not None and bits[1] != "fail":
                            made.append(k)
                        started = None
            if started is not None and lost is not None:
                lost.append(started)
            if not finished:
                break                        # still running: what it has not reported counts as failed
            if started is not None:
                result[started] = False      # it crashed on this set
            todo = [k for k in todo if result[k] is None]
            if todo and started is None:
                break                        # ended without a crash and without reporting the rest
        return [bool(r) for r in result]
    except Exception:
        return None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _decoded_subset(shape, radius, edges, rounds=8):
    """filletedges r4: the decoded edges OCCT can fillet together, adding them in order and leaving out each
    edge whose set fails (one sandbox run per edge left out: the prefixes of the list are tried in turn and
    the first failing one names the edge). None when the sandbox can't run or too many fail."""
    cur = list(edges)
    for _ in range(rounds):
        ok = _fillet_sandbox(shape, radius, [cur[:k] for k in range(1, len(cur) + 1)], single=True)
        if ok is None or len(ok) != len(cur):
            return None
        if all(ok):
            return cur
        k = ok.index(False)
        if cur == list(edges) and len(cur) > rounds:
            # a long chain that fails as a whole takes more rounds than there are: leave out what fails by itself (AX-103C)
            alone = _fillet_sandbox(shape, radius, [[edge] for edge in cur])
            if alone and len(alone) == len(cur) and rounds < alone.count(False) < len(cur):
                cur = [edge for edge, fine in zip(cur, alone) if fine]
                continue
        if k == 0 and len(cur) == 1:
            return None
        cur.pop(k)
        if not cur:
            return None
    return None


def _first_face_ahead(o, cut, big, curved_only=False):
    """(face name, hit points) of the base solid's face that the extrusion meets first, seen from points just
    inside the profile's edges (up to surface: the surface is not decoded, the nearest face ahead stands in
    for it); None unless every sample point meets the same face."""
    base = getattr(o, "BaseFeature", None)
    profile = o.Profile[0] if isinstance(o.Profile, tuple) else o.Profile
    if base is None or base.Shape.isNull() or profile is None:
        return None
    if not profile.Shape.Edges:
        profile.recompute()  # a region copy made for this variant has not been computed yet
    try:
        wires = [Part.Wire(es) for es in Part.sortEdges(profile.Shape.Edges)]
        region = Part.makeFace(wires, "Part::FaceMakerBullseye")
    except Exception:
        return None
    centre = region.CenterOfMass
    starts = []
    for edge in region.Edges:
        for k in range(8):
            q = edge.valueAt(edge.FirstParameter + (k + 0.5) / 8 * (edge.LastParameter - edge.FirstParameter))
            point = q + (centre - q) * 0.02
            if region.isInside(point, 1e-6, True):
                starts.append(point)
    normal = profile.Placement.Rotation.multVec(V(0, 0, 1))
    if bool(o.Reversed) != bool(cut):
        normal = -normal
    faces = base.Shape.Faces
    chosen, hits = set(), []
    for start in starts:
        ray = Part.LineSegment(start, start + normal * big).toShape()
        best = None
        for index, face in enumerate(faces, 1):
            if curved_only and type(face.Surface).__name__ == "Plane":
                continue
            try:
                section = ray.section(face)
            except Exception:
                continue
            for vertex in section.Vertexes:
                t = (vertex.Point - start).dot(normal)
                if t > 1e-6 and (best is None or t < best[0]):
                    best = (t, "Face%d" % index, vertex.Point)
        if best is None:
            return None
        chosen.add(best[1])
        hits.append(best[2])
    return (chosen.pop(), hits) if len(chosen) == 1 else None


def _end_on_patch(o, shape, what):
    """End o at a face that is no face of the body: shape, carried into the body by a shape binder."""
    patch = o.Document.addObject("Part::Feature", "UpTo%s" % what.capitalize())
    patch.Label = "%s up-to %s" % (o.Label, what)
    patch.Shape = shape
    patch.Visibility = False
    body = o.getParentGeoFeatureGroup()
    binder = body.newObject("PartDesign::ShapeBinder", "UpTo%sBinder" % what.capitalize())
    binder.Label = "%s up to %s" % (o.Label, what)
    binder.Support = [(patch, ("Face1",))]
    binder.Visibility = False
    binder.recompute()
    o.Type = "UpToFace"
    o.UpToFace = (binder, ["Face1"])


def _reach(sk, edges, sheet, start, far):
    """How far an extrusion of the edges of sk that starts at start, on the side of far, goes until all of it is at
    sheet; far where it doesn't get there. Distances along the normal of the sketch, from where it starts."""
    normal, sense = sk.Placement.Rotation.multVec(V(0, 0, 1)), 1.0 if far > 0 else -1.0
    ways = []
    for edge in edges:
        for i in range(8):
            point = sk.Placement.multVec(edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * (i + 0.5) / 8))
            apart, met, _info = Part.makeLine(point + normal * start, point + normal * (start + far)).distToShape(sheet)
            if apart < 1e-6:
                ways.append(min((pair[0] - point).dot(normal) * sense - start * sense for pair in met))
    return sense * max(ways) if ways and max(ways) > 1e-6 else far


def _end_on_sheet(o, sheet):
    """End o at a surface body of the file, which a shape binder carries into the body."""
    patch = o.Document.addObject("Part::Feature", "UpToSurface")
    patch.Label = "%s up-to surface" % o.Label
    patch.Shape = sheet
    patch.Visibility = False
    binder = o.getParentGeoFeatureGroup().newObject("PartDesign::ShapeBinder", "UpToSurfaceBinder")
    binder.Label = "%s up to surface" % o.Label
    binder.Support = [(patch, ("",))]
    binder.Visibility = False
    binder.recompute()
    faces = tuple("Face%d" % number for number in range(1, len(sheet.Faces) + 1))
    if len(faces) == 1:
        o.Type, o.UpToFace = "UpToFace", (binder, list(faces))
        return
    o.Type = "UpToShape"
    o.UpToShape = [(binder, faces)]
    # these are meant as they are: swstyle.upbody would take them for a picked body
    o.addProperty("App::PropertyInteger", "FwUpToSurface", "Part Design", "Up To Surface: the faces in Up To Shape", 0, False, True)
    o.FwUpToSurface = len(faces)


def _end_on_named(o, end, big):
    """End o at the face of the body that lies on end, the stored face the file names. When the profile runs past
    that face or the body has lost it, at the whole surface. OCC can stop somewhere else without an error (piston
    female): the solid must have a face there."""
    from . import named_face
    base = o.BaseFeature
    for name in named_face.on(base.Shape, end)[:3] if base is not None and not base.Shape.isNull() else ():
        o.Type = "UpToFace"
        o.UpToFace = (base, [name])
        if o.recompute(True) and not o.Shape.isNull() and named_face.on(_prism(o), end):
            return
        # OCC can't end on a round face that the profile only just reaches (AX108C: a boss as wide as the ball). Together
        # with the face beside it, it can
        face = base.Shape.getElement(name)
        beside = [number for number, other in enumerate(base.Shape.Faces, 1) if type(face.Surface).__name__ != "Plane"
                  and not other.isSame(face) and any(a.isSame(b) for a in face.Edges for b in other.Edges)]
        if beside:
            o.Type = "UpToShape"
            o.UpToShape = [(base, [name, "Face%d" % beside[0]])]
            if o.recompute(True) and not o.Shape.isNull() and named_face.on(_prism(o), end):
                # these two are meant as they are: swstyle.upbody would take them for a picked body
                o.addProperty("App::PropertyInteger", "FwUpToSurface", "Part Design", "Up To Surface: the faces in Up To Shape",
                              0, False, True)
                o.FwUpToSurface = 2
                return
            o.UpToShape = []
    if type(end.Surface).__name__ == "Plane":
        shape = Part.Plane(end.Surface.Position, end.Surface.Axis).toShape(-big, big, -big, big)
    else:
        hits = [hit for _point, hit in _profile_hits(o.Profile[0], end.Surface)]
        if not hits:
            raise ValueError("the profile does not meet the named face")
        shape = _surface_patch(end, hits)
    _end_on_patch(o, shape, "surface")
    if not (o.recompute(True) and named_face.on(_prism(o), end)):
        raise ValueError("the extrusion does not end on the named face")


def _profile_hits(profile, surface, steps=4):
    """[(point, hit)]: where the lines through the profile along its normal meet surface."""
    if not profile.Shape.Edges:
        profile.recompute()
    normal = profile.Placement.Rotation.multVec(V(0, 0, 1))
    hits = []
    for edge in profile.Shape.Edges:
        for step in range(steps):
            point = edge.valueAt(edge.FirstParameter + step / steps * (edge.LastParameter - edge.FirstParameter))
            met = Part.Line(point, point + normal).intersect(surface)
            points = [V(q.X, q.Y, q.Z) for q in (met[0] if met else ())]
            if points:
                hits.append((point, min(points, key=lambda q: (q - point).Length)))
    return hits


def _farthest_hit(profile, surface):
    """How far along its normal the profile reaches the farthest point of surface, or None when surface lies on both
    sides of the sketch."""
    normal = profile.Placement.Rotation.multVec(V(0, 0, 1))
    far = [(hit - point).dot(normal) for point, hit in _profile_hits(profile, surface, 16)]
    return max(far, key=abs) if far and (min(far) > 1e-6 or max(far) < -1e-6) else None


def _prism(o):
    """What the feature o adds or takes away, in the coordinates of the body: o keeps it in its own placement. That is the
    place of the body's first sketch, so it only makes no difference when that one lies on the Front Plane."""
    shape = o.AddSubShape.copy()
    shape.Placement = o.Placement.multiply(shape.Placement)
    return shape


def _tool_of(o):
    """_prism of the feature o, or None when it adds and takes away nothing."""
    tool = getattr(o, "AddSubShape", None)
    return None if tool is None or tool.isNull() else _prism(o)


def _stops_before(o, surface):
    """True when nothing that the extrusion o adds to the body, or takes from it, lies past surface."""
    profile, base = o.Profile[0], o.BaseFeature
    if base is None or base.Shape.isNull() or o.AddSubShape.isNull():
        return False
    normal, at = profile.Placement.Rotation.multVec(V(0, 0, 1)), profile.Placement.Base
    changed = _prism(o).common(base.Shape) if o.TypeId == "PartDesign::Pocket" else _prism(o).cut(base.Shape)
    near = 1e-3 * max(1.0, changed.BoundBox.DiagonalLength)
    for point in changed.tessellate(near)[0]:
        far = (point - at).dot(normal)
        met = Part.Line(point, point + normal).intersect(surface)
        hits = [(V(q.X, q.Y, q.Z) - at).dot(normal) for q in (met[0] if met else ())]
        hits = [abs(d) for d in hits if d * far > 0]
        if hits and abs(far) > min(hits) + near:
            return False
    return True


def _surface_patch(face, hits):
    """The untrimmed surface of face over the part of it the extrusion meets (holes in the face closed):
    FreeCAD's Up to face fails on a face with a hole where the profile crosses it, and on a whole closed
    cylinder seen from inside, so the surface is cut to the hits' span plus a margin."""
    surface = face.Surface
    u0, u1, v0, v1 = face.ParameterRange
    ranges = []
    for axis, lo, hi, periodic in ((0, u0, u1, surface.isUPeriodic()), (1, v0, v1, surface.isVPeriodic())):
        if not periodic:
            ranges.append((lo, hi))
            continue
        period = surface.UPeriod() if axis == 0 else surface.VPeriod()
        values = [surface.parameter(q)[axis] for q in hits]
        ref = values[0]
        values = [ref + math.remainder(x - ref, period) for x in values]
        a, b = min(values), max(values)
        margin = min(0.25 * period, max(0.1 * period, b - a))
        a, b = a - margin, b + margin
        if b - a >= period:
            a, b = ref - 0.45 * period, ref + 0.45 * period
        ranges.append((a, b))
    (a, b), (c, d) = ranges
    return surface.toShape(a, b, c, d)




def fillet_signature(shape, ref, radius, samples=(0.2, 0.5, 0.8), min_hits=None, deadline=None):
    """Edge names ("EdgeN") of shape that a constant-radius fillet rounded in ref, the stored solid.

    At a point p of a sharp edge between faces with unit outward normals n1, n2, the rolling ball
    of a fillet has its centre c = p + k (n1 + n2), with k = -radius / (1 + n1.n2) on a convex
    edge (material removed) and +radius / (1 + n1.n2) on a concave one (material added). The edge
    was filleted when, at every sample point, the stored solid's surface is exactly one radius
    from c and p lies on the side the fillet left (outside the solid for convex, inside for concave).
    Built by the SOLIDWORKS 2025 thread (sw2025tree050-r4); used here for every file year."""
    if shape is None or ref is None or ref.isNull() or not radius:
        return []
    surface = _ref_surface(ref)
    tol = max(2e-3, 1e-4 * radius)

    on = _near_test(ref, surface, tol)

    def rounded(p, n1, n2, faces=None):
        inside = ref.isInside(p, tol, True)
        k = radius / (1 + n1.dot(n2)) * (1 if inside else -1)
        c = p + (n1 + n2) * k
        # Local test: the fillet arc between the two tangent points lies on the stored surface
        # and the sharp corner p does not. (The older "nearest surface is one radius from c"
        # test failed next to walls thinner than 2 radii: 8020-angle Fillet1 found 1 of 3 edges.)
        s = -1 if inside else 1          # tangent points: c + s*R*n (convex), c - R*n (concave)
        if faces and any(type(fc.Surface).__name__ != "Plane" for fc in faces):
            # A curved face: the ball touches it away from p, where its normal is not n1/n2
            # (connector_xt30_male Fillet3: R0.15 where a flat wall meets an R2.15 arc at a shallow
            # angle, tangent points 0.6 mm from the corner). Solve again with the tangent planes at
            # the points the ball touches, in the section through p across the edge.
            c = _ball_centre(p, c, faces, s * radius) or c
            n1, n2 = (_normal_near(fc, c) for fc in faces)
            if n1 is None or n2 is None:
                return False
        m = p - c
        if m.Length < 1e-12 or on(p):
            return False
        m = m * (1.0 / m.Length)
        arc = []
        for d in (n1 * s, n2 * s):
            h = d + m
            arc.append(c + h * (radius / h.Length) if h.Length > 1e-12 else None)
        arc.append(c + m * radius)
        return all(q is not None and on(q) for q in arc)

    need = len(samples) if min_hits is None else min_hits
    out = []
    import time
    for index, _edge, rows in _edge_frames(shape, tol, samples, partial=min_hits is not None):
        if deadline is not None and time.monotonic() > deadline:
            # r65: the edges found so far (saddle Fillet1: 220 s on the loft's curved faces)
            break
        hits = 0
        faces = shape.ancestorsOfType(_edge, Part.Face)
        for row in rows:
            if row is not None and rounded(*row, faces=faces):
                hits += 1
            elif min_hits is None:
                break
        if hits >= need:
            out.append("Edge%d" % index)
    return out


def _normal_near(face, point):
    """Outward normal of face at the point of its surface nearest to point (None if not found)."""
    try:
        return face.normalAt(*face.Surface.parameter(point))
    except Exception:
        return None


def _ball_centre(p, c, faces, offset, rounds=12):
    """Centre of the ball of radius |offset| that touches both faces' surfaces, in the plane through p
    across the edge, starting from c: each round takes the tangent planes at the surface points nearest
    to c and solves n_i . c = n_i . q_i - offset (offset = s * radius, as in fillet_signature) with
    t . c = t . p. None if it does not settle."""
    def solve(rows, rhs):
        (a, b, cc), (d, e, f), (g, h, i) = rows
        det = a * (e * i - f * h) - b * (d * i - f * g) + cc * (d * h - e * g)
        if abs(det) < 1e-12:
            return None
        x = (rhs[0] * (e * i - f * h) - b * (rhs[1] * i - f * rhs[2]) + cc * (rhs[1] * h - e * rhs[2])) / det
        y = (a * (rhs[1] * i - f * rhs[2]) - rhs[0] * (d * i - f * g) + cc * (d * rhs[2] - rhs[1] * g)) / det
        z = (a * (e * rhs[2] - rhs[1] * h) - b * (d * rhs[2] - rhs[1] * g) + rhs[0] * (d * h - e * g)) / det
        return V(x, y, z)

    for _ in range(rounds):
        rows, rhs = [], []
        for fc in faces:
            try:
                q = fc.Surface.value(*fc.Surface.parameter(c))
            except Exception:
                return None
            n = _normal_near(fc, c)
            if n is None:
                return None
            rows.append((n.x, n.y, n.z))
            rhs.append(n.dot(q) - offset)
        t = V(*rows[0]).cross(V(*rows[1]))
        if t.Length < 1e-9:
            return None
        t = t * (1.0 / t.Length)
        rows.append((t.x, t.y, t.z))
        rhs.append(t.dot(p))
        new = solve(rows, rhs)
        if new is None:
            return None
        if (new - c).Length < 1e-9:
            return new
        c = new
    return c


def chamfer_signature(shape, ref, d1, d2=None, samples=(0.2, 0.5, 0.8), min_hits=None):
    """Edge names of shape that a planar chamfer with legs d1 (and d2, default d1) cut in ref.

    At p on a sharp edge, t1 is the direction in face 1 perpendicular to the edge pointing away
    from it, t1 = s * unit(n2 - (n1.n2) n1), likewise t2; s = -1 on a convex edge (p outside the
    stored solid: material removed), +1 on a concave one (p inside: material added). The chamfer's
    boundary points q1 = p + a t1 and q2 = p + b t2, and their midpoint on the chamfer face, all lie
    on the stored solid's surface while p does not, for (a, b) = (d1, d2) or (d2, d1)."""
    if shape is None or ref is None or ref.isNull() or not d1:
        return []
    d2 = d2 or d1
    surface = _ref_surface(ref)
    tol = max(2e-3, 1e-4 * max(d1, d2))

    on = _near_test(ref, surface, tol)

    out = []
    if min_hits is not None:
        # r54: an edge chamfered over only part of its length (a later Fillet or cut took the ends: knee
        # Chamfer1 before Fillet1 R100 and Fillet2; table Chamfer1 before Cut-Extrude3 and Mirror1): the same
        # legs must fit at min_hits of the samples
        for index, _edge, rows in _edge_frames(shape, tol, samples, partial=True):
            hits = {(d1, d2): 0, (d2, d1): 0}
            for row in rows:
                if row is None:
                    continue
                p, n1, n2 = row
                cos = n1.dot(n2)
                t1 = n2 - n1 * cos
                t2 = n1 - n2 * cos
                if t1.Length < 1e-9 or t2.Length < 1e-9 or on(p):
                    continue
                s = 1 if ref.isInside(p, tol, True) else -1
                t1 = t1 * (s / t1.Length)
                t2 = t2 * (s / t2.Length)
                for a, b in hits:
                    if on(p + t1 * a) and on(p + t2 * b) and on(p + (t1 * a + t2 * b) * 0.5):
                        hits[(a, b)] += 1
            if max(hits.values()) >= min_hits:
                out.append("Edge%d" % index)
        return out
    for index, _edge, rows in _edge_frames(shape, tol, samples):
        legs = {(d1, d2), (d2, d1)}
        for p, n1, n2 in rows:
            s = 1 if ref.isInside(p, tol, True) else -1
            cos = n1.dot(n2)
            t1 = n2 - n1 * cos
            t2 = n1 - n2 * cos
            if t1.Length < 1e-9 or t2.Length < 1e-9 or on(p):
                legs = set()
                break
            t1 = t1 * (s / t1.Length)
            t2 = t2 * (s / t2.Length)
            legs = {(a, b) for a, b in legs
                    if on(p + t1 * a) and on(p + t2 * b) and on(p + (t1 * a + t2 * b) * 0.5)}
            if not legs:
                break
        if legs:
            out.append("Edge%d" % index)
    return out



def _depth_frames(planes, lines, segs, depth, on_line):
    """r42, the face_frames fallback for a line-only profile whose lines do not all lie on stored edges
    with the sketch origin at the projected model origin. Older files place a face sketch's origin
    elsewhere (hook Cut-Extrude4: 61.44 mm along x), so the in-plane shift is found too: two
    non-parallel profile lines are laid on stored straight edges in the face, which fixes the shift.
    With a depth (a blind extrude) only faces with a parallel stored face at that depth are tried.
    A frame needs two non-parallel lines on edges; most lines on edges first."""
    axes = (V(1, 0, 0), V(0, 1, 0), V(0, 0, 1))
    found, seen = [], set()
    if len(segs) < 2:
        return found
    for n, d in planes:
        if depth and not any(abs(abs(n.dot(m)) - 1) < 1e-6 and abs(abs(e * n.dot(m) - d) - depth) < 1e-3
                             for m, e in planes):
            continue
        for sign in (1, -1):
            z = n * sign
            origin = z * (d * sign)
            flat = [(q, w) for q, w in lines if abs(w.dot(z)) < 1e-6 and abs(z.dot(q) - d * sign) < 1e-3]
            if not flat:
                continue
            for axis in axes:
                if abs(axis.dot(z)) > 1e-6:
                    continue
                for flip in (1, -1):
                    x = axis * flip
                    y = z.cross(x)

                    def place(g, shift):
                        p0 = origin + x * (g["start"][0] + shift[0]) + y * (g["start"][1] + shift[1])
                        p1 = origin + x * (g["end"][0] + shift[0]) + y * (g["end"][1] + shift[1])
                        return p0, p1

                    def d2(g):
                        dx, dy = g["end"][0] - g["start"][0], g["end"][1] - g["start"][1]
                        k = math.hypot(dx, dy)
                        return dx / k, dy / k
                    ordered = sorted(segs, key=lambda g: -math.hypot(g["end"][0] - g["start"][0],
                                                                    g["end"][1] - g["start"][1]))
                    a = ordered[0]
                    da = d2(a)
                    b = next((g for g in ordered[1:] if abs(da[0] * d2(g)[1] - da[1] * d2(g)[0]) > 1e-6), None)
                    if b is None:
                        continue
                    db = d2(b)
                    na, nb = (-da[1], da[0]), (-db[1], db[0])

                    def offsets(g, dg, ng):
                        out = []
                        wdir = x * dg[0] + y * dg[1]
                        for q, w in flat:
                            if abs(abs(w.dot(wdir)) - 1) > 1e-6:
                                continue
                            r = q - origin
                            target = r.dot(x) * ng[0] + r.dot(y) * ng[1]
                            out.append(target - (g["start"][0] * ng[0] + g["start"][1] * ng[1]))
                        return out
                    det = na[0] * nb[1] - na[1] * nb[0]
                    for ta in offsets(a, da, na):
                        for tb in offsets(b, db, nb):
                            shift = ((ta * nb[1] - tb * na[1]) / det, (na[0] * tb - nb[0] * ta) / det)
                            hits, ends = 0, []
                            for g in segs:
                                p0, p1 = place(g, shift)
                                u = (p1 - p0).normalize()
                                if any(abs(abs(u.dot(w)) - 1) < 1e-6 and on_line(p0, q, w) and on_line(p1, q, w)
                                       for q, w in flat):
                                    hits += 1
                                ends.append((round(p0.x, 4), round(p0.y, 4), round(p0.z, 4)))
                            if hits < 2:
                                continue
                            key = (tuple(sorted(ends)), tuple(round(v, 6) for v in z))
                            if key in seen:
                                continue
                            seen.add(key)
                            o = origin + x * shift[0] + y * shift[1]
                            found.append((-hits, len(found), App.Placement(o, App.Rotation(x, y, z, "ZXY"))))
                            if depth:
                                # the profile's edges are often on the far face (a cut's floor, a boss's
                                # top): the sketch itself is then on the face at the depth from it
                                for k in (1, -1):
                                    far = d * sign + k * depth
                                    if any(abs(abs(z.dot(m)) - 1) < 1e-6 and abs(e * z.dot(m) - far) < 1e-3
                                           for m, e in planes):
                                        found.append((-hits, len(found) - 0.5,
                                                      App.Placement(o + z * (k * depth),
                                                                    App.Rotation(x, y, z, "ZXY"))))
    found.sort(key=lambda t: (t[0], t[1]))
    return found


def _arc_shift_frames(planes, circles, lines, s):
    """r43, after face_frames and round_profile_candidates found nothing: a face sketch with arcs whose
    origin is not the projected model origin (arm left Sketch6, two concentric arcs and four lines,
    drawn 94.8 mm off). The biggest arc's centre is laid on each stored circle of its radius whose
    axis is the face normal and whose centre is in the face; a frame is kept only when every arc then
    lies on a stored circle. Most lines on stored edges first."""
    arcs = [g for g in s["segments"] if g["kind"] == "arc" and not g.get("construction")]
    segs = [g for g in s["segments"] if g["kind"] == "line" and not g.get("construction")
            and math.hypot(g["end"][0] - g["start"][0], g["end"][1] - g["start"][1]) > 1e-7]
    if not arcs:
        return []
    big = max(arcs, key=lambda g: g["radius"])
    axes = (V(1, 0, 0), V(0, 1, 0), V(0, 0, 1))

    def on_line(p, q, u):
        r = p - q
        return (r - u * r.dot(u)).Length < 1e-3
    found, seen = [], set()
    for n, d in planes:
        for sign in (1, -1):
            z = n * sign
            origin = z * (d * sign)
            rings = [cc for cc, r, ax in circles if abs(r - big["radius"]) < 1e-6 * max(1.0, r)
                     and abs(abs(ax.dot(z)) - 1) < 1e-6 and abs(z.dot(cc) - d * sign) < 1e-3]
            if not rings:
                continue
            for axis in axes:
                if abs(axis.dot(z)) > 1e-6:
                    continue
                for flip in (1, -1):
                    x = axis * flip
                    y = z.cross(x)
                    for cc in rings:
                        o = cc - x * big["center"][0] - y * big["center"][1]
                        ok = True
                        for a in arcs:
                            c = o + x * a["center"][0] + y * a["center"][1]
                            if not any(abs(r - a["radius"]) < 1e-6 * max(1.0, r) and (c - c2).Length < 1e-3
                                       and abs(abs(ax.dot(z)) - 1) < 1e-6 for c2, r, ax in circles):
                                ok = False
                                break
                        if not ok:
                            continue
                        hits, ends = 0, []
                        for g in segs:
                            p0 = o + x * g["start"][0] + y * g["start"][1]
                            p1 = o + x * g["end"][0] + y * g["end"][1]
                            u = (p1 - p0).normalize()
                            if any(abs(abs(u.dot(w)) - 1) < 1e-6 and on_line(p0, q, w) and on_line(p1, q, w)
                                   for q, w in lines):
                                hits += 1
                        for a in arcs:
                            for key in ("start", "end"):
                                q = o + x * a[key][0] + y * a[key][1]
                                ends.append((round(q.x, 4), round(q.y, 4), round(q.z, 4)))
                        key = (tuple(sorted(ends)), tuple(round(v, 6) for v in z))
                        if key in seen:
                            continue
                        seen.add(key)
                        found.append((-hits, len(found), App.Placement(o, App.Rotation(x, y, z, "ZXY"))))
    found.sort(key=lambda t: (t[0], t[1]))
    return found


PRINCIPAL_ROWS = (
    (1, 0, 0, 0, 1, 0, 0, 0, 1),      # XY, normal +Z (Front)
    (1, 0, 0, 0, -1, 0, 0, 0, -1),    # XY, normal -Z
    (1, 0, 0, 0, 0, -1, 0, 1, 0),     # XZ, normal +Y (Top)
    (1, 0, 0, 0, 0, 1, 0, -1, 0),     # XZ, normal -Y (bolts' and nut's Flange profile)
    (0, 0, 1, 0, 1, 0, -1, 0, 0),     # YZ, normal +X
    (0, 0, -1, 0, 1, 0, 1, 0, 0),     # YZ, normal -X (Right; base_plunger Sketch3)
)
PRINCIPAL_NAMES = ("XY +Z", "XY -Z", "XZ +Y", "XZ -Y", "YZ +X", "YZ -X")


def principal_placements():
    """r60: the six origin-plane frames (rotation rows as in the reader's to_model), origin at the model origin."""
    out = []
    for r in PRINCIPAL_ROWS:
        m = App.Matrix(r[0], r[1], r[2], 0, r[3], r[4], r[5], 0, r[6], r[7], r[8], 0, 0, 0, 0, 1)
        out.append(App.Placement(m))
    return out


def revolve_frames(circles, s, angle):
    """r43: the frame of a face-search sketch (no stored frame) that a full revolve uses (bolt and nut
    "Flange" profiles). Its one centerline is the revolve axis; every profile end point off the axis
    must lie on a stored circle about that axis (radius = distance from the centerline, centre at the
    point's height along it). The turn about the axis does not change a 360 degree revolve, so it is
    fixed arbitrarily. Partial revolves, sketches with no or several centerlines, and more than four
    fitting frames are refused (empty list)."""
    if angle < 2 * math.pi - 1e-6:
        return []
    axes = [g for g in s["segments"] if g["kind"] == "line" and g.get("construction")]
    if len(axes) != 1:
        return []
    ax2 = axes[0]
    ux, uy = ax2["end"][0] - ax2["start"][0], ax2["end"][1] - ax2["start"][1]
    k = math.hypot(ux, uy)
    if k < 1e-9:
        return []
    ux, uy = ux / k, uy / k
    a0 = ax2["start"]
    pts = []
    for g in s["segments"]:
        if g.get("construction"):
            continue
        for key in ("start", "end"):
            if key not in g:
                continue
            px, py = g[key][0] - a0[0], g[key][1] - a0[1]
            h, r = px * ux + py * uy, abs(-px * uy + py * ux)
            if r > 1e-6 and not any(abs(h - h2) < 1e-7 and abs(r - r2) < 1e-7 for h2, r2 in pts):
                pts.append((h, r))
    if not pts:
        return []
    h0, r0 = max(pts, key=lambda t: t[1])
    out, seen = [], set()
    for cc, r, ax in circles:
        if abs(r - r0) > 1e-6 * max(1.0, r):
            continue
        for sign in (1, -1):
            dr = ax * sign
            apt = cc - dr * h0
            if all(any(abs(r2 - r) < 1e-6 * max(1.0, r) and (c2 - (apt + dr * h)).Length < 1e-3
                       and abs(abs(a2.dot(dr)) - 1) < 1e-6 for c2, r2, a2 in circles) for h, r in pts):
                key = (round(apt.x, 4), round(apt.y, 4), round(apt.z, 4), round(dr.x, 6), round(dr.y, 6), round(dr.z, 6))
                if key in seen:
                    continue
                seen.add(key)
                helper = min((V(1, 0, 0), V(0, 1, 0), V(0, 0, 1)), key=lambda v: abs(v.dot(dr)))
                w = (helper - dr * helper.dot(dr)).normalize()
                x = dr * ux - w * uy
                y = dr * uy + w * ux
                z = x.cross(y)
                o = apt + dr * (-a0[0] * ux - a0[1] * uy) + w * (a0[0] * uy - a0[1] * ux)
                out.append(App.Placement(o, App.Rotation(x, y, z, "ZXY")))
    return out if len(out) <= 4 else []

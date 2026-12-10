"""Read the measured orthogonal view transform, bounds, and parent-binding record."""

from dataclasses import dataclass, replace
from math import isclose, isfinite
import re
from struct import pack, pack_into, unpack_from


UNFOLDED = pack("<3H", 0xffff, 1, 14) + b"moUnfoldedView"
WIDE = bytes.fromhex("ff fe ff")
ALIGNMENT_PREFIX = pack("<I8xId", 0xffffffff, 0xffffffff, 1.0) + WIDE + bytes(1)
RIGHT, TOP = 2, 3
BASIS = {
    RIGHT: (0, 0, 1, 0, 1, 0, -1, 0, 0),
    TOP: (1, 0, 0, 0, 0, 1, 0, -1, 0),
}


def near(first, second):
    return isclose(first, second, abs_tol=1e-12, rel_tol=0)


def archive_text(text):
    encoded = text.encode("utf-16-le")
    if not 1 <= len(encoded) // 2 < 255:
        raise ValueError("Expected a short Unicode view label")
    return WIDE + bytes((len(encoded) // 2,)) + encoded


def unique(data, needle):
    if data.count(needle) != 1:
        raise ValueError("Expected one measured view class declaration")
    return data.index(needle)


@dataclass(frozen=True)
class Transform:
    basis: tuple[float, ...]
    origin: tuple[float, float, float]
    scale: float

    @classmethod
    def read(cls, data, offset):
        cells = unpack_from("<13d", data, offset)
        return cls(cells[:9], cells[9:12], cells[12])

    def write(self, data, offset):
        pack_into("<13d", data, offset, *self.basis, *self.origin, self.scale)


@dataclass(frozen=True)
class Projection:
    label: str
    transform: Transform
    bounds: tuple[float, float, float, float]
    parent: int
    mode: int
    kind_tag: tuple[int, int]
    label_at: int
    transform_at: int
    bounds_at: int
    binding_at: int

    @property
    def center(self):
        x0, y0, x1, y1 = self.bounds
        return (x0 + x1) / 2, (y0 + y1) / 2

    def write(self, destination):
        self.transform.write(destination, self.transform_at)
        pack_into("<4d", destination, self.bounds_at, *self.bounds)
        pack_into("<2I2H", destination, self.binding_at, *self.kind_tag, self.parent, self.mode)


@dataclass(frozen=True)
class DisplayBinding:
    center_at: int
    axes_at: int
    outline: tuple[float, float, float, float]
    transform: Transform


def view_display(data, projection, *, paper_center=None):
    """Decode the pair of visible-display placements associated with a paper view."""
    candidates = []
    cx, cy = projection.center if paper_center is None else paper_center
    for center_at in range(106, len(data) - 400):
        x, y = unpack_from("<2d", data, center_at)
        if not (near(x, cx) and near(y, cy)):
            continue
        dupe = unpack_from("<2d", data, center_at + 384)
        if not (near(dupe[0], x) and near(dupe[1], y)):
            continue
        axes_at = center_at - 106
        matrix = Transform.read(data, axes_at)
        if not all(near(a, b) for a, b in zip(matrix.basis, projection.transform.basis, strict=True)):
            continue
        if not all(near(a + b, c) for a, b, c in zip(matrix.origin, (x, y, 0), projection.transform.origin)):
            continue
        if not near(matrix.scale, projection.transform.scale):
            continue
        model = unpack_from("<4d", data, center_at + 69)
        if not all(near(a, b) for a, b in zip(model, projection.bounds, strict=True)):
            continue
        outline = unpack_from("<4d", data, center_at + 37)
        left, low, right, high = outline
        if not left < model[0] < model[2] < right or not low < model[1] < model[3] < high:
            continue
        candidates.append(DisplayBinding(center_at, axes_at, outline, matrix))
    if len(candidates) != 1:
        raise ValueError(f"Expected one display binding for {projection.label}")
    return candidates[0]


def labels(data, names):
    declaration_at = unique(data, UNFOLDED)
    first_label_at = declaration_at + len(UNFOLDED) + 4
    suffix = data[first_label_at - 4:first_label_at]
    if suffix[:2] != bytes(2) or not unpack_from("<H", suffix, 2)[0] & 0x8000:
        raise ValueError("Unexpected unfolded-view initial name handle")
    for name in names:
        encoded = archive_text(name)
        hits = [match.start() for match in re.finditer(re.escape(encoded), data)
                if match.start() >= first_label_at and data[match.start() - 4:match.start()] == suffix]
        if len(hits) == 1:
            yield hits[0], name


def fits_basis(transform, basis, bounds):
    if not all(near(known, read) for known, read in zip(basis, transform.basis, strict=True)):
        return False
    x, y, z = transform.origin
    left, low, right, high = bounds
    tolerance = 1e-9
    return (left - tolerance <= x <= right + tolerance and low - tolerance <= y <= high + tolerance
            and isfinite(z) and abs(z) < 1 and 0 < transform.scale <= 100)


def read(data, view_names):
    """Find each explicitly named view with a guarded horizontal or vertical binding."""
    headers = sorted(labels(data, view_names))
    results = []
    for i, (label_at, label) in enumerate(headers):
        next_header = headers[i + 1][0] if i + 1 < len(headers) else len(data)
        end = min(next_header, label_at + 6500)
        candidate_records = []
        for match in re.finditer(re.escape(ALIGNMENT_PREFIX), data[label_at:end]):
            align_at = label_at + match.end()
            bounds_at = align_at - len(ALIGNMENT_PREFIX) - 32
            major, minor, parent, mode = unpack_from("<2I2H", data, align_at)
            if (major, minor) not in ((2, 0), (7, 1)) or not parent or mode not in BASIS:
                continue
            extents = unpack_from("<4d", data, bounds_at)
            left, low, right, high = extents
            if not (0 <= left < right < 1 and 0 <= low < high < 1):
                continue
            transforms = [(offset, transform) for offset in range(label_at, bounds_at - 103)
                          if fits_basis(transform := Transform.read(data, offset), BASIS[mode], extents)]
            if len(transforms) == 1:
                transform_at, transform = transforms[0]
                candidate_records.append(Projection(label, transform, extents, parent, mode, (major, minor),
                                                    label_at, transform_at, bounds_at, align_at))
        if len(candidate_records) > 1:
            raise ValueError(f"Ambiguous projected binding for {label}")
        results.extend(candidate_records)
    return {record.label: record for record in results}


def translate(projection, amount):
    """Translate the qualified binding in its permitted sheet direction."""
    if not isfinite(amount):
        raise ValueError("Projection displacement must be finite")
    dx, dy = (amount, 0) if projection.mode == RIGHT else (0, amount)
    x, y, z = projection.transform.origin
    transform = replace(projection.transform, origin=(x + dx, y + dy, z))
    left, low, right, high = projection.bounds
    return replace(projection, transform=transform, bounds=(left + dx, low + dy, right + dx, high + dy))

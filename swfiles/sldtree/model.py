# SPDX-License-Identifier: LGPL-2.1-or-later
"""Small neutral records shared by the native-format readers."""

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class NameRecord:
    """A UTF-16 object-name record in a ResolvedFeatures stream."""

    offset: int
    value: str
    object_id: int | None


@dataclass(frozen=True)
class ScalarRecord:
    """A named native scalar; lengths are metres and angles are radians."""

    offset: int
    name_offset: int
    value: float
    object_id: int | None
    radial_driving: bool | None = None
    linear_axis: str | None = None
    linear_driving: bool | None = None
    retired: bool = False


@dataclass
class SketchRecord:
    """Decoded sketch geometry owned by one native feature-name record."""

    owner_offset: int
    to_model: dict[str, Any]
    segments: list[dict[str, Any]] = field(default_factory=list)
    points: list[dict[str, Any]] = field(default_factory=list)
    relations: list[dict[str, Any]] = field(default_factory=list)
    dimensions: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    corner_on_origin: bool = False
    slots: list[dict[str, Any]] = field(default_factory=list)


def error(where: str, message: str) -> dict[str, str]:
    """Create one stable public diagnostic record."""

    return {"where": where, "error": message}

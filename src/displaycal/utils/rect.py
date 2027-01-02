"""Toolkit-neutral rectangle, used for display geometry."""

from __future__ import annotations

from typing import NamedTuple


class Rect(NamedTuple):
    """Rectangle with integer coordinates.

    Attributes:
        x (int): The left edge.
        y (int): The top edge.
        width (int): The width.
        height (int): The height.
    """

    x: int
    y: int
    width: int
    height: int

    def intersects(self, other: Rect) -> bool:
        """Return whether this rectangle overlaps another one.

        Rectangles that only share an edge don't overlap.

        Args:
            other (Rect): The rectangle to compare with.

        Returns:
            bool: True if the rectangles have a common area.
        """
        return (
            self.x < other.x + other.width
            and other.x < self.x + self.width
            and self.y < other.y + other.height
            and other.y < self.y + self.height
        )

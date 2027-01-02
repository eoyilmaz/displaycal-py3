"""The plain rectangle used for display geometries."""

import pytest

from displaycal.utils.rect import Rect


def test_fields_and_indices():
    """Callers use both the names and the indices."""
    rect = Rect(1, 2, 3, 4)
    assert (rect[0], rect[1], rect[2], rect[3]) == (1, 2, 3, 4)
    assert rect == (1, 2, 3, 4)
    assert rect[:2] == (1, 2)


@pytest.mark.parametrize(
    ("other", "expected"),
    [
        (Rect(50, 50, 100, 100), True),
        (Rect(10, 10, 5, 5), True),
        (Rect(-10, -10, 200, 200), True),
        (Rect(99, 99, 1, 1), True),
        # Displays placed side by side share an edge, but don't overlap
        (Rect(100, 0, 100, 100), False),
        (Rect(0, 100, 100, 100), False),
        (Rect(-100, 0, 100, 100), False),
        (Rect(300, 300, 10, 10), False),
    ],
)
def test_intersects(other, expected):
    """Only rectangles that overlap intersect, in either order."""
    rect = Rect(0, 0, 100, 100)
    assert rect.intersects(other) is expected
    assert other.intersects(rect) is expected

"""Tests for displaycal.color.cubeiterator."""

from __future__ import annotations

import pytest

from displaycal.color.cubeiterator import Cube3D


@pytest.mark.parametrize(
    "part",
    [
        slice(None),
        slice(0, 0),
        slice(5, 20),
        slice(20, 5),
        slice(-4, None),
        slice(60, 1000),
    ],
)
def test_slices_match_a_list(part: slice) -> None:
    """The multiprocess code splits the cube up like a list (#1299)."""
    cube = Cube3D(4)
    assert isinstance(cube[part], Cube3D)
    assert list(cube[part]) == list(cube)[part]


def test_slice_of_a_slice() -> None:
    """Every worker process splits its part up again."""
    cube = Cube3D(4)
    assert list(cube[10:40][5:12]) == list(cube)[15:22]
    assert list(cube[10:40][-2:]) == list(cube)[38:40]


def test_slice_with_a_step() -> None:
    """A cube only knows its first and last item."""
    with pytest.raises(ValueError, match="step"):
        Cube3D(4)[::2]

"""Tests for the ICC v2 text description tag (DisplayCAL.icc_profile.tags.text)."""

import pytest

from DisplayCAL.icc_profile import (
    ICCProfile,
    TextDescriptionType,
    uInt32Number_tohex,
)


def _create_desc(unicode_data, unicode_length):
    """Return a desc tag with the given Unicode part and an empty Macintosh part."""
    return TextDescriptionType(
        b"desc"
        + b"\0" * 4
        + uInt32Number_tohex(6)
        + b"ASCII\0"
        + b"\0" * 4
        + uInt32Number_tohex(unicode_length)
        + unicode_data
        + b"\0" * 70,
        "desc",
    )


def test_a_utf16_macintosh_part_is_read_as_utf16(data_path):
    """Some writers put UTF-16 (with its byte order mark) in the ScriptCode part.

    Read as Mac Roman it came out as '˛ˇ\\x00M\\x00o...' wherever the
    profile's name is shown.
    """
    profile = ICCProfile(
        str(
            data_path
            / "icc"
            / "Monitor 1 #1 2022-03-09 16-13 D6500 2.2 F-S XYZLUT+MTX.icc"
        )
    )

    assert profile.getDescription() == "Monitor 1 #1 2022-03-09 16-"


def test_a_plain_profile_keeps_its_description(data_path):
    profile = ICCProfile(
        str(
            data_path
            / "icc"
            / "UP2516D #1 2022-03-20 02-08 D6500 2.2 F-S XYZLUT+MTX.icc"
        )
    )

    assert (
        profile.getDescription()
        == "UP2516D #1 2022-03-20 02-08 D6500 2.2 F-S XYZLUT+MTX"
    )


@pytest.mark.parametrize(
    "bom, encoding",
    [(b"", "utf-16-be"), (b"\xfe\xff", "utf-16-be"), (b"\xff\xfe", "utf-16-le")],
)
def test_unicode_length_in_bytes(bom, encoding):
    """Some profiles store the number of bytes, not characters, see #1133."""
    # Long enough for twice the length to end past the tag data
    name = "Monit\xf6r" * 8
    data = bom + f"{name}\0".encode(encoding)

    desc = _create_desc(data, len(data))

    assert desc.Unicode == name
    assert str(desc) == name


def test_big_endian_text_after_little_endian_bom():
    """The wrong byte order mark is ignored, see #1133."""
    data = b"\xff\xfe" + "Monit\xf6r\0".encode("utf-16-be")

    assert _create_desc(data, len(data) // 2).Unicode == "Monit\xf6r"


def test_little_endian_text_starting_with_a_nul_byte():
    """A first character like U+4E00 doesn't make it big endian, see #1133."""
    data = b"\xff\xfe" + "\u4e00\u53f7\0".encode("utf-16-le")

    assert _create_desc(data, len(data) // 2).Unicode == "\u4e00\u53f7"


def test_little_endian_bom_without_text():
    """There is no Unicode description, so the ASCII one is used, see #1133."""
    desc = _create_desc(b"\xff\xfe", 1)

    assert "Unicode" not in desc
    assert str(desc) == "ASCII"

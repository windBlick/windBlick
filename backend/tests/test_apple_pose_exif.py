"""Pitch and roll derived from Apple's MakerNote AccelerationVector."""

from fractions import Fraction
from io import BytesIO

import pytest
from PIL import ExifTags, Image, TiffImagePlugin, TiffTags

from wind_turbine_visualization.image.camera_exif import read_camera_exif

TAG = ExifTags.Base


def _maker_note(vector: tuple[float, float, float], *, byte_order: bytes = b"MM"):
    """Build an Apple MakerNote whose IFD holds only AccelerationVector."""
    if byte_order == b"MM":
        header = b"MM\x00*\x00\x00\x00\x08"
    else:
        header = b"II*\x00\x08\x00\x00\x00"
    directory = TiffImagePlugin.ImageFileDirectory_v2(ifh=header)
    directory.tagtype[8] = TiffTags.SIGNED_RATIONAL
    directory[8] = tuple(
        TiffImagePlugin.IFDRational(
            *Fraction(value).limit_denominator(10**6).as_integer_ratio()
        )
        for value in vector
    )
    return b"Apple iOS\x00\x00\x01" + byte_order + directory.tobytes(offset=14)


def _exif(vector, *, orientation=6, make="Apple", lens=None, byte_order=b"MM"):
    exif = Image.Exif()
    exif[TAG.Make] = make
    exif_ifd = exif.get_ifd(ExifTags.IFD.Exif)
    exif_ifd[TAG.MakerNote] = _maker_note(vector, byte_order=byte_order)
    if lens:
        exif_ifd[TAG.LensModel] = lens
    return exif, orientation


def _read(vector, size=None, **kwargs):
    exif, orientation = _exif(vector, **kwargs)
    if size is None:  # raster shape a real iPhone stores for this orientation
        size = (3024, 4032) if orientation in (6, 8) else (4032, 3024)
    return read_camera_exif(exif, size=size, orientation=orientation)


def test_makernote_roundtrip_from_a_real_iphone_value():
    # Values reported by exiftool for an upright iPhone portrait photo.
    result = _read((0.02726013774, -1.002164364, 0.007620722521))
    assert result.pitch_deg.value == pytest.approx(0.436, abs=0.01)
    assert result.roll_deg.value == pytest.approx(1.559, abs=0.01)
    assert result.roll_deg.derived
    assert "AccelerationVector" in result.pitch_deg.tags


@pytest.mark.parametrize("byte_order", [b"MM", b"II"])
def test_both_byte_orders_are_read(byte_order):
    result = _read((0.0, -1.0, 0.0), byte_order=byte_order)
    assert result.pitch_deg.value == pytest.approx(0)
    assert result.roll_deg.value == pytest.approx(0)


def test_camera_pointing_up_has_positive_pitch():
    # Camera aims above the horizon: gravity gains a +z component, z = sin(pitch).
    result = _read((0.0, -0.5, 0.8660254))
    assert result.pitch_deg.value == pytest.approx(60, abs=0.01)


def test_flat_phone_camera_down_is_minus_90_pitch_without_roll():
    result = _read((0.0, 0.0, -1.0))
    assert result.pitch_deg.value == pytest.approx(-90, abs=0.01)
    assert result.roll_deg is None


def test_positive_roll_when_image_right_is_lower():
    # Upright portrait: device +x is image-right; gravity along +x means it is low.
    result = _read((0.5, -0.8660254, 0.0))
    assert result.roll_deg.value == pytest.approx(30, abs=0.01)


@pytest.mark.parametrize(
    ("orientation", "vector"),
    [
        (6, (0.5, -0.8660254, 0.0)),
        (8, (-0.5, 0.8660254, 0.0)),
        (1, (-0.8660254, -0.5, 0.0)),
        (3, (0.8660254, 0.5, 0.0)),
    ],
)
def test_same_physical_tilt_gives_same_roll_in_every_orientation(orientation, vector):
    assert _read(vector, orientation=orientation).roll_deg.value == pytest.approx(
        30, abs=0.01
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"make": "Google"},
        {"lens": "iPhone 15 front camera 2.69mm f/1.9"},
    ],
)
def test_unsupported_sources_yield_nothing(kwargs):
    result = _read((0.0, -1.0, 0.0), **kwargs)
    assert result.pitch_deg is None and result.roll_deg is None


@pytest.mark.parametrize(
    ("orientation", "size"),
    [(1, (1536, 2048)), (3, (1536, 2048)), (6, (2048, 1536)), (8, (2048, 1536))],
)
def test_resaved_file_infers_roll_from_gravity_instead_of_the_tag(orientation, size):
    # A portrait raster tagged orientation 1 was rotated before saving. Using the
    # landscape axis table would give 91.7 degrees. Gravity says upright portrait.
    result = _read((0.028, -0.9604, 0.3011), orientation=orientation, size=size)
    assert result.pitch_deg.value == pytest.approx(17.4, abs=0.05)
    assert result.roll_deg.value == pytest.approx(1.67, abs=0.01)
    # The absent Orientation tag marks the roll as inferred.
    assert "Orientation" not in result.roll_deg.tags


def test_inference_handles_upside_down_and_sideways_phones():
    upside_down = _read((-0.3420202, 0.9396926, 0.0), orientation=1, size=(1536, 2048))
    assert upside_down.roll_deg.value == pytest.approx(20, abs=0.01)
    sideways = _read((0.9396926, 0.3420202, 0.0), orientation=1, size=(2048, 1536))
    assert sideways.roll_deg.value == pytest.approx(20, abs=0.01)
    assert "Orientation" not in sideways.roll_deg.tags


def test_tag_contradicting_gravity_falls_back_to_inference():
    # Orientation 6 claims image-down is device -y, but gravity points to +y.
    result = _read((0.0, 0.8660254, 0.5), orientation=6)
    assert result.roll_deg.value == pytest.approx(0, abs=0.01)
    assert "Orientation" not in result.roll_deg.tags


def test_ambiguous_diagonal_phone_gives_pitch_only():
    # Gravity 45 degrees between two in-plane axes: the image axes are unknowable.
    result = _read((0.7071068, -0.7071068, 0.0), orientation=1, size=(1536, 2048))
    assert result.pitch_deg is not None
    assert result.roll_deg is None


def test_consistent_tag_keeps_using_the_orientation_table():
    result = _read((0.0, -0.9604, 0.3011), orientation=6)
    assert "Orientation" in result.roll_deg.tags


@pytest.mark.parametrize("orientation", [2, 4, 5, 7])
def test_mirrored_orientation_keeps_only_pitch(orientation):
    result = _read((0.0, -0.5, 0.8660254), orientation=orientation)
    assert result.pitch_deg.value == pytest.approx(60, abs=0.01)
    assert result.roll_deg is None


@pytest.mark.parametrize("vector", [(0, -2.0, 0), (0, -0.3, 0)])
def test_vector_that_is_not_gravity_is_rejected(vector):
    result = _read(vector)
    assert result.pitch_deg is None and result.roll_deg is None


def test_missing_or_garbage_makernote_is_ignored():
    exif = Image.Exif()
    exif[TAG.Make] = "Apple"
    exif.get_ifd(ExifTags.IFD.Exif)[TAG.MakerNote] = b"Apple iOS\x00\x00\x01MM\xff"
    result = read_camera_exif(exif, size=(10, 10), orientation=6)
    assert result.pitch_deg is None and result.roll_deg is None
    empty = read_camera_exif(Image.Exif(), size=(10, 10), orientation=1)
    assert empty.pitch_deg is None


def test_roundtrip_through_a_saved_jpeg_keeps_the_vector():
    exif, _ = _exif((0.0, -1.0, 0.0))
    buffer = BytesIO()
    Image.new("RGB", (4, 6)).save(buffer, "JPEG", exif=exif)
    reopened = Image.open(BytesIO(buffer.getvalue())).getexif()
    result = read_camera_exif(reopened, size=(4, 6), orientation=6)
    assert result.pitch_deg.value == pytest.approx(0)

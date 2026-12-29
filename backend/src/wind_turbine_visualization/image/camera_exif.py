"""Interpret camera metadata with a supported frame and unit."""

import io
import math
import struct
import warnings
from dataclasses import dataclass
from datetime import date
from numbers import Real
from xml.etree import ElementTree

from PIL import ExifTags, Image, TiffImagePlugin
from pygeomag import GeoMag
from pygeomag.time import calculate_decimal_year

GPS = ExifTags.GPS
TAG = ExifTags.Base

DJI_XMP = "{http://www.dji.com/drone-dji/1.0/}"
RDF_DESCRIPTION = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}Description"

APPLE_MAKER_NOTE_HEADER = b"Apple iOS\x00"
APPLE_MAKER_NOTE_IFD_OFFSET = 14  # header (10) + version (2) + byte order (2)
APPLE_ACCELERATION_VECTOR_TAG = 0x0008
# Apple's vector is gravity in g. A norm far from 1 means the phone was
# accelerating, so the vector no longer indicates "down".
GRAVITY_NORM_RANGE = (0.9, 1.1)
# Beyond this pitch the roll about the optical axis is numerically meaningless.
MAX_PITCH_FOR_ROLL_DEG = 85.0
# Roll is only derived when gravity lies this close to one in-plane device axis.
# Near 45 degrees the dominant axis, and so the image orientation, is ambiguous.
INFERRED_ROLL_LIMIT_DEG = 30.0
# For a rear camera held in each EXIF orientation: image-right and image-down
# as unit vectors in the Apple device frame (x right, y toward the top of the
# phone in portrait, z out of the screen). Orientation 6 is upright portrait.
APPLE_REAR_IMAGE_AXES: dict[
    int, tuple[tuple[float, float, float], tuple[float, float, float]]
] = {
    1: ((0, -1, 0), (-1, 0, 0)),
    3: ((0, 1, 0), (1, 0, 0)),
    6: ((1, 0, 0), (0, -1, 0)),
    8: ((-1, 0, 0), (0, 1, 0)),
}


@dataclass(frozen=True)
class ExifValue:
    """One usable EXIF-derived value and the names of the tags it used."""

    value: float
    tags: tuple[str, ...]
    derived: bool = False
    from_xmp: bool = False


@dataclass(frozen=True)
class CameraExif:
    """Optional supported values in camera conventions and the normalized raster."""

    longitude_deg: ExifValue | None = None
    latitude_deg: ExifValue | None = None
    heading_deg: ExifValue | None = None
    pitch_deg: ExifValue | None = None
    roll_deg: ExifValue | None = None
    focal_length_mm: ExifValue | None = None
    sensor_width_mm: ExifValue | None = None
    sensor_height_mm: ExifValue | None = None
    horizontal_fov_deg: ExifValue | None = None
    is_dji_drone: bool = False
    original_timestamp: tuple[str, str] | None = None


def _ifd(exif: Image.Exif, group: ExifTags.IFD) -> dict[int, object]:
    try:
        return exif.get_ifd(group)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        OverflowError,
        struct.error,
    ):
        return {}


def _number(value: object) -> float | None:
    if isinstance(value, Real) and not isinstance(value, bool):
        try:
            numeric = float(value)
        except (OverflowError, ValueError, ZeroDivisionError):
            return None
        if math.isfinite(numeric):
            return numeric
    return None


def _text(value: object) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("ascii", errors="replace")
    return value.strip("\x00 ").upper() if isinstance(value, str) else None


def _coordinate(
    fields: dict[int, object],
    tag: ExifTags.GPS,
    ref: ExifTags.GPS,
    *,
    limit: int,
    positive: str,
    negative: str,
) -> ExifValue | None:
    datum = _text(fields.get(GPS.GPSMapDatum))
    if GPS.GPSMapDatum in fields and datum not in ("WGS-84", "WGS 84", "WGS84"):
        return None
    direction = _text(fields.get(ref))
    triplet = fields.get(tag)
    if (
        direction not in (positive, negative)
        or not isinstance(triplet, tuple)
        or len(triplet) != 3
    ):
        return None
    degrees, minutes, seconds = map(_number, triplet)
    if (
        degrees is None
        or minutes is None
        or seconds is None
        or not (0 <= degrees <= limit and 0 <= minutes < 60 and 0 <= seconds < 60)
    ):
        return None
    absolute = degrees + minutes / 60 + seconds / 3600
    if absolute > limit:
        return None
    tags = (tag.name, ref.name)
    if GPS.GPSMapDatum in fields:
        tags += ("GPSMapDatum",)
    return ExifValue(absolute if direction == positive else -absolute, tags)


def _effective_extents(
    fields: dict[int, object], size: tuple[int, int], orientation: int
) -> tuple[ExifValue | None, ExifValue | None]:
    declared_size = fields.get(TAG.ExifImageWidth), fields.get(TAG.ExifImageHeight)
    if declared_size != size:
        return None, None
    zoom = _number(fields.get(TAG.DigitalZoomRatio, 0))
    if zoom is None or zoom < 0 or zoom > 1:
        return None, None
    resolution_unit = _number(fields.get(TAG.FocalPlaneResolutionUnit))
    units_mm = {2: 25.4, 3: 10.0}
    if resolution_unit not in units_mm:
        return None, None

    extents: list[ExifValue | None] = []
    for dimension, dimension_tag, resolution_tag in zip(
        size,
        (TAG.ExifImageWidth, TAG.ExifImageHeight),
        (TAG.FocalPlaneXResolution, TAG.FocalPlaneYResolution),
        strict=True,
    ):
        density = _number(fields.get(resolution_tag))
        if density is None or density <= 0:
            extents.append(None)
            continue
        extent = dimension / density * units_mm[resolution_unit]
        tags = (
            "PixelXDimension"
            if dimension_tag == TAG.ExifImageWidth
            else "PixelYDimension",
            resolution_tag.name,
            "FocalPlaneResolutionUnit",
        )
        if orientation >= 5:
            tags += ("Orientation",)
        if TAG.DigitalZoomRatio in fields:
            tags += ("DigitalZoomRatio",)
        extents.append(ExifValue(extent, tags) if 0 < extent < math.inf else None)
    return (extents[1], extents[0]) if orientation >= 5 else (extents[0], extents[1])


def _viewing_heading(
    gps: dict[int, object],
    orientation: int,
    longitude: ExifValue | None,
    latitude: ExifValue | None,
) -> ExifValue | None:
    heading = _number(gps.get(GPS.GPSImgDirection))
    if orientation != 1 or heading is None or not 0 <= heading < 360:
        return None
    tags = ("GPSImgDirection", "GPSImgDirectionRef")
    reference = _text(gps.get(GPS.GPSImgDirectionRef))
    if reference == "T":
        return ExifValue(heading, tags)
    stamp = _text(gps.get(GPS.GPSDateStamp))
    if reference != "M" or stamp is None or longitude is None or latitude is None:
        return None
    try:
        observed_on = date.fromisoformat(stamp.replace(":", "-"))
        field = GeoMag(base_year=observed_on).calculate(
            glat=latitude.value,
            glon=longitude.value,
            alt=0.0,
            time=calculate_decimal_year(observed_on),
        )
    except ValueError:
        return None
    if field.in_blackout_zone or field.in_caution_zone or not math.isfinite(field.d):
        return None
    return ExifValue(
        (heading + field.d) % 360,
        tuple(dict.fromkeys((*tags, "GPSDateStamp", *longitude.tags, *latitude.tags))),
        derived=True,
    )


def _horizontal_fov(
    camera: dict[int, object],
    size: tuple[int, int],
    orientation: int,
    focal: ExifValue | None,
    sensor_width: ExifValue | None,
    equivalent_includes_zoom: bool,
) -> ExifValue | None:
    if focal is not None and sensor_width is not None:
        return ExifValue(
            math.degrees(2 * math.atan(sensor_width.value / focal.value / 2)),
            (*focal.tags, *sensor_width.tags),
            derived=True,
        )

    equivalent = _number(camera.get(TAG.FocalLengthIn35mmFilm))
    if equivalent is None or equivalent <= 0:
        return None
    tags = ["FocalLengthIn35mmFilm"]
    for tag, name, pixels in (
        (TAG.ExifImageWidth, "PixelXDimension", size[0]),
        (TAG.ExifImageHeight, "PixelYDimension", size[1]),
    ):
        if tag in camera:
            if camera[tag] != pixels:
                return None
            tags.append(name)
    horizontal_fraction = size[1 if orientation >= 5 else 0] / math.hypot(*size)
    frame_width_mm = math.hypot(36, 24) * horizontal_fraction
    zoom = _number(camera.get(TAG.DigitalZoomRatio))
    if zoom is not None and zoom > 1 and not equivalent_includes_zoom:
        # By convention the 35 mm equivalent omits digital zoom, which reduces
        # the sampled width. Apple already includes it.
        frame_width_mm /= zoom
        tags.append(TAG.DigitalZoomRatio.name)
    if orientation >= 5:
        tags.append("Orientation")
    return ExifValue(
        math.degrees(2 * math.atan(frame_width_mm / equivalent / 2)),
        tuple(tags),
        derived=True,
    )


def _apple_acceleration_vector(
    maker_note: object,
) -> tuple[float, float, float] | None:
    """Read Apple's AccelerationVector (gravity in g, device frame) from a MakerNote.

    Offsets inside the note are relative to its first byte, which matches
    loading the IFD with Pillow from a stream that holds only the note.
    """
    if not isinstance(maker_note, bytes) or not maker_note.startswith(
        APPLE_MAKER_NOTE_HEADER
    ):
        return None
    byte_order = maker_note[12:14]
    if byte_order == b"MM":
        header = b"MM\x00*" + APPLE_MAKER_NOTE_IFD_OFFSET.to_bytes(4, "big")
    elif byte_order == b"II":
        header = b"II*\x00" + APPLE_MAKER_NOTE_IFD_OFFSET.to_bytes(4, "little")
    else:
        return None
    stream = io.BytesIO(maker_note)
    stream.seek(APPLE_MAKER_NOTE_IFD_OFFSET)
    try:
        directory = TiffImagePlugin.ImageFileDirectory_v2(ifh=header)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            directory.load(stream)
        raw = directory.get(APPLE_ACCELERATION_VECTOR_TAG)
    except (OSError, ValueError, TypeError, SyntaxError, struct.error):
        return None
    if not isinstance(raw, tuple) or len(raw) != 3:
        return None
    components = tuple(_number(component) for component in raw)
    if any(component is None for component in components):
        return None
    return components  # type: ignore[return-value]


def _apple_pose(
    exif: Image.Exif,
    camera: dict[int, object],
    size: tuple[int, int],
    orientation: int,
) -> tuple[ExifValue | None, ExifValue | None]:
    """Derive rear-camera pitch and roll in degrees from Apple's gravity vector.

    Pitch is positive when the optical axis points above the horizon. Roll is
    positive when image-right turns toward image-down (project convention).
    Return (None, None) for non-Apple files, front cameras, or a vector that does
    not look like gravity at rest. Pitch depends only on the vector. Roll also
    needs the image axes, so it is omitted for mirrored orientations and for a
    stored raster whose shape contradicts the orientation tag.
    """
    make = _text(exif.get(TAG.Make))
    lens = _text(camera.get(TAG.LensModel)) or ""
    if make != "APPLE" or "FRONT" in lens:
        return None, None
    vector = _apple_acceleration_vector(camera.get(TAG.MakerNote))
    if vector is None:
        return None, None
    norm = math.sqrt(math.sumprod(vector, vector))
    if not GRAVITY_NORM_RANGE[0] <= norm <= GRAVITY_NORM_RANGE[1]:
        return None, None
    down = tuple(component / norm for component in vector)
    # The rear camera looks along -z of the device frame, so the sine of the
    # pitch is the gravity component along +z.
    pitch_deg = math.degrees(math.asin(max(-1.0, min(1.0, down[2]))))
    tags = ("AccelerationVector", "Make")
    pitch = ExifValue(pitch_deg, tags, derived=True)
    if abs(pitch_deg) > MAX_PITCH_FOR_ROLL_DEG:
        return pitch, None
    # The sensor raster is landscape, so orientations 1 and 3 need a wide stored
    # image and 6 and 8 a tall one. A re-saved or resized file can keep the tag
    # while its pixels were already rotated. The axis table is then wrong.
    width, height = size
    tag_matches_raster = orientation in APPLE_REAR_IMAGE_AXES and (
        orientation in (6, 8)
    ) == (height > width)
    if tag_matches_raster:
        right, image_down = APPLE_REAR_IMAGE_AXES[orientation]
        # A tag whose "down" axis points away from gravity is contradicted.
        if math.sumprod(image_down, down) > 0:
            roll_deg = _roll_deg(down, right, image_down)
            return pitch, ExifValue(roll_deg, (*tags, "Orientation"), derived=True)
    # Orientation is unusable or contradicts gravity. Photo apps keep the
    # upright image's "down" aligned with the dominant in-plane gravity axis, so
    # infer the axes from the vector. The absent "Orientation" tag marks this.
    # Unmirrored images only: the table below has no mirrored entries.
    if orientation in (2, 4, 5, 7):
        return pitch, None
    for right, image_down in APPLE_REAR_IMAGE_AXES.values():
        if _is_dominant_down(down, image_down):
            return pitch, ExifValue(
                _roll_deg(down, right, image_down), tags, derived=True
            )
    return pitch, None


def _roll_deg(
    down: tuple[float, ...],
    right: tuple[float, float, float],
    image_down: tuple[float, float, float],
) -> float:
    """Roll in degrees: the angle of gravity from image-down toward image-right."""
    return math.degrees(
        math.atan2(math.sumprod(right, down), math.sumprod(image_down, down))
    )


def _is_dominant_down(
    down: tuple[float, ...], image_down: tuple[float, float, float]
) -> bool:
    """Check that gravity lies within the roll limit of this image-down axis."""
    along = math.sumprod(image_down, down)
    across = math.sqrt(max(0.0, math.sumprod(down[:2], down[:2]) - along**2))
    return along > 0 and across <= along * math.tan(
        math.radians(INFERRED_ROLL_LIMIT_DEG)
    )


def _dji_gimbal_angles(xmp: object) -> dict[str, ExifValue]:
    # Only parse a JPEG-sized, plain XML packet. DTDs can expand untrusted data.
    if (
        not isinstance(xmp, bytes)
        or len(xmp) > 65535
        or b"\0" in xmp
        or b"<!DOCTYPE" in xmp
    ):
        return {}
    try:
        root = ElementTree.fromstring(
            xmp, parser=ElementTree.XMLParser(encoding="utf-8")
        )
    except (ElementTree.ParseError, ValueError, LookupError):
        return {}

    tags = next(
        (
            node.attrib
            for node in root.iter(RDF_DESCRIPTION)
            if any(name.startswith(DJI_XMP) for name in node.attrib)
        ),
        {},
    )
    if any(
        tags.get(DJI_XMP + name, "0") != "0" for name in ("CamReverse", "GimbalReverse")
    ):
        return {}

    angles = {}
    for field, tag, lower, upper in (
        ("heading_deg", "GimbalYawDegree", -180, 360),
        ("pitch_deg", "GimbalPitchDegree", -90, 90),
        ("roll_deg", "GimbalRollDegree", -180, 180),
    ):
        try:
            value = float(tags.get(DJI_XMP + tag, ""))
        except ValueError:
            continue
        if not lower <= value < upper or (field == "pitch_deg" and value == -90):
            continue
        if field == "heading_deg":
            if tags.get(DJI_XMP + "GpsStatus") != "Normal":
                continue
            value = (value + 360) % 360 if value < 0 else value
        angles[field] = ExifValue(value, (f"drone-dji:{tag}",), from_xmp=True)
    return angles


def read_camera_exif(
    exif: Image.Exif, *, size: tuple[int, int], orientation: int, xmp: object = None
) -> CameraExif:
    """Read camera tags before applying the image's EXIF orientation."""
    gps = _ifd(exif, ExifTags.IFD.GPSInfo)
    camera = _ifd(exif, ExifTags.IFD.Exif)
    original_time = _text(camera.get(TAG.DateTimeOriginal))
    original_offset = _text(camera.get(TAG.OffsetTimeOriginal))
    focal_mm = _number(camera.get(TAG.FocalLength))
    focal = (
        ExifValue(focal_mm, ("FocalLength",))
        if focal_mm is not None and focal_mm > 0
        else None
    )
    width, height = _effective_extents(camera, size, orientation)
    longitude = _coordinate(
        gps,
        GPS.GPSLongitude,
        GPS.GPSLongitudeRef,
        limit=180,
        positive="E",
        negative="W",
    )
    latitude = _coordinate(
        gps, GPS.GPSLatitude, GPS.GPSLatitudeRef, limit=90, positive="N", negative="S"
    )
    pitch, roll = _apple_pose(exif, camera, size, orientation)
    heading = _viewing_heading(gps, orientation, longitude, latitude)
    is_dji_drone = (
        _text(exif.get(TAG.Make)) == "DJI" and _text(exif.get(TAG.Model)) == "FC8482"
    )
    if is_dji_drone and orientation == 1 and size[0] > size[1]:
        gimbal = _dji_gimbal_angles(xmp)
        heading = heading or gimbal.get("heading_deg")
        pitch = gimbal.get("pitch_deg")
        roll = gimbal.get("roll_deg")
    return CameraExif(
        longitude_deg=longitude,
        latitude_deg=latitude,
        heading_deg=heading,
        pitch_deg=pitch,
        roll_deg=roll,
        focal_length_mm=focal,
        sensor_width_mm=width,
        sensor_height_mm=height,
        horizontal_fov_deg=_horizontal_fov(
            camera,
            size,
            orientation,
            focal,
            width,
            equivalent_includes_zoom=_text(exif.get(TAG.Make)) == "APPLE",
        ),
        is_dji_drone=is_dji_drone,
        original_timestamp=(original_time, original_offset)
        if original_time and original_offset
        else None,
    )

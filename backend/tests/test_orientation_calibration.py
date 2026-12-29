"""Recover a known camera orientation from synthetic reference points."""

import pytest

from wind_turbine_visualization.calibration.orientation import (
    Correspondence,
    DegenerateReferencePoints,
    calibrate_orientation,
)
from wind_turbine_visualization.camera.projection import (
    CameraIntrinsics,
    CameraProjection,
)

INTRINSICS = CameraIntrinsics.from_horizontal_fov(
    width_px=4000, height_px=3000, horizontal_fov_deg=67
)
# East, north and up offsets in metres, spread around a heading of 287 degrees.
POINTS = ((-300.0, 40.0, 6.0), (-250.0, 180.0, 22.0), (-90.0, 10.0, -1.5))


def _seen(
    heading_deg: float, pitch_deg: float, roll_deg: float, points=POINTS
) -> list[Correspondence]:
    camera = CameraProjection(
        heading_deg=heading_deg,
        pitch_deg=pitch_deg,
        roll_deg=roll_deg,
        intrinsics=INTRINSICS,
    )
    return [
        Correspondence(point_enu_m=point, pixel=camera.project(point))
        for point in points
    ]


@pytest.mark.parametrize("initial_heading", [None, 280.0, 297.0, 107.0])
def test_recovers_heading_pitch_and_roll(initial_heading: float | None) -> None:
    result = calibrate_orientation(
        _seen(287, 3, -2), INTRINSICS, heading_deg=initial_heading
    )

    assert result.roll_solved
    assert result.heading_deg == pytest.approx(287, abs=1e-4)
    assert result.pitch_deg == pytest.approx(3, abs=1e-4)
    assert result.roll_deg == pytest.approx(-2, abs=1e-4)
    assert result.rms_error_px == pytest.approx(0, abs=1e-3)


def test_one_point_solves_heading_and_pitch_and_keeps_roll() -> None:
    result = calibrate_orientation(
        _seen(287, 3, -2, POINTS[:1]), INTRINSICS, roll_deg=-2
    )

    assert not result.roll_solved
    assert result.heading_deg == pytest.approx(287, abs=1e-4)
    assert result.pitch_deg == pytest.approx(3, abs=1e-4)
    assert result.roll_deg == -2


def test_repeated_point_does_not_solve_roll() -> None:
    result = calibrate_orientation(_seen(287, 3, 0, POINTS[:1] * 2), INTRINSICS)

    assert not result.roll_solved


def test_heading_just_below_north_stays_in_range() -> None:
    result = calibrate_orientation(
        _seen(359.5, 0, 0, ((0.0, 200.0, 5.0),)), INTRINSICS, heading_deg=1.0
    )

    assert result.heading_deg == pytest.approx(359.5, abs=1e-4)


def test_contradicting_points_leave_a_large_error() -> None:
    first, second, _ = _seen(287, 3, 0)
    swapped = [
        Correspondence(point_enu_m=first.point_enu_m, pixel=second.pixel),
        Correspondence(point_enu_m=second.point_enu_m, pixel=first.pixel),
    ]

    result = calibrate_orientation(swapped, INTRINSICS)

    assert result.rms_error_px > 100


@pytest.mark.parametrize("points", [(), ((0.5, 0.5, 20.0),)])
def test_rejects_degenerate_points(points) -> None:
    correspondences = [
        Correspondence(point_enu_m=point, pixel=(100.0, 100.0)) for point in points
    ]

    with pytest.raises(DegenerateReferencePoints):
        calibrate_orientation(correspondences, INTRINSICS)

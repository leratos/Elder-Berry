"""Technischer Kopf-Rig-Preflight mit ausschliesslich synthetischen Assets."""

from __future__ import annotations

import math
from collections.abc import Iterator

import pytest

pygame = pytest.importorskip("pygame")

from elder_berry.avatar.avatar_config_loader import EmotionLayers
from elder_berry.avatar.render_plan import RenderPlan
from elder_berry.avatar.rig_renderer import RigRenderer

HEAD_COLOR = (70, 70, 70, 255)
LEFT_OPEN = (0, 200, 0, 255)
RIGHT_OPEN = (0, 100, 240, 255)
LEFT_CLOSED = (250, 220, 0, 255)
RIGHT_CLOSED = (250, 140, 0, 255)
MOUTH_CLOSED = (180, 0, 0, 255)
MOUTH_SPEAKING = (240, 0, 220, 255)
PIVOT_COLOR = (255, 255, 255, 255)
HEAD_ANCHOR = (32, 40)


def _surface(size: tuple[int, int], color: tuple[int, int, int, int]):
    surface = pygame.Surface(size, flags=pygame.SRCALPHA)
    surface.fill(color)
    return surface


@pytest.fixture
def components():
    head = _surface((32, 32), HEAD_COLOR)
    head.set_at((16, 28), PIVOT_COLOR)
    return {
        "head": head,
        "eye_left_open": _surface((5, 5), LEFT_OPEN),
        "eye_right_open": _surface((5, 5), RIGHT_OPEN),
        "eye_left_closed": _surface((5, 5), LEFT_CLOSED),
        "eye_right_closed": _surface((5, 5), RIGHT_CLOSED),
        "mouth_closed": _surface((7, 4), MOUTH_CLOSED),
        "mouth_speaking": _surface((7, 4), MOUTH_SPEAKING),
    }


@pytest.fixture
def renderer(components) -> RigRenderer:
    return RigRenderer(
        components=components,
        canvas_size=(64, 64),
        head_size=(32, 32),
        head_pivot=(16, 28),
        head_anchor=HEAD_ANCHOR,
        feature_anchors={
            "eye_left": (5, 8),
            "eye_right": (22, 8),
            "mouth": (13, 20),
        },
    )


@pytest.fixture
def neutral_plan() -> RenderPlan:
    return RenderPlan(
        body="head",
        eye_left="eye_left_open",
        eye_right="eye_right_open",
        mouth="mouth_closed",
    )


def _bytes(surface) -> bytes:
    return pygame.image.tobytes(surface, "RGBA")


def _pixels(surface) -> Iterator[tuple[int, int, tuple[int, int, int, int]]]:
    width, height = surface.get_size()
    for y in range(height):
        for x in range(width):
            yield x, y, tuple(surface.get_at((x, y)))


def _centroid(surface, color: tuple[int, int, int, int]) -> tuple[float, float]:
    points = [(x, y) for x, y, pixel in _pixels(surface) if pixel == color]
    assert points, f"Farbe {color} fehlt im Render"
    return (
        sum(point[0] for point in points) / len(points),
        sum(point[1] for point in points) / len(points),
    )


def _orientation(
    start: tuple[float, float], end: tuple[float, float]
) -> float:
    return math.degrees(math.atan2(end[1] - start[1], end[0] - start[0]))


def _rotation_delta(before: float, after: float) -> float:
    return (after - before + 180.0) % 360.0 - 180.0


class TestHeadAngleLimit:
    def test_default_limit_is_ten_degrees(self, renderer: RigRenderer) -> None:
        assert renderer.max_head_angle == 10.0
        assert renderer.clamp_head_angle(45.0) == 10.0
        assert renderer.clamp_head_angle(-45.0) == -10.0

    def test_render_clamps_both_directions(
        self, renderer: RigRenderer, neutral_plan: RenderPlan
    ) -> None:
        assert _bytes(renderer.render(neutral_plan, head_angle=90.0)) == _bytes(
            renderer.render(neutral_plan, head_angle=10.0)
        )
        assert _bytes(renderer.render(neutral_plan, head_angle=-90.0)) == _bytes(
            renderer.render(neutral_plan, head_angle=-10.0)
        )


class TestLocalHeadCoordinates:
    def test_eyes_and_mouth_share_the_head_rotation(
        self, renderer: RigRenderer, neutral_plan: RenderPlan
    ) -> None:
        straight = renderer.render(neutral_plan, head_angle=0.0)
        tilted = renderer.render(neutral_plan, head_angle=10.0)

        straight_left = _centroid(straight, LEFT_OPEN)
        straight_right = _centroid(straight, RIGHT_OPEN)
        straight_mouth = _centroid(straight, MOUTH_CLOSED)
        tilted_left = _centroid(tilted, LEFT_OPEN)
        tilted_right = _centroid(tilted, RIGHT_OPEN)
        tilted_mouth = _centroid(tilted, MOUTH_CLOSED)

        straight_eye_midpoint = (
            (straight_left[0] + straight_right[0]) / 2.0,
            (straight_left[1] + straight_right[1]) / 2.0,
        )
        tilted_eye_midpoint = (
            (tilted_left[0] + tilted_right[0]) / 2.0,
            (tilted_left[1] + tilted_right[1]) / 2.0,
        )
        eye_line_rotation = _rotation_delta(
            _orientation(straight_left, straight_right),
            _orientation(tilted_left, tilted_right),
        )
        face_axis_rotation = _rotation_delta(
            _orientation(straight_eye_midpoint, straight_mouth),
            _orientation(tilted_eye_midpoint, tilted_mouth),
        )

        assert [eye_line_rotation, face_axis_rotation] == pytest.approx(
            [10.0, 10.0], abs=2.0
        )

    def test_explicit_local_pivot_stays_on_world_anchor(
        self, renderer: RigRenderer, neutral_plan: RenderPlan
    ) -> None:
        for angle in (-10.0, 0.0, 10.0):
            pivot = _centroid(renderer.render(neutral_plan, head_angle=angle), PIVOT_COLOR)
            assert pivot == pytest.approx(HEAD_ANCHOR, abs=1.0)

    def test_y_offset_moves_the_complete_rig(
        self, renderer: RigRenderer, neutral_plan: RenderPlan
    ) -> None:
        baseline = renderer.render(neutral_plan)
        shifted = renderer.render(
            RenderPlan(
                body=neutral_plan.body,
                eye_left=neutral_plan.eye_left,
                eye_right=neutral_plan.eye_right,
                mouth=neutral_plan.mouth,
                y_offset=4,
            )
        )
        base_eye = _centroid(baseline, LEFT_OPEN)
        shifted_eye = _centroid(shifted, LEFT_OPEN)
        assert shifted_eye == pytest.approx((base_eye[0], base_eye[1] + 4.0))


class TestExistingBehaviorInputs:
    def test_blink_and_speaking_remain_visible_while_tilted(
        self, renderer: RigRenderer
    ) -> None:
        base = EmotionLayers(
            body="head",
            eye_left="eye_left_open",
            eye_right="eye_right_open",
            mouth="mouth_closed",
            can_blink=True,
        )
        plan = RenderPlan.compose(
            base,
            blink_eyes=("eye_left_closed", "eye_right_closed"),
            speaking_mouth="mouth_speaking",
        )

        tilted = renderer.render(plan, head_angle=8.0)
        colors = {pixel for _x, _y, pixel in _pixels(tilted)}

        assert LEFT_CLOSED in colors
        assert RIGHT_CLOSED in colors
        assert MOUTH_SPEAKING in colors
        assert LEFT_OPEN not in colors
        assert RIGHT_OPEN not in colors
        assert MOUTH_CLOSED not in colors

    def test_missing_component_fails_explicitly(
        self, renderer: RigRenderer, neutral_plan: RenderPlan
    ) -> None:
        incomplete = RenderPlan(
            body=neutral_plan.body,
            eye_left="not_loaded",
            eye_right=neutral_plan.eye_right,
            mouth=neutral_plan.mouth,
        )
        with pytest.raises(KeyError, match="Rig-Komponente fehlt: not_loaded"):
            renderer.render(incomplete)


class TestValidation:
    def test_requires_all_feature_anchors(self, components) -> None:
        with pytest.raises(ValueError, match="eye_right"):
            RigRenderer(
                components=components,
                canvas_size=(64, 64),
                head_size=(32, 32),
                head_pivot=(16, 28),
                head_anchor=HEAD_ANCHOR,
                feature_anchors={"eye_left": (5, 8), "mouth": (13, 23)},
            )

    def test_rejects_non_positive_angle_limit(self, components) -> None:
        with pytest.raises(ValueError, match="max_head_angle"):
            RigRenderer(
                components=components,
                canvas_size=(64, 64),
                head_size=(32, 32),
                head_pivot=(16, 28),
                head_anchor=HEAD_ANCHOR,
                feature_anchors={
                    "eye_left": (5, 8),
                    "eye_right": (22, 8),
                    "mouth": (13, 23),
                },
                max_head_angle=0.0,
            )

    def test_rejects_pivot_outside_head(self, components) -> None:
        with pytest.raises(ValueError, match="head_pivot"):
            RigRenderer(
                components=components,
                canvas_size=(64, 64),
                head_size=(32, 32),
                head_pivot=(16, 40),
                head_anchor=HEAD_ANCHOR,
                feature_anchors={
                    "eye_left": (5, 8),
                    "eye_right": (22, 8),
                    "mouth": (13, 20),
                },
            )

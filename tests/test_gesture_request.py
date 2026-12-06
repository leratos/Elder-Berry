"""Tests für GestureRequest und ``POST /avatar/gesture`` (elder-berry#1732)."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi", reason="fastapi nicht installiert")

from pydantic import ValidationError  # noqa: E402

from elder_berry.robot.gesture_request import GestureRequest  # noqa: E402


def test_default_is_wave() -> None:
    assert GestureRequest().gesture == "wave"


@pytest.mark.parametrize("name", ["wave", "wave_left", "wave_both"])
def test_known_gestures(name) -> None:
    """Rechter, linker und beide Bildarme (#1740)."""
    assert GestureRequest(gesture=name).gesture == name


def test_unknown_gesture_rejected() -> None:
    with pytest.raises(ValidationError):
        GestureRequest(gesture="dance")  # type: ignore[arg-type]


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from elder_berry.robot.simulator import create_simulator

    return TestClient(create_simulator().app)


class TestServerGesture:
    """``POST /avatar/gesture`` (elder-berry#1732)."""

    def test_simulator_has_no_gestures(self, client):
        r = client.post("/avatar/gesture", json={"gesture": "wave"})
        assert r.status_code == 200
        assert r.json()["success"] is False

    def test_unknown_gesture_422(self, client):
        r = client.post("/avatar/gesture", json={"gesture": "dance"})
        assert r.status_code == 422

    def test_forwards_to_avatar(self):
        from fastapi.testclient import TestClient

        from elder_berry.robot.server import RobotServer
        from elder_berry.robot.simulator import (
            SimulatedAvatar,
            SimulatedMotors,
            SimulatedSensors,
        )

        seen: list[str] = []

        class GesturingAvatar(SimulatedAvatar):
            def trigger_gesture(self, gesture: str) -> bool:
                seen.append(gesture)
                return True

        server = RobotServer(
            motors=SimulatedMotors(),
            avatar=GesturingAvatar(),
            sensors=SimulatedSensors(),
        )
        r = TestClient(server.app).post("/avatar/gesture", json={})
        assert r.json()["success"] is True
        assert seen == ["wave"]

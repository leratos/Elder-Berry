"""Tests für rig_arm – Abschnitt ``arms`` des Manifests (M4, elder-berry#1740).

Ohne pygame. Kennwerte aus Armprobe links 01 (zwei Ketten, gemeinsamer Rumpf).
"""

from __future__ import annotations

import copy
import json

import pytest

from elder_berry.avatar.rig_arm import ArmSpec
from elder_berry.avatar.rig_scene import DEFAULT_RIG_DIR, RigAssetError, RigManifest


def _raw() -> dict:
    return json.loads((DEFAULT_RIG_DIR / "manifest.json").read_text(encoding="utf-8"))


def _from(arms: dict, raw: dict | None = None) -> ArmSpec:
    raw = raw or _raw()
    return ArmSpec.from_raw(
        arms, raw["dynamic_rect_xywh"], raw.get("dynamic_rect_by_chain_xywh")
    )


@pytest.fixture(scope="module")
def spec() -> ArmSpec:
    arms = RigManifest.load(DEFAULT_RIG_DIR).arms
    assert arms is not None
    return arms


class TestSpec:
    def test_contract_values(self, spec) -> None:
        assert spec.body_key == "body_arms_base"
        assert list(spec.chains) == ["arm_right", "arm_left"]
        assert spec.dynamic_rect == (1, 0, 877, 986)
        assert spec.chain_rects == {
            "arm_right": (546, 163, 332, 823),
            "arm_left": (1, 166, 337, 820),
        }
        left = spec.chains["arm_left"]
        assert (left.upper, left.forearm, left.hand, left.open_hand) == (
            "upper_arm_left",
            "forearm_left",
            "hand_left",
            "hand_open_left",
        )
        assert (left.shoulder, left.elbow, left.wrist) == (
            (292.0, 370.0),
            (268.0, 585.0),
            (180.0, 839.0),
        )
        right = spec.chains["arm_right"]
        assert (right.shoulder, right.elbow, right.wrist) == (
            (590.0, 371.0),
            (613.0, 585.0),
            (699.0, 840.0),
        )
        assert spec.poses["wave_peak"] == {"arm_right": (-16.0, -139.0, -11.0)}
        assert spec.poses["slight_bend"] == {"arm_left": (3.0, 11.0, -3.0)}
        assert spec.posture_seconds == pytest.approx(0.45)

    def test_draw_order_left_behind_right(self, spec) -> None:
        assert spec.draw_order == (
            "upper_arm_left",
            "hand_left",
            "forearm_left",
            "upper_arm_right",
            "hand_right",
            "forearm_right",
        )

    def test_gestures_bound_to_chains(self, spec) -> None:
        assert {name: g.chain for name, g in spec.gestures.items()} == {
            "wave": "arm_right",
            "wave_left": "arm_left",
        }
        assert spec.gesture("wave").duration == pytest.approx(3.45)
        assert spec.gesture("wave_left").duration == pytest.approx(2.65)
        assert spec.gesture("wave_left").peak == (15.0, 137.0, 12.0)
        assert spec.chain_gesture("arm_left") is spec.gesture("wave_left")
        assert spec.gesture("nope") is None

    def test_postures_exclude_rest_and_peaks(self, spec) -> None:
        assert spec.postures == ("slight_bend",)

    def test_layer_keys(self, spec) -> None:
        assert spec.layer_keys[0] == "body_arms_base"
        assert set(spec.layer_keys) >= {"hand_open_left", "hand_open_right"}
        manifest = RigManifest.load(DEFAULT_RIG_DIR)
        assert set(spec.layer_keys) <= set(manifest.layers)


class TestValidation:
    def test_draw_order_must_start_with_body(self) -> None:
        arms = copy.deepcopy(_raw()["arms"])
        arms["draw_order"] = arms["draw_order"][1:] + arms["draw_order"][:1]
        with pytest.raises(ValueError, match="Rumpf"):
            _from(arms)

    def test_draw_order_must_cover_all_parts(self) -> None:
        arms = copy.deepcopy(_raw()["arms"])
        arms["draw_order"].remove("hand_left")
        with pytest.raises(ValueError, match="draw_order"):
            _from(arms)

    def test_free_draw_order_accepted(self) -> None:
        """Reihenfolge der Ketten kommt aus dem Manifest (rechts hinter links)."""
        arms = copy.deepcopy(_raw()["arms"])
        body, *parts = arms["draw_order"]
        arms["draw_order"] = [body, *parts[3:], *parts[:3]]
        assert _from(arms).draw_order[0] == "upper_arm_right"

    def test_arm_in_front_of_head_rejected(self) -> None:
        arms = copy.deepcopy(_raw()["arms"])
        arms["layer_order"]["arm_left"]["behind"].remove("head_group")
        with pytest.raises(ValueError, match="vor dem Kopf"):
            _from(arms)

    def test_rest_must_cover_all_chains(self) -> None:
        arms = copy.deepcopy(_raw()["arms"])
        del arms["poses"]["rest"]["arm_left"]
        with pytest.raises(ValueError, match="rest"):
            _from(arms)

    def test_unknown_chain_in_pose_rejected(self) -> None:
        arms = copy.deepcopy(_raw()["arms"])
        arms["poses"]["slight_bend"]["arm_third"] = arms["poses"]["slight_bend"][
            "arm_left"
        ]
        with pytest.raises(ValueError, match="unbekannte Ketten"):
            _from(arms)

    def test_gesture_bound_twice_rejected(self) -> None:
        arms = copy.deepcopy(_raw()["arms"])
        arms["wave_bindings"]["arm_left"]["gesture"] = "wave"
        arms["wave_bindings"]["arm_left"]["peak_pose"] = "wave_peak_left"
        with pytest.raises(ValueError, match="mehreren Ketten"):
            _from(arms)

    def test_missing_chain_rects_fall_back_to_dynamic_rect(self) -> None:
        raw = _raw()
        spec = ArmSpec.from_raw(raw["arms"], raw["dynamic_rect_xywh"])
        assert set(spec.chain_rects.values()) == {(1, 0, 877, 986)}

    def test_missing_transitions_use_default(self) -> None:
        arms = copy.deepcopy(_raw()["arms"])
        del arms["transitions"]
        assert _from(arms).posture_seconds == pytest.approx(0.45)


class TestManifest:
    def _write(self, tmp_path, raw) -> None:
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")

    def test_missing_arm_layer_rejected(self, tmp_path) -> None:
        raw = _raw()
        raw["layers"] = [l for l in raw["layers"] if l["key"] != "forearm_left"]
        self._write(tmp_path, raw)
        with pytest.raises(RigAssetError, match="Armebenen"):
            RigManifest.load(tmp_path)

    def test_dynamic_rect_must_contain_view(self, tmp_path) -> None:
        raw = _raw()
        raw["dynamic_rect_xywh"] = [300, 0, 400, 900]
        del raw["dynamic_rect_by_chain_xywh"]
        self._write(tmp_path, raw)
        with pytest.raises(RigAssetError, match="preview_rect"):
            RigManifest.load(tmp_path)

    def test_chain_rect_must_lie_in_dynamic_rect(self, tmp_path) -> None:
        raw = _raw()
        raw["dynamic_rect_by_chain_xywh"]["arm_left"] = [0, 0, 400, 1000]
        self._write(tmp_path, raw)
        with pytest.raises(RigAssetError, match="Kettenbereich"):
            RigManifest.load(tmp_path)

    def test_manifest_without_arms(self, tmp_path) -> None:
        raw = _raw()
        del raw["arms"]
        self._write(tmp_path, raw)
        assert RigManifest.load(tmp_path).arms is None

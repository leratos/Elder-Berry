"""Tests für rig_arm – Abschnitt ``arms`` des Manifests (M4, elder-berry#1732).

Ohne pygame. Kennwerte aus Armprobe 03 (#1730).
"""

from __future__ import annotations

import copy
import json

import pytest

from elder_berry.avatar.rig_arm import ArmSpec
from elder_berry.avatar.rig_scene import DEFAULT_RIG_DIR, RigAssetError, RigManifest


def _raw() -> dict:
    return json.loads((DEFAULT_RIG_DIR / "manifest.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def spec() -> ArmSpec:
    arms = RigManifest.load(DEFAULT_RIG_DIR).arms
    assert arms is not None
    return arms


class TestSpec:
    def test_contract_values(self, spec) -> None:
        chain = spec.chain
        assert spec.body_key == "body_arm_right_base"
        assert spec.dynamic_rect == (220, 0, 658, 986)
        assert (chain.upper, chain.forearm, chain.hand, chain.open_hand) == (
            "upper_arm_right",
            "forearm_right",
            "hand_right",
            "hand_open_right",
        )
        assert (chain.shoulder, chain.elbow, chain.wrist) == (
            (590.0, 371.0),
            (613.0, 585.0),
            (699.0, 840.0),
        )
        assert spec.poses["wave_peak"] == (-16.0, -139.0, -11.0)
        assert spec.wave.duration == pytest.approx(3.45)
        assert spec.layer_keys[0] == "body_arm_right_base"

    def test_all_arm_layers_in_manifest(self) -> None:
        manifest = RigManifest.load(DEFAULT_RIG_DIR)
        assert manifest.arms is not None
        assert set(manifest.arms.layer_keys) <= set(manifest.layers)

    def test_unsupported_draw_order_rejected(self) -> None:
        raw = _raw()
        arms = copy.deepcopy(raw["arms"])
        arms["draw_order"] = list(reversed(arms["draw_order"]))
        with pytest.raises(ValueError, match="draw_order"):
            ArmSpec.from_raw(arms, raw["dynamic_rect_xywh"])

    def test_arm_in_front_of_head_rejected(self) -> None:
        raw = _raw()
        arms = copy.deepcopy(raw["arms"])
        arms["layer_order"]["relative_to_head"] = "front"
        with pytest.raises(ValueError, match="vor dem Kopf"):
            ArmSpec.from_raw(arms, raw["dynamic_rect_xywh"])

    def test_missing_arm_layer_rejected(self, tmp_path) -> None:
        raw = _raw()
        raw["layers"] = [l for l in raw["layers"] if l["key"] != "forearm_right"]
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(RigAssetError, match="Armebenen"):
            RigManifest.load(tmp_path)

    def test_dynamic_rect_must_contain_view(self, tmp_path) -> None:
        raw = _raw()
        raw["dynamic_rect_xywh"] = [300, 0, 400, 900]
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(RigAssetError, match="dynamic_rect"):
            RigManifest.load(tmp_path)

    def test_manifest_without_arms(self, tmp_path) -> None:
        raw = _raw()
        del raw["arms"]
        (tmp_path / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        assert RigManifest.load(tmp_path).arms is None


class TestHandWidth:
    def test_hand_width(self, spec) -> None:
        assert spec.hand_width(0.0) == spec.hand_width(1.0) == 1.0
        assert spec.hand_width(0.5) == pytest.approx(0.57)

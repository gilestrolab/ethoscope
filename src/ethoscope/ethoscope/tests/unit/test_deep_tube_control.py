"""
Unit tests for DeepTubeTracker as the default tracker, and the fallback to background
subtraction for setups it cannot track.

The start path is driven through a stand-in ControlThread that has only what
``_set_tracking_from_scratch`` touches before the database is created, with the
repository's 20-tube test video as the camera.
"""

import tempfile
from collections import OrderedDict
from pathlib import Path

import pytest

from ethoscope.control import tracking
from ethoscope.control.tracking import ControlThread
from ethoscope.drawers.drawers import NullDrawer
from ethoscope.hardware.input.cameras import MovieVirtualCamera
from ethoscope.roi_builders.file_based_roi_builder import FileBasedROIBuilder
from ethoscope.stimulators.stimulators import DefaultStimulator
from ethoscope.trackers.adaptive_bg_tracker import AdaptiveBGModel
from ethoscope.trackers.deep_tube import DeepTubeTracker, engine

VIDEO = Path(__file__).parents[1] / "static_files/videos/arena_10x2_sortTubes.mp4"


@pytest.fixture
def production_pi(monkeypatch):
    """A Pi with a camera that is not flagged experimental."""
    monkeypatch.setattr(ControlThread, "_is_a_rPi", True)
    monkeypatch.setattr(tracking.pi, "isExperimental", lambda: False)


@pytest.fixture
def experimental_pi(monkeypatch):
    """A Pi with a camera flagged experimental."""
    monkeypatch.setattr(ControlThread, "_is_a_rPi", False)
    monkeypatch.setattr(tracking.pi, "isExperimental", lambda: True)


class TestOffered:
    def test_a_production_pi_offers_no_tracker_choice(self, production_pi):
        assert "tracker" not in ControlThread.user_options()

    def test_an_experimental_machine_offers_both_deeptube_first(self, experimental_pi):
        offered = ControlThread.user_options()["tracker"]
        assert [o["name"] for o in offered] == ["DeepTubeTracker", "AdaptiveBGModel"]
        assert "tube" in offered[0]["overview"] and offered[0]["arguments"] == []

    def test_the_camera_stays_hidden_on_a_production_pi(self, production_pi):
        assert "camera" not in ControlThread.user_options()

    @pytest.mark.parametrize("cls", [DeepTubeTracker, AdaptiveBGModel])
    def test_a_start_request_naming_either_resolves(self, cls):
        Class, kwargs = ControlThread._parse_one_user_option(
            ControlThread,
            "tracker",
            {"tracker": {"name": cls.__name__, "arguments": {}}},
        )
        assert Class is cls and kwargs == {}

    def test_without_a_choice_the_default_is_deeptube(self):
        assert (
            ControlThread._option_dict["tracker"]["possible_classes"][0]
            is DeepTubeTracker
        )
        assert ControlThread.FALLBACK_TRACKER is AdaptiveBGModel


class StartStandIn(ControlThread):
    """Just enough of a ControlThread to reach the tracker's setup check."""

    def __init__(self, tracker_class):
        self._info = {}
        self._roi_build_error = None
        self._tmp_dir = tempfile.mkdtemp(prefix="test_deep_tube_control_")
        self.released = []
        self._option_dict = OrderedDict(
            (k, dict(v)) for k, v in ControlThread._option_dict.items()
        )
        choose = {
            "camera": (MovieVirtualCamera, {"path": str(VIDEO)}),
            "roi_builder": (
                FileBasedROIBuilder,
                {"template_name": "sleep_monitor_20tube"},
            ),
            "tracker": (tracker_class, {}),
            "drawer": (NullDrawer, {}),
            "interactor": (DefaultStimulator, {}),
        }
        for key, (cls, kwargs) in choose.items():
            self._option_dict[key]["class"], self._option_dict[key]["kwargs"] = (
                cls,
                kwargs,
            )

    def _force_lights_on_for_targets(self):
        pass

    def _release_lights_after_targets(self):
        pass

    def _write_light_schedule(self):
        pass

    def _release_camera_after_failed_start(self, cam):
        self.released.append(cam)
        cam._close()

    def stop(self, error=None):
        pass


class Refusing(DeepTubeTracker):
    _description = {"overview": "test", "arguments": []}

    @classmethod
    def check_setup(cls, frame_size, rois):
        return (
            f"DeepTubeTracker cannot track this setup: {len(rois)} ROIs at {frame_size}"
        )


class Stop(Exception):
    """Raised to end a start once the part under test has run."""


def _rois(template="sleep_monitor_20tube"):
    cam = MovieVirtualCamera(str(VIDEO))
    _, rois = FileBasedROIBuilder(template_name=template).build(cam)
    resolution = cam.resolution
    cam._close()
    return resolution, rois


class TestFallback:
    def test_an_unsupported_setup_falls_back_to_background_subtraction(self):
        thread = StartStandIn(Refusing)
        resolution, rois = _rois()

        Class, kwargs, reason = thread._choose_tracker(Refusing, {}, resolution, rois)

        assert Class is AdaptiveBGModel and kwargs == {}
        assert (
            reason == "DeepTubeTracker cannot track this setup: 20 ROIs at (1280, 960)"
        )
        assert thread._option_dict["tracker"]["class"] is AdaptiveBGModel

    def test_a_supported_setup_keeps_deeptube(self):
        thread = StartStandIn(DeepTubeTracker)
        resolution, rois = _rois()

        Class, _, reason = thread._choose_tracker(DeepTubeTracker, {}, resolution, rois)

        assert Class is DeepTubeTracker and reason == ""
        assert thread._option_dict["tracker"]["class"] is DeepTubeTracker

    def test_a_non_tube_arena_falls_back(self):
        thread = StartStandIn(DeepTubeTracker)
        resolution, rois = _rois("HD_Mating_Arena_6_ROIS")

        Class, _, reason = thread._choose_tracker(DeepTubeTracker, {}, resolution, rois)

        assert Class is AdaptiveBGModel
        assert "not tube-shaped" in reason or "larger than" in reason

    def test_a_model_that_cannot_load_falls_back(self, monkeypatch):
        monkeypatch.setattr(
            engine, "model_problem", lambda: "its model cannot be loaded (test)"
        )
        thread = StartStandIn(DeepTubeTracker)
        resolution, rois = _rois()

        Class, _, reason = thread._choose_tracker(DeepTubeTracker, {}, resolution, rois)

        assert Class is AdaptiveBGModel and "model cannot be loaded" in reason

    def test_the_start_carries_on_and_records_the_tracker_used(self, monkeypatch):
        """The run is not refused; the page and the metadata read the tracker used."""

        def stop_here(*_a, **_k):
            raise Stop()

        monkeypatch.setattr(tracking, "HardwareConnection", stop_here)
        thread = StartStandIn(Refusing)

        with pytest.raises(Stop):
            thread._set_tracking_from_scratch()

        assert thread._info["experimental_info"]["tracker"] == {
            "name": "AdaptiveBGModel",
            "fallback": "DeepTubeTracker cannot track this setup: 20 ROIs at (1280, 960)",
        }
        assert thread.released == []  # nothing was refused
        assert thread._roi_build_error is None

    def test_the_test_video_passes_the_real_check(self):
        resolution, rois = _rois()
        assert DeepTubeTracker.check_setup(resolution, rois) is None

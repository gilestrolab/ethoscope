"""
A general test to try to find out if anything is wrong with the API.

It tracks with the ethoscope's default tracker (DeepTubeTracker), the one every run
uses; background subtraction is covered by test_deep_tube_video and
test_camera_gap_video, which run both trackers.
"""

import os
import random
import tempfile
import time
import unittest
from pathlib import Path

from ethoscope.control.tracking import ControlThread
from ethoscope.core.monitor import Monitor
from ethoscope.drawers.drawers import DefaultDrawer
from ethoscope.hardware.input.cameras import MovieVirtualCamera
from ethoscope.hardware.interfaces.interfaces import HardwareConnection
from ethoscope.hardware.interfaces.interfaces import (
    SimpleSerialInterface as BaseInterface,
)
from ethoscope.io import SQLiteResultWriter
from ethoscope.roi_builders.file_based_roi_builder import FileBasedROIBuilder
from ethoscope.stimulators.stimulators import BaseStimulator, HasInteractedVariable

# Defined here, as in the other video tests: importing them from _constants needs the
# test folder on sys.path, which only pytest provides.
VIDEO = str(Path(__file__).parents[1] / "static_files/videos/arena_10x2_sortTubes.mp4")
DRAW_FRAMES = not os.getenv("CI") and os.getenv("DISPLAY") is not None

# What a start request without a tracker gets, i.e. what users run.
DEFAULT_TRACKER = ControlThread._option_dict["tracker"]["possible_classes"][0]


class MockInterface(BaseInterface):
    def send(self, **kwargs):
        print("Sending " + str(kwargs))
        time.sleep(0.1)

    def _warm_up(self):
        print("Warming up")
        time.sleep(1)


class MockStimulator(BaseStimulator):
    _HardwareInterfaceClass = MockInterface

    def _decide(self):
        roi_id = self._tracker._roi.idx
        now = self._tracker.last_time_point
        # every 100 times:
        interact = random.uniform(0.0, 1.0) < 0.01
        return HasInteractedVariable(interact), {"channel": roi_id, "time": now}


# from ethoscope.stimulators.sleep_depriver_stimulators import MiddleCrossingStimulator
# class MockStimulator2(MiddleCrossingStimulator):
#     _HardwareInterfaceClass = MockInterface


class TestAPI(unittest.TestCase):
    def test_API(self):
        random.seed(1)
        cam = MovieVirtualCamera(VIDEO)
        rb = FileBasedROIBuilder(template_name="sleep_monitor_20tube")
        reference_points, rois = rb.build(cam)
        hc = HardwareConnection(MockInterface)
        stimulators = [MockStimulator(hc) for _ in rois]

        cam.restart()
        self.assertIs(DEFAULT_TRACKER.check_setup(cam.resolution, rois), None)
        mon = Monitor(cam, DEFAULT_TRACKER, rois, stimulators)

        drawer = DefaultDrawer(draw_frames=DRAW_FRAMES)
        tmp = tempfile.mkstemp(suffix="_ethoscope_test.db")[1]
        try:
            print("Making a tmp db: " + tmp)
            with SQLiteResultWriter({"name": tmp}, rois) as rw:
                mon.run(result_writer=rw, drawer=drawer)
        except Exception:
            self.fail("testAPI raised ExceptionType unexpectedly!")
        finally:
            hc.stop()
            hc.join(timeout=5.0)  # Wait for hardware thread to finish
            if hc.is_alive():
                print("Warning: Hardware thread did not terminate cleanly")
            cam._close()
            print("Removing temp db (" + tmp + ")")
            os.remove(tmp)

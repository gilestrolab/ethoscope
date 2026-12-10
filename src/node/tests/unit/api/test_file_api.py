"""
Unit tests for File API endpoints: the node's files page.

Browsing returns one summary per run; deleting goes through ``retention.prune_run``
and is recomputed on the server from the node's own folders.
"""

import os
import time
import unittest
from unittest.mock import Mock, patch

import pytest

from ethoscope_node.api.file_api import FileAPI
from ethoscope_node.utils import node_runs, retention

MACHINE = "0256424ac3f545b6b3c687723085ffcb"
NAME = "ETHOSCOPE_025"
OLD = 1_700_000_000  # 2023-11-14
DAY = 86400


def _server(tmp_path=None):
    server = Mock()
    server.app = Mock()
    server.config = Mock()
    server.config.content = {}
    server.device_scanner = Mock()
    server.sensor_scanner = Mock()
    server.database = Mock()
    base = str(tmp_path) if tmp_path else "/tmp"
    server.results_dir = os.path.join(base, "results")
    server.videos_dir = os.path.join(base, "videos")
    server.sensors_dir = os.path.join(base, "sensors")
    server.roi_templates_dir = "/tmp/templates"
    server.tmp_imgs_dir = "/tmp/imgs"
    return server


class TestFileAPI(unittest.TestCase):
    """Routes and the legacy result-files listing."""

    def setUp(self):
        self.api = FileAPI(_server())

    def test_register_routes(self):
        """Every route of the files page is registered, and the unsafe ones are gone."""
        route_calls = []

        def mock_route(path, method):
            def decorator(func):
                route_calls.append((path, method, func.__name__))
                return func

            return decorator

        self.api.app.route = mock_route
        self.api.register_routes()

        paths = {call[0] for call in route_calls}
        self.assertEqual(
            paths,
            {
                "/resultfiles/<type>",
                "/browse/<folder>",
                "/browse/<folder>/run",
                "/browse/<folder>/prune",
                "/browse/<folder>/remove_other",
                "/browse/retention",
            },
        )

    @patch("os.walk")
    def test_result_files_all(self, mock_walk):
        """Test getting all result files."""
        mock_walk.return_value = [
            ("/tmp/results", [], ["data1.csv", "data2.db", "video.h264"]),
            ("/tmp/results/subfolder", [], ["data3.csv"]),
        ]

        result = self.api._result_files("all")

        self.assertEqual(len(result["files"]), 4)
        self.assertIn("/tmp/results/data1.csv", result["files"])
        self.assertIn("/tmp/results/subfolder/data3.csv", result["files"])

    @patch("os.walk")
    def test_result_files_by_type(self, mock_walk):
        """Test getting result files filtered by type."""
        mock_walk.return_value = [
            ("/tmp/results", [], ["data1.csv", "data2.db", "video.h264"]),
            ("/tmp/results/subfolder", [], ["data3.csv", "other.txt"]),
        ]

        result = self.api._result_files("csv")

        self.assertEqual(
            sorted(result["files"]),
            ["/tmp/results/data1.csv", "/tmp/results/subfolder/data3.csv"],
        )

    @patch("os.walk")
    def test_result_files_no_matches(self, mock_walk):
        """Test getting result files when no files match pattern."""
        mock_walk.return_value = [("/tmp/results", [], ["data.csv", "video.h264"])]

        self.assertEqual(self.api._result_files("txt")["files"], [])


# --- the files page, against real folders -----------------------------------------


def _make_file(path, size, mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"x" * size)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def api(tmp_path):
    server = _server(tmp_path)
    for d in (server.results_dir, server.videos_dir, server.sensors_dir):
        os.makedirs(d)
    return FileAPI(server)


def _run(api, dt, key="results", name=NAME, size=10, mtime=OLD, machine=MACHINE):
    root = api.results_dir if key == "results" else api.videos_dir
    run = os.path.join(root, machine, name, dt)
    _make_file(os.path.join(run, f"{dt}_{machine}.db"), size, mtime)
    return run


def _rel(dt, name=NAME):
    return f"{MACHINE}/{name}/{dt}"


def _post(api, handler, body, *args):
    with patch.object(api, "get_request_json", return_value=body):
        return handler(*args)


def _arrived_long_ago():
    """Shift 'now' so files made by the test are past the arrival grace."""
    return patch(
        "ethoscope_node.api.file_api.time.time",
        return_value=time.time() + 30 * DAY,
    )


class TestBrowse:
    def test_one_entry_per_run_and_loose_files(self, api):
        _run(api, "2023-11-14_10-00-00")
        _run(api, "2025-01-01_10-00-00")
        _make_file(os.path.join(api.results_dir, "index.txt"), 3)

        listing = api._browse("results")

        assert [r["date"] for r in listing["runs"]] == [
            "2023-11-14_10-00-00",
            "2025-01-01_10-00-00",
        ]
        assert set(listing["runs"][0]) == {
            "rel_dir",
            "machine_id",
            "name",
            "date",
            "n_files",
            "n_chunks",
            "merged",
            "size_bytes",
            "data_mtime",
            "arrived",
            "pruned_at",
        }
        assert [o["name"] for o in listing["other"]] == ["index.txt"]
        assert listing["default_days"] == 365
        assert listing["deletable"] is True

    def test_folders_come_from_the_configuration(self, api, tmp_path):
        elsewhere = tmp_path / "nas" / "results"
        _make_file(str(elsewhere / MACHINE / NAME / "2023-11-14_10-00-00" / "a.db"), 1)
        api.config.content = {
            "folders": {"results": {"path": str(elsewhere)}, "video": {"path": ""}}
        }

        assert len(api._browse("results")["runs"]) == 1
        assert api._browse_roots()["videos"] == api.videos_dir

    def test_sensors_are_loose_files_and_not_deletable(self, api):
        _make_file(os.path.join(api.sensors_dir, "etho_sensor_1.csv"), 5)

        listing = api._browse("sensors")

        assert listing["runs"] == []
        assert [o["name"] for o in listing["other"]] == ["etho_sensor_1.csv"]
        assert listing["deletable"] is False

    def test_null_means_results_and_unknown_is_refused(self, api):
        _run(api, "2023-11-14_10-00-00")

        assert api._browse("null")["folder"] == "results"
        assert "error" in api._browse("../etc")

    def test_run_files_are_listed_on_demand(self, api):
        run = _run(api, "2023-11-14_10-00-00")
        _make_file(os.path.join(run, "b.txt"), 0)

        with patch.object(
            api, "get_query_param", return_value=_rel("2023-11-14_10-00-00")
        ):
            files = api._browse_run("results")["files"]

        assert sorted(f["name"] for f in files) == [
            f"2023-11-14_10-00-00_{MACHINE}.db",
            "b.txt",
        ]
        assert all(f["path"].startswith(run) for f in files)

    def test_run_files_say_what_they_are(self, api):
        """Merged video, chunks it holds, a chunk it doesn't, a broken copy, the rest."""
        import json

        run = os.path.join(api.videos_dir, MACHINE, NAME, "2023-11-14_10-00-00")
        for name, size in (("c_00001.h264", 5), ("c_00002.h264", 6), ("v.mp4", 11)):
            _make_file(os.path.join(run, name), size)
        _make_file(os.path.join(run, ".c_00003.h264.zFUpxk"), 3)
        _make_file(os.path.join(run, "recording.info"), 1)
        with open(os.path.join(run, "v.mp4.json"), "w") as f:
            json.dump(
                {"video": "v.mp4", "chunks": [{"name": "c_00001.h264", "size": 5}]}, f
            )

        with patch.object(
            api, "get_query_param", return_value=_rel("2023-11-14_10-00-00")
        ):
            files = api._browse_run("videos")["files"]

        assert {f["name"]: f["kind"] for f in files} == {
            ".c_00003.h264.zFUpxk": "partial",
            "c_00001.h264": "merged_chunk",
            "c_00002.h264": "chunk",
            "v.mp4": "video",
            "v.mp4.json": "other",
            "recording.info": "other",
        }
        summary = api._browse("videos")["runs"][0]
        assert summary["n_chunks"] == 2
        assert summary["merged"] is True

    @pytest.mark.parametrize(
        "rel",
        ["../../etc/x", f"{MACHINE}/{NAME}", f"{MACHINE}/../x/2023-11-14_10-00-00"],
    )
    def test_run_files_refuse_anything_but_a_run(self, api, rel):
        with patch.object(api, "get_query_param", return_value=rel):
            assert "error" in api._browse_run("results")


class TestPrune:
    def test_dry_run_by_age_changes_nothing(self, api):
        old = _run(api, "2023-11-14_10-00-00", size=100)
        _run(api, "2026-11-01_10-00-00", mtime=time.time() - DAY)

        with _arrived_long_ago():
            report = _post(
                api, api._prune, {"older_than_days": 365, "dry_run": True}, "results"
            )

        assert [r["date"] for r in report["selected"]] == ["2023-11-14_10-00-00"]
        assert report["summary"]["runs"] == 1
        assert report["summary"]["bytes"] == 100
        assert report["summary"]["by_ethoscope"] == [
            {"name": NAME, "machine_id": MACHINE, "runs": 1, "bytes": 100}
        ]
        assert node_runs.PRUNE_RECORD not in os.listdir(old)

    def test_summary_keeps_machines_sharing_a_name_apart(self, api):
        """A re-burned card gives the same name a new machine id: two ethoscopes."""
        reburned = "ffff424ac3f545b6b3c687723085ffcb"
        _run(api, "2023-11-14_10-00-00", size=100)
        _run(api, "2023-12-01_10-00-00", size=7, machine=reburned)

        with _arrived_long_ago():
            report = _post(
                api, api._prune, {"older_than_days": 365, "dry_run": True}, "results"
            )

        assert report["summary"]["by_ethoscope"] == [
            {"name": NAME, "machine_id": MACHINE, "runs": 1, "bytes": 100},
            {"name": NAME, "machine_id": reburned, "runs": 1, "bytes": 7},
        ]

    def test_delete_by_age_leaves_records(self, api):
        old = _run(api, "2023-11-14_10-00-00", size=100)
        young = _run(api, "2026-11-01_10-00-00", mtime=time.time() - DAY)

        with _arrived_long_ago():
            report = _post(api, api._prune, {"older_than_days": 365}, "results")

        assert report["pruned"] == [_rel("2023-11-14_10-00-00")]
        assert report["freed_bytes"] == 100
        assert os.listdir(old) == [node_runs.PRUNE_RECORD]
        assert node_runs.PRUNE_RECORD not in os.listdir(young)

    def test_runs_still_arriving_are_held_back(self, api):
        old = _run(api, "2023-11-14_10-00-00")

        report = _post(api, api._prune, {"older_than_days": 365}, "results")

        assert report["pruned"] == []
        assert [r["date"] for r in report["held"]] == ["2023-11-14_10-00-00"]
        assert node_runs.PRUNE_RECORD not in os.listdir(old)

    def test_delete_chosen_runs_only(self, api):
        chosen = _run(api, "2023-11-14_10-00-00")
        other = _run(api, "2023-11-15_10-00-00")

        with _arrived_long_ago():
            report = _post(
                api,
                api._prune,
                {"rel_dirs": [_rel("2023-11-14_10-00-00"), "../../etc/passwd"]},
                "results",
            )

        assert report["pruned"] == [_rel("2023-11-14_10-00-00")]
        assert report["unknown"] == ["../../etc/passwd"]
        assert os.listdir(chosen) == [node_runs.PRUNE_RECORD]
        assert node_runs.PRUNE_RECORD not in os.listdir(other)

    @pytest.mark.parametrize(
        "body",
        [
            {"older_than_days": 0},
            {"older_than_days": "soon"},
            {},
            {"rel_dirs": "not-a-list"},
        ],
    )
    def test_bad_requests_are_refused(self, api, body):
        assert "error" in _post(api, api._prune, body, "results")

    def test_sensors_cannot_be_pruned(self, api):
        assert "error" in _post(api, api._prune, {"older_than_days": 1}, "sensors")

    def test_admin_only_when_authentication_is_on(self, api):
        old = _run(api, "2023-11-14_10-00-00")
        api.config.content = {"authentication": {"enabled": True}}
        api.app.auth_middleware.get_current_user.return_value = {
            "username": "u",
            "isadmin": 0,
        }

        with _arrived_long_ago():
            refused = _post(api, api._prune, {"older_than_days": 365}, "results")
            checked = _post(
                api, api._prune, {"older_than_days": 365, "dry_run": True}, "results"
            )
            api.app.auth_middleware.get_current_user.return_value = {
                "username": "a",
                "isadmin": 1,
            }
            allowed = _post(api, api._prune, {"older_than_days": 365}, "results")

        assert refused == {"error": "Only an administrator can delete data"}
        assert checked["summary"]["runs"] == 1
        assert allowed["pruned"] == [_rel("2023-11-14_10-00-00")]
        assert os.listdir(old) == [node_runs.PRUNE_RECORD]

    def test_one_deletion_at_a_time(self, api):
        _run(api, "2023-11-14_10-00-00")
        api._prune_lock.acquire()
        try:
            with _arrived_long_ago():
                report = _post(api, api._prune, {"older_than_days": 365}, "results")
        finally:
            api._prune_lock.release()

        assert report == {"error": "Another deletion is already running"}

    def test_a_failure_does_not_stop_the_others(self, api):
        _run(api, "2023-11-14_10-00-00")
        _run(api, "2023-11-15_10-00-00")
        real = retention.prune_run

        def flaky(path, roots, now=None):
            if path.endswith("2023-11-14_10-00-00"):
                raise OSError("busy")
            return real(path, roots, now)

        with _arrived_long_ago(), patch.object(retention, "prune_run", flaky):
            report = _post(api, api._prune, {"older_than_days": 365}, "results")

        assert report["pruned"] == [_rel("2023-11-15_10-00-00")]
        assert report["failed"][0]["rel_dir"] == _rel("2023-11-14_10-00-00")


class TestRemoveOther:
    def test_removes_loose_files_only(self, api, tmp_path):
        loose = _make_file(os.path.join(api.results_dir, "old.zip"), 5)
        run = _run(api, "2023-11-14_10-00-00")
        in_run = os.path.join(run, f"2023-11-14_10-00-00_{MACHINE}.db")
        outside = _make_file(str(tmp_path / "secret"), 1)

        report = _post(
            api,
            api._remove_other,
            {"paths": [loose, in_run, outside, "relative"]},
            "results",
        )

        assert report["removed"] == [loose]
        assert len(report["failed"]) == 3
        assert os.path.exists(in_run) and os.path.exists(outside)
        assert not os.path.exists(loose)


class TestRetentionSetting:
    def test_sets_the_default(self, api):
        api.config.content = {"retention": {"days": 365}}

        assert _post(api, api._set_retention, {"days": "90"}) == {"days": 90}
        assert api.config.content["retention"]["days"] == 90
        api.config.save.assert_called_once()

    @pytest.mark.parametrize("days", [-1, "x", None])
    def test_refuses_nonsense(self, api, days):
        assert "error" in _post(api, api._set_retention, {"days": days})
        api.config.save.assert_not_called()

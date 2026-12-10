"""
Unit tests for ``ethoscope_node.utils.retention``: deleting runs from the node with a
record, choosing what to delete, and the exclude lists that stop the backup copying
deleted runs back.
"""

import json
import os
import shutil
import subprocess
import time

import pytest

from ethoscope_node.utils import node_runs, retention

MACHINE = "0256424ac3f545b6b3c687723085ffcb"
OTHER_MACHINE = "1111111111111111111111111111aaaa"
NAME = "ETHOSCOPE_025"
OLD = 1_700_000_000  # 2023-11-14
DAY = 86400


def _make_file(path, size, mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"x" * size)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def roots(tmp_path):
    results = tmp_path / "results"
    videos = tmp_path / "videos"
    results.mkdir()
    videos.mkdir()
    return {"results": str(results), "videos": str(videos)}


def _run_dir(roots, key, dt, machine=MACHINE, name=NAME):
    return os.path.join(roots[key], machine, name, dt)


def _later(days):
    """A 'now' far enough ahead that every file created by the test has arrived."""
    return time.time() + days * DAY


class TestRetentionDays:
    @pytest.mark.parametrize(
        "settings,expected",
        [
            ({"retention": {"days": 30}}, 30),
            ({"retention": {"days": "90"}}, 90),
            ({"retention": {"days": 0}}, 0),
            ({"retention": {"days": -5}}, 365),
            ({"retention": {"days": "soon"}}, 365),
            ({"retention": None}, 365),
            ({}, 365),
            (None, 365),
        ],
    )
    def test_coerces_with_a_fallback(self, settings, expected):
        assert retention.retention_days(settings) == expected


class TestRecord:
    def test_round_trip_and_merge(self, tmp_path):
        retention.write_record(
            str(tmp_path), [{"name": "a.db", "size": 1, "mtime": 2}], [], now=OLD
        )
        retention.write_record(
            str(tmp_path),
            [{"name": "b.txt", "size": 0, "mtime": 3}],
            [{"name": "c_00001.h264", "size": 9}],
            now=OLD + 1,
        )

        record = retention.read_record(str(tmp_path))

        assert [f["name"] for f in record["files"]] == ["a.db", "b.txt"]
        assert record["chunks"] == [{"name": "c_00001.h264", "size": 9}]
        assert not [p for p in os.listdir(tmp_path) if p.endswith(".tmp")]

    def test_damaged_or_missing_record_reads_as_none(self, tmp_path):
        assert retention.read_record(str(tmp_path)) is None
        (tmp_path / node_runs.PRUNE_RECORD).write_text("{not json")
        assert retention.read_record(str(tmp_path)) is None

    def test_odd_entries_are_dropped(self, tmp_path):
        (tmp_path / node_runs.PRUNE_RECORD).write_text(
            json.dumps({"files": ["x", {"name": "a"}], "chunks": "nope"})
        )

        record = retention.read_record(str(tmp_path))

        assert record["files"] == [{"name": "a"}]
        assert record["chunks"] == []


class TestPruneRun:
    def test_records_then_deletes_and_keeps_the_folder(self, roots):
        run = _run_dir(roots, "results", "2023-11-14_10-00-00")
        _make_file(os.path.join(run, "a.db"), 100, OLD)
        _make_file(os.path.join(run, "a.txt"), 0, OLD - 5)
        _make_file(os.path.join(run, "sub", "x.bin"), 10, OLD)

        outcome = retention.prune_run(run, roots, now=OLD + DAY)

        assert outcome == {"path": run, "freed_bytes": 110, "files": 3}
        assert os.listdir(run) == [node_runs.PRUNE_RECORD]
        record = retention.read_record(run)
        assert {(f["name"], f["size"], f["mtime"]) for f in record["files"]} == {
            ("a.db", 100, OLD),
            ("a.txt", 0, OLD - 5),
            ("sub/x.bin", 10, OLD),
        }

    def test_chunk_lists_are_carried_into_the_record(self, roots):
        run = _run_dir(roots, "videos", "2023-11-14_10-00-00")
        _make_file(os.path.join(run, "v_merged.mp4"), 30, OLD)
        listed = os.path.join(run, "v_merged.mp4.json")
        os.makedirs(run, exist_ok=True)
        with open(listed, "w") as f:
            json.dump(
                {
                    "video": "v_merged.mp4",
                    "chunks": [{"name": "v_00001.h264", "size": 7}],
                },
                f,
            )

        retention.prune_run(run, roots)

        assert retention.read_record(run)["chunks"] == [
            {"name": "v_00001.h264", "size": 7}
        ]

    def test_record_is_written_before_anything_is_deleted(self, roots, monkeypatch):
        run = _run_dir(roots, "results", "2023-11-14_10-00-00")
        _make_file(os.path.join(run, "a.db"), 1, OLD)

        def refuse(*_args, **_kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(retention, "write_record", refuse)

        with pytest.raises(OSError):
            retention.prune_run(run, roots)
        assert os.path.exists(os.path.join(run, "a.db"))

    def test_interrupted_prune_finishes_next_time(self, roots, monkeypatch):
        run = _run_dir(roots, "results", "2023-11-14_10-00-00")
        _make_file(os.path.join(run, "a.db"), 1, OLD)
        _make_file(os.path.join(run, "b.db"), 2, OLD)
        real_unlink = os.unlink
        calls = {"n": 0}

        def flaky_unlink(path, *a, **kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("busy")
            return real_unlink(path, *a, **kw)

        monkeypatch.setattr(retention.os, "unlink", flaky_unlink)
        with pytest.raises(OSError):
            retention.prune_run(run, roots)
        monkeypatch.setattr(retention.os, "unlink", real_unlink)

        retention.prune_run(run, roots)

        assert os.listdir(run) == [node_runs.PRUNE_RECORD]
        assert [f["name"] for f in retention.read_record(run)["files"]] == [
            "a.db",
            "b.db",
        ]

    def test_refuses_anything_but_a_run(self, roots):
        shallow = os.path.join(roots["results"], MACHINE, NAME)
        os.makedirs(shallow)

        with pytest.raises(ValueError):
            retention.prune_run(shallow, roots)


class TestSelection:
    def _runs(self, roots):
        old = _run_dir(roots, "results", "2023-11-14_10-00-00")
        recent = _run_dir(roots, "results", "2025-10-09_10-00-00")
        _make_file(os.path.join(old, "a.db"), 10, OLD)
        _make_file(os.path.join(recent, "b.db"), 10, time.time() - 30 * DAY)
        return node_runs.list_runs(roots)["runs"]

    def test_expired_by_data_age(self, roots):
        runs = self._runs(roots)
        now = OLD + 400 * DAY
        # Reason: the files were just created, so their ctime is today; a 'now'
        # this far back would put them inside the grace. Shift arrival instead.
        for run in runs:
            run["arrived"] = now - 30 * DAY

        chosen = retention.select_expired(runs, 365, now)

        assert [r["date"] for r in chosen["selected"]] == ["2023-11-14_10-00-00"]
        assert chosen["held"] == []

    def test_recent_arrivals_are_held_back(self, roots):
        runs = self._runs(roots)

        chosen = retention.select_expired(runs, 365, time.time())

        assert chosen["selected"] == []
        assert [r["date"] for r in chosen["held"]] == ["2023-11-14_10-00-00"]

    def test_zero_days_selects_nothing(self, roots):
        assert retention.select_expired(self._runs(roots), 0, _later(30)) == {
            "selected": [],
            "held": [],
        }

    def test_already_pruned_runs_are_ignored(self, roots):
        run = _run_dir(roots, "results", "2023-11-14_10-00-00")
        _make_file(os.path.join(run, "a.db"), 10, OLD)
        retention.prune_run(run, roots)

        runs = node_runs.list_runs(roots)["runs"]

        assert retention.select_expired(runs, 1, _later(30))["selected"] == []

    def test_named_selection(self, roots):
        runs = self._runs(roots)
        rel_old = f"{MACHINE}/{NAME}/2023-11-14_10-00-00"

        later = retention.select_named(runs, [rel_old, "nope/x/y"], _later(30))
        now = retention.select_named(runs, [rel_old], time.time())

        assert [r["rel_dir"] for r in later["selected"]] == [rel_old]
        assert later["unknown"] == ["nope/x/y"]
        assert [r["rel_dir"] for r in now["held"]] == [rel_old]


class TestPruneExcludes:
    def test_lists_recorded_runs_of_every_machine(self, roots):
        for machine in (MACHINE, OTHER_MACHINE):
            run = _run_dir(roots, "results", "2023-11-14_10-00-00", machine=machine)
            _make_file(os.path.join(run, "a.db"), 1, OLD)
            retention.prune_run(run, roots)
        kept = _run_dir(roots, "results", "2024-01-01_00-00-00")
        _make_file(os.path.join(kept, "a.db"), 1, OLD)

        lines = retention.prune_excludes(roots["results"])

        assert lines == sorted(
            [
                f"/{MACHINE}/{NAME}/2023-11-14_10-00-00/",
                f"/{OTHER_MACHINE}/{NAME}/2023-11-14_10-00-00/",
            ]
        )

    def test_ignores_malformed_folders_and_missing_roots(self, roots, tmp_path):
        odd = os.path.join(roots["results"], MACHINE, "ETHO[1]", "2023-11-14_10-00-00")
        _make_file(os.path.join(odd, node_runs.PRUNE_RECORD), 2)

        assert retention.prune_excludes(roots["results"]) == []
        assert retention.prune_excludes(str(tmp_path / "missing")) == []
        assert retention.prune_excludes(None) == []

    def test_exclude_file(self):
        assert retention.write_exclude_file([]) is None
        path = retention.write_exclude_file(["/a/b/c/"])
        try:
            with open(path) as f:
                assert f.read() == "/a/b/c/\n"
        finally:
            os.unlink(path)


def _merged(run, chunks, video="v_merged.mp4", listed=None):
    """A merged video in *run* whose chunk list names *listed* (default: *chunks*)."""
    for name, size in chunks.items():
        _make_file(os.path.join(run, name), size, OLD)
    _make_file(os.path.join(run, video), 99, OLD)
    with open(os.path.join(run, video + ".json"), "w") as f:
        json.dump(
            {
                "video": video,
                "merged_at": "2026-10-05T03:13:29",
                "chunks": [
                    {"name": n, "size": s} for n, s in (listed or chunks).items()
                ],
            },
            f,
        )


class TestMergedChunkExcludes:
    def test_only_listed_chunks_gone_from_the_node(self, roots):
        run = _run_dir(roots, "videos", "2026-10-02_17-33-08")
        _merged(run, {"c_00001.h264": 5, "c_00002.h264": 6, "c_00003.h264": 7})
        os.unlink(os.path.join(run, "c_00001.h264"))
        os.unlink(os.path.join(run, "c_00002.h264"))

        lines = retention.merged_chunk_excludes(roots["videos"])

        rel = f"{MACHINE}/{NAME}/2026-10-02_17-33-08"
        assert lines == [f"/{rel}/c_00001.h264", f"/{rel}/c_00002.h264"]

    def test_a_list_whose_video_is_gone_excludes_nothing(self, roots):
        run = _run_dir(roots, "videos", "2026-10-02_17-33-08")
        _merged(run, {"c_00001.h264": 5})
        os.unlink(os.path.join(run, "c_00001.h264"))
        os.unlink(os.path.join(run, "v_merged.mp4"))

        assert retention.merged_chunk_excludes(roots["videos"]) == []

    def test_unsafe_names_are_skipped(self, roots):
        run = _run_dir(roots, "videos", "2026-10-02_17-33-08")
        _merged(
            run, {}, listed={"c_*.h264": 1, "../x_00001.h264": 1, "ok_00001.h264": 1}
        )

        lines = retention.merged_chunk_excludes(roots["videos"])

        assert lines == [f"/{MACHINE}/{NAME}/2026-10-02_17-33-08/ok_00001.h264"]

    def test_backup_excludes_combines_runs_and_chunks(self, roots):
        pruned = _run_dir(roots, "videos", "2023-11-14_10-00-00")
        _make_file(os.path.join(pruned, "a_00001.h264"), 1, OLD)
        retention.prune_run(pruned, roots)
        merged = _run_dir(roots, "videos", "2026-10-02_17-33-08")
        _merged(merged, {"c_00001.h264": 5})
        os.unlink(os.path.join(merged, "c_00001.h264"))

        assert retention.backup_excludes(roots["videos"]) == [
            f"/{MACHINE}/{NAME}/2023-11-14_10-00-00/",
            f"/{MACHINE}/{NAME}/2026-10-02_17-33-08/c_00001.h264",
        ]


@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
class TestRsyncHonoursTheRecord:
    """Run the backup's own rsync flags between two folders, as device and node."""

    FLAGS = [
        "rsync",
        "-rlpt",
        "--partial",
        "--exclude=*.db-shm",
        "--exclude=*.db-wal",
        "--exclude=*.db-journal",
    ]

    def test_recorded_runs_are_not_copied_back(self, tmp_path):
        device = tmp_path / "device" / "results"
        node = tmp_path / "node" / "results"
        node_roots = {"results": str(node)}
        pruned_rel = f"{MACHINE}/{NAME}/2023-11-14_10-00-00"
        kept_rel = f"{MACHINE}/{NAME}/2025-10-09_10-00-00"
        for rel in (pruned_rel, kept_rel):
            _make_file(str(device / rel / "run.db"), 100, OLD)
        node.mkdir(parents=True)

        subprocess.run([*self.FLAGS, f"{device}/", str(node)], check=True)
        retention.prune_run(str(node / pruned_rel), node_roots)
        exclude = retention.write_exclude_file(retention.prune_excludes(str(node)))
        _make_file(str(device / kept_rel / "new.db"), 5, OLD)
        try:
            subprocess.run(
                [*self.FLAGS, f"--exclude-from={exclude}", f"{device}/", str(node)],
                check=True,
            )
        finally:
            os.unlink(exclude)

        assert os.listdir(node / pruned_rel) == [node_runs.PRUNE_RECORD]
        assert sorted(os.listdir(node / kept_rel)) == ["new.db", "run.db"]

    def test_purged_chunks_are_not_copied_back(self, tmp_path):
        device = tmp_path / "device" / "videos"
        node = tmp_path / "node" / "videos"
        rel = f"{MACHINE}/{NAME}/2026-10-02_17-33-08"
        for name in ("c_00001.h264", "c_00002.h264"):
            _make_file(str(device / rel / name), 10, OLD)
        node.mkdir(parents=True)
        subprocess.run([*self.FLAGS, f"{device}/", str(node)], check=True)
        # the merge lists chunk 1 only, then the purge deletes it on the node
        _merged(str(node / rel), {}, listed={"c_00001.h264": 10})
        os.unlink(node / rel / "c_00001.h264")
        _make_file(str(device / rel / "c_00003.h264"), 10, OLD)

        exclude = retention.write_exclude_file(retention.backup_excludes(str(node)))
        try:
            subprocess.run(
                [*self.FLAGS, f"--exclude-from={exclude}", f"{device}/", str(node)],
                check=True,
            )
        finally:
            os.unlink(exclude)

        assert sorted(os.listdir(node / rel)) == [
            "c_00002.h264",
            "c_00003.h264",
            "v_merged.mp4",
            "v_merged.mp4.json",
        ]

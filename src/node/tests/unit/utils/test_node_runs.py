"""
Unit tests for ``ethoscope_node.utils.node_runs``: run summaries of the node's own
results and videos folders, and validation of paths sent back by a browser.
"""

import os

import pytest

from ethoscope_node.utils import node_runs

MACHINE = "0256424ac3f545b6b3c687723085ffcb"
NAME = "ETHOSCOPE_025"
OLD = 1_700_000_000  # 2023-11-14
NEWER = 1_760_000_000  # 2025-10-09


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


class TestIsValidRunRelDir:
    def test_accepts_a_run_path(self):
        assert node_runs.is_valid_run_rel_dir(f"{MACHINE}/{NAME}/2025-01-02_03-04-05")

    @pytest.mark.parametrize(
        "rel",
        [
            f"{MACHINE}/{NAME}",
            f"{MACHINE}/{NAME}/2025-01-02_03-04-05/extra",
            f"{MACHINE}/{NAME}/not-a-date",
            f"{MACHINE}/ETHO*/2025-01-02_03-04-05",
            f"{MACHINE}/../2025-01-02_03-04-05",
            f"{MACHINE}/{NAME}/2025-01-02_03-04-0[5]",
            None,
        ],
    )
    def test_rejects_anything_else(self, rel):
        assert not node_runs.is_valid_run_rel_dir(rel)


class TestIsNodeWritten:
    @pytest.mark.parametrize(
        "name",
        [
            ".2025-01-01_x.db.quick_check.log",
            ".pruned.json",
            ".chunk_00001.h264.AbC123",
            "video_merged.mp4",
            "video_merged.mp4.json",
            "sub/.hidden",
        ],
    )
    def test_node_files(self, name):
        assert node_runs.is_node_written(name)

    @pytest.mark.parametrize("name", ["run.db", "run.txt", "run_00001.h264", "x.avi"])
    def test_ethoscope_files(self, name):
        assert not node_runs.is_node_written(name)


class TestIsPartialCopy:
    @pytest.mark.parametrize(
        "name", [".a_00038.h264.zFUpxk", ".2026-02-23_x.db.lC96rs", "sub/.f.ABC123"]
    )
    def test_rsync_leftovers(self, name):
        assert node_runs.is_partial_copy(name)

    @pytest.mark.parametrize(
        "name",
        [
            ".x.db.quick_check.log",
            ".pruned.json",
            "a_00038.h264",
            ".pruned.jsonab12cd.tmp",
        ],
    )
    def test_anything_else(self, name):
        assert not node_runs.is_partial_copy(name)


class TestListRuns:
    def test_one_summary_per_run_oldest_first(self, roots):
        newer = _run_dir(roots, "results", "2025-10-09_10-00-00")
        older = _run_dir(roots, "results", "2023-11-14_10-00-00")
        _make_file(os.path.join(newer, "a.db"), 300, NEWER)
        _make_file(os.path.join(older, "b.db"), 100, OLD)
        _make_file(os.path.join(older, "b.txt"), 0, OLD - 10)

        listing = node_runs.list_runs(roots)

        assert [r["date"] for r in listing["runs"]] == [
            "2023-11-14_10-00-00",
            "2025-10-09_10-00-00",
        ]
        first = listing["runs"][0]
        assert first["machine_id"] == MACHINE
        assert first["name"] == NAME
        assert first["rel_dir"] == f"{MACHINE}/{NAME}/2023-11-14_10-00-00"
        assert first["n_files"] == 2
        assert first["size_bytes"] == 100
        assert first["data_mtime"] == OLD
        assert first["arrived"] is not None
        assert first["pruned_at"] is None
        assert "files" not in first

    def test_node_written_files_do_not_make_a_run_young(self, roots):
        run = _run_dir(roots, "videos", "2023-11-14_10-00-00")
        _make_file(os.path.join(run, "v_00001.h264"), 10, OLD)
        _make_file(os.path.join(run, "v_merged.mp4"), 10, NEWER)
        _make_file(os.path.join(run, "v_merged.mp4.json"), 10, NEWER)
        _make_file(os.path.join(run, ".v.quick_check.log"), 10, NEWER)

        summary = node_runs.list_runs(roots)["runs"][0]

        assert summary["data_mtime"] == OLD
        assert summary["n_files"] == 4
        assert summary["n_chunks"] == 1
        assert summary["merged"] is True

    def test_run_with_only_node_files_is_dated_by_them(self, roots):
        run = _run_dir(roots, "videos", "2023-11-14_10-00-00")
        _make_file(os.path.join(run, "v_merged.mp4"), 10, NEWER)

        assert node_runs.list_runs(roots)["runs"][0]["data_mtime"] == NEWER

    def test_record_marks_the_run_and_is_not_counted(self, roots):
        run = _run_dir(roots, "results", "2023-11-14_10-00-00")
        _make_file(os.path.join(run, node_runs.PRUNE_RECORD), 50, NEWER)

        summary = node_runs.list_runs(roots)["runs"][0]

        assert summary["pruned_at"] == NEWER
        assert summary["n_files"] == 0
        assert summary["size_bytes"] == 0
        assert summary["data_mtime"] is None

    def test_with_files_lists_names_relative_to_the_run(self, roots):
        run = _run_dir(roots, "results", "2023-11-14_10-00-00")
        _make_file(os.path.join(run, "sub", "a.db"), 5, OLD)

        files = node_runs.list_runs(roots, with_files=True)["runs"][0]["files"]

        assert files == [{"name": "sub/a.db", "size": 5, "mtime": OLD}]

    def test_shallow_files_are_other(self, roots):
        _make_file(os.path.join(roots["results"], "index.txt"), 7, OLD)
        _make_file(os.path.join(roots["results"], MACHINE, "stray.csv"), 3, OLD)

        listing = node_runs.list_runs(roots)

        assert listing["runs"] == []
        assert sorted(o["name"] for o in listing["other"]) == [
            f"{MACHINE}/stray.csv",
            "index.txt",
        ]

    def test_hidden_entries_above_run_depth_are_not_listed(self, roots):
        """The backup's videos/.cache is the node's, not data; run contents still are."""
        _make_file(os.path.join(roots["videos"], ".cache", "video_cache_x.pkl"), 9)
        _make_file(os.path.join(roots["videos"], ".hidden.txt"), 9)
        _make_file(
            os.path.join(roots["videos"], ".cache", "a", "2023-11-14_10-00-00", "f"), 9
        )
        run = _run_dir(roots, "videos", "2023-11-14_10-00-00")
        _make_file(os.path.join(run, ".v.quick_check.log"), 4, OLD)

        listing = node_runs.list_runs(roots)

        assert listing["other"] == []
        assert [r["machine_id"] for r in listing["runs"]] == [MACHINE]
        assert listing["runs"][0]["n_files"] == 1

    def test_symlinks_and_missing_roots_are_skipped(self, roots, tmp_path):
        run = _run_dir(roots, "results", "2023-11-14_10-00-00")
        target = _make_file(str(tmp_path / "outside.db"), 999, OLD)
        os.makedirs(run)
        os.symlink(target, os.path.join(run, "link.db"))

        listing = node_runs.list_runs({**roots, "videos": str(tmp_path / "missing")})

        assert listing["runs"] == []


class TestValidateRunDir:
    def test_accepts_a_run(self, roots):
        run = _run_dir(roots, "results", "2023-11-14_10-00-00")
        os.makedirs(run)

        key, real = node_runs.validate_run_dir(run, roots)

        assert key == "results"
        assert real == os.path.realpath(run)

    @pytest.mark.parametrize(
        "suffix",
        [
            "",
            MACHINE,
            f"{MACHINE}/{NAME}",
            f"{MACHINE}/{NAME}/not-a-date",
            f"{MACHINE}/{NAME}/2023-11-14_10-00-00/deeper",
        ],
    )
    def test_rejects_wrong_depth_or_name(self, roots, suffix):
        with pytest.raises(ValueError):
            node_runs.validate_run_dir(os.path.join(roots["results"], suffix), roots)

    def test_rejects_paths_outside_and_relative(self, roots, tmp_path):
        with pytest.raises(ValueError):
            node_runs.validate_run_dir(str(tmp_path / "elsewhere"), roots)
        with pytest.raises(ValueError):
            node_runs.validate_run_dir("results/x/y/2023-11-14_10-00-00", roots)

    def test_rejects_a_symlink_escaping_the_root(self, roots, tmp_path):
        outside = tmp_path / "outside" / "2023-11-14_10-00-00"
        outside.mkdir(parents=True)
        parent = os.path.join(roots["results"], MACHINE, NAME)
        os.makedirs(parent)
        link = os.path.join(parent, "2023-11-14_10-00-00")
        os.symlink(outside, link)

        with pytest.raises(ValueError):
            node_runs.validate_run_dir(link, roots)


class TestLocateDownload:
    def test_a_file_under_a_root(self, roots):
        path = _make_file(os.path.join(roots["videos"], MACHINE, "a.mp4"), 1)

        root, rel = node_runs.locate_download(path, roots)

        assert root == os.path.realpath(roots["videos"])
        assert rel == os.path.join(MACHINE, "a.mp4")

    def test_refuses_outside_dotdot_symlink_escape_and_folders(self, roots, tmp_path):
        secret = _make_file(str(tmp_path / "secret"), 1)
        link = os.path.join(roots["results"], "link")
        os.symlink(secret, link)

        for bad in (
            secret,
            os.path.join(roots["results"], "..", "secret"),
            link,
            roots["results"],
            "/etc/passwd",
        ):
            with pytest.raises(ValueError):
                node_runs.locate_download(bad, roots)


class TestValidateOtherFile:
    def test_accepts_a_loose_file(self, roots):
        path = _make_file(os.path.join(roots["results"], "index.txt"), 1)

        assert node_runs.validate_other_file(path, roots)[0] == "results"

    def test_rejects_a_file_inside_a_run(self, roots):
        run = _run_dir(roots, "results", "2023-11-14_10-00-00")
        path = _make_file(os.path.join(run, "a.db"), 1)

        with pytest.raises(ValueError):
            node_runs.validate_other_file(path, roots)

    def test_rejects_directories_symlinks_and_outsiders(self, roots, tmp_path):
        outside = _make_file(str(tmp_path / "secret"), 1)
        link = os.path.join(roots["results"], "link")
        os.symlink(outside, link)

        for bad in (roots["results"], link, outside, "relative.txt"):
            with pytest.raises(ValueError):
                node_runs.validate_other_file(bad, roots)

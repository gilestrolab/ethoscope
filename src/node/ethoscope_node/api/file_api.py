"""
File Management API Module

The node's files page: browsing the results, videos and sensors folders, and
deleting old runs from them.

Results and videos are listed one line per *run* (one experiment's folder), not one
line per file: a node accumulates tens of thousands of video chunks, and a row for
each made the page unusable. A run's files are fetched only when it is opened.

Runs are never deleted with a bare ``rm``. :func:`retention.prune_run` leaves a
``.pruned.json`` record in the folder, which stops the backup copying the run back
from an ethoscope that still holds it and lets Free up space clear that ethoscope's
copy. Every deletion request is recomputed here from the node's own folders: what the
browser sends is a wish, never a list of paths to act on.
"""

import fnmatch
import os
import threading
import time

from ethoscope_node.utils import node_runs, retention
from ethoscope_node.utils.device_storage import merged_chunks

from .base import BaseAPI, error_decorator

# Roots holding runs, which only these may delete.
RUN_ROOTS = ("results", "videos")


class FileAPI(BaseAPI):
    """API endpoints for the node's files page."""

    def __init__(self, server_instance):
        super().__init__(server_instance)
        self._prune_lock = threading.Lock()

    def register_routes(self):
        """Register file management routes."""
        self.app.route("/resultfiles/<type>", method="GET")(self._result_files)
        self.app.route("/browse/<folder>", method="GET")(self._browse)
        self.app.route("/browse/<folder>/run", method="GET")(self._browse_run)
        self.app.route("/browse/<folder>/prune", method="POST")(self._prune)
        self.app.route("/browse/<folder>/remove_other", method="POST")(
            self._remove_other
        )
        self.app.route("/browse/retention", method="POST")(self._set_retention)

    @error_decorator
    def _result_files(self, type):
        """Get result files of specified type."""
        if type == "all":
            pattern = "*"
        else:
            pattern = f"*.{type}"

        matches = []
        for root, _dirnames, filenames in os.walk(self.results_dir):
            for f in fnmatch.filter(filenames, pattern):
                matches.append(os.path.join(root, f))

        return {"files": matches}

    # --- where things are ---------------------------------------------------------

    def _browse_roots(self) -> dict[str, str]:
        """
        Map browsable root names to their directories.

        Results and videos come from the configuration's ``folders``, which is where
        the backup writes (``rsync_backup_tool.py``), falling back to the paths the
        server was started with.
        """
        roots = {
            "results": self.results_dir,
            "videos": self.videos_dir,
            "sensors": self.sensors_dir,
        }
        try:
            folders = self.config.content["folders"]
            roots["results"] = folders["results"]["path"] or roots["results"]
            roots["videos"] = folders["video"]["path"] or roots["videos"]
        except (AttributeError, KeyError, TypeError):
            pass
        # Backwards compatibility: the legacy frontend asked for "null".
        roots["null"] = roots["results"]
        return roots

    def _root(self, folder: str) -> tuple[str | None, str | None]:
        """Return ``(canonical name, directory)`` for a browsable folder."""
        name = "results" if folder == "null" else folder
        return name, self._browse_roots().get(folder)

    def _default_days(self) -> int:
        """The node-wide default age offered for deleting old runs."""
        return retention.retention_days(getattr(self.config, "content", None))

    def _admin_refusal(self) -> str | None:
        """
        Say why the current request may not change data, or None when it may.

        With authentication off, anyone reaching the node may, as for every other
        action. With it on, only an administrator. Written inline because the
        ``require_admin`` decorator looks the middleware up on ``bottle.app()``,
        which is not the app the server attaches it to.
        """
        try:
            enabled = bool(
                self.config.content.get("authentication", {}).get("enabled", False)
            )
        except AttributeError:
            enabled = False
        if not enabled:
            return None

        auth = getattr(self.app, "auth_middleware", None)
        if auth is None:
            return "Authentication is enabled but not available"
        user = auth.get_current_user()
        if not user:
            return "Log in to delete data"
        if not user.get("isadmin"):
            return "Only an administrator can delete data"
        return None

    @staticmethod
    def _public_run(run: dict) -> dict:
        """The fields of a run summary the browser needs."""
        return {
            k: run[k]
            for k in (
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
            )
        }

    # --- browsing -----------------------------------------------------------------

    @error_decorator
    def _browse(self, folder):
        """
        Summarise a data folder: one entry per run, plus loose files.

        Only the predefined roots are browsable; an unknown selector returns an
        empty listing rather than walking an arbitrary path on disk.
        """
        name, directory = self._root(folder)
        if directory is None:
            return {"runs": [], "other": [], "error": f"Unknown folder '{folder}'"}

        listing = node_runs.list_runs({name: directory})
        return {
            "folder": name,
            "path": directory,
            "runs": [self._public_run(r) for r in listing["runs"]],
            "other": listing["other"],
            "default_days": self._default_days(),
            "grace_days": retention.ARRIVAL_GRACE_S // 86400,
            "deletable": name in RUN_ROOTS,
            "now": time.time(),
        }

    @error_decorator
    def _browse_run(self, folder):
        """List the files of one run, for download."""
        name, directory = self._root(folder)
        rel_dir = self.get_query_param("rel_dir", "")
        if directory is None or not node_runs.is_valid_run_rel_dir(rel_dir):
            return {"files": [], "error": "Not a run folder"}

        path = os.path.join(directory, *rel_dir.split("/"))
        try:
            _, real = node_runs.validate_run_dir(path, {name: directory})
        except ValueError as e:
            return {"files": [], "error": str(e)}

        merged = merged_chunks(real)
        files = []
        for dirpath, _dirnames, filenames in os.walk(real):
            for filename in sorted(filenames):
                full = os.path.join(dirpath, filename)
                rel = os.path.relpath(full, real).replace(os.sep, "/")
                if rel == node_runs.PRUNE_RECORD or not os.path.isfile(full):
                    continue
                st = os.stat(full)
                files.append(
                    {
                        "name": rel,
                        "path": full,
                        "size": st.st_size,
                        "mtime": st.st_mtime,
                        "kind": self._file_kind(rel, st.st_size, merged),
                    }
                )
        return {
            "rel_dir": rel_dir,
            "files": files,
            "record": retention.read_record(real),
        }

    @staticmethod
    def _file_kind(name: str, size: int, merged: dict[str, int]) -> str:
        """
        Classify a run's file for display.

        Returns:
            str: ``partial`` (a copy rsync never finished), ``video`` (a merged
            video), ``merged_chunk`` (a chunk its merged video's list names at this
            size), ``chunk``, or ``other``.
        """
        if node_runs.is_partial_copy(name):
            return "partial"
        if name.endswith(".mp4"):
            return "video"
        if name.endswith(".h264"):
            return "merged_chunk" if merged.get(name) == size else "chunk"
        return "other"

    # --- deleting -----------------------------------------------------------------

    @staticmethod
    def _summary(runs: list[dict]) -> dict:
        """
        Count, size and per-ethoscope breakdown of a list of runs.

        An ethoscope is a machine id, not a name: re-burning an SD card gives the
        same name a new id, and the two must not be added together.
        """
        by_machine: dict[tuple[str, str], dict] = {}
        for run in runs:
            key = (run["name"], run["machine_id"])
            entry = by_machine.setdefault(
                key,
                {
                    "name": run["name"],
                    "machine_id": run["machine_id"],
                    "runs": 0,
                    "bytes": 0,
                },
            )
            entry["runs"] += 1
            entry["bytes"] += run["size_bytes"]
        return {
            "runs": len(runs),
            "bytes": sum(r["size_bytes"] for r in runs),
            "by_ethoscope": [by_machine[k] for k in sorted(by_machine)],
        }

    @error_decorator
    def _prune(self, folder):
        """
        Delete runs from the node, leaving a record in each.

        Body: ``{"rel_dirs": [...]}`` for chosen runs, or ``{"older_than_days": N}``
        for every run whose data is older than N days; ``"dry_run": true`` only
        reports what would go. Runs that arrived in the last week are still being
        copied and are always held back.
        """
        name, directory = self._root(folder)
        if directory is None or name not in RUN_ROOTS:
            return {"error": f"Runs cannot be deleted from '{folder}'"}

        data = self.get_request_json()
        dry_run = bool(data.get("dry_run"))
        now = time.time()
        runs = node_runs.list_runs({name: directory})["runs"]

        if "rel_dirs" in data:
            rel_dirs = data.get("rel_dirs")
            if not isinstance(rel_dirs, list) or not all(
                isinstance(r, str) for r in rel_dirs
            ):
                return {"error": "rel_dirs must be a list of run folders"}
            chosen = retention.select_named(runs, rel_dirs, now)
            days = None
        else:
            try:
                days = int(data.get("older_than_days"))
            except (TypeError, ValueError):
                return {"error": "older_than_days must be a whole number of days"}
            if days < 1:
                return {"error": "older_than_days must be at least 1"}
            chosen = retention.select_expired(runs, days, now)
            chosen["unknown"] = []

        report = {
            "folder": name,
            "older_than_days": days,
            "dry_run": dry_run,
            "selected": [self._public_run(r) for r in chosen["selected"]],
            "held": [self._public_run(r) for r in chosen["held"]],
            "unknown": chosen["unknown"],
            "summary": self._summary(chosen["selected"]),
        }
        if dry_run:
            return report

        refusal = self._admin_refusal()
        if refusal:
            return {"error": refusal}

        if not self._prune_lock.acquire(blocking=False):
            return {"error": "Another deletion is already running"}
        try:
            pruned, failed, freed = [], [], 0
            for run in chosen["selected"]:
                try:
                    outcome = retention.prune_run(run["path"], {name: directory}, now)
                    pruned.append(run["rel_dir"])
                    freed += outcome["freed_bytes"]
                except Exception as e:
                    self.logger.error(f"Could not delete {run['path']}: {e}")
                    failed.append({"rel_dir": run["rel_dir"], "error": str(e)})
        finally:
            self._prune_lock.release()

        self.logger.info(
            f"Deleted {len(pruned)} run(s) from {directory}, freeing {freed} bytes; "
            f"{len(failed)} failed, {len(chosen['held'])} held back"
        )
        report.update({"pruned": pruned, "failed": failed, "freed_bytes": freed})
        return report

    @error_decorator
    def _remove_other(self, folder):
        """Delete loose files (outside run folders) chosen in the browser."""
        name, directory = self._root(folder)
        if directory is None:
            return {"error": f"Unknown folder '{folder}'"}
        refusal = self._admin_refusal()
        if refusal:
            return {"error": refusal}

        paths = self.get_request_json().get("paths")
        if not isinstance(paths, list):
            return {"error": "paths must be a list"}

        removed, failed = [], []
        for path in paths:
            try:
                _, real = node_runs.validate_other_file(path, {name: directory})
                os.unlink(real)
                removed.append(path)
            except (ValueError, OSError, TypeError) as e:
                failed.append({"path": path, "error": str(e)})
        return {"removed": removed, "failed": failed}

    @error_decorator
    def _set_retention(self):
        """Set the node-wide default age offered for deleting old runs."""
        refusal = self._admin_refusal()
        if refusal:
            return {"error": refusal}
        try:
            days = int(self.get_request_json().get("days"))
        except (TypeError, ValueError):
            return {"error": "days must be a whole number"}
        if days < 0:
            return {"error": "days cannot be negative"}

        self.config.content.setdefault("retention", {})["days"] = days
        self.config.save()
        return {"days": days}

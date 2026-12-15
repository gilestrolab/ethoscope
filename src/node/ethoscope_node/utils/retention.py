"""
Deleting old runs from the node without the backup copying them back.

The backup pulls every ethoscope's whole ``results/`` and ``videos/`` with rsync and
keeps no state, so a run simply deleted from the node comes straight back while the
ethoscope still holds it. And once the node's copy is gone, Free up space on the
ethoscope can no longer verify that copy, so it can never clear it.

Deleting a run here therefore leaves a record in its folder, ``.pruned.json``, listing
the name, size and mtime of every file removed. The record is written *before* any
file goes, and the folder is kept. It is the node saying "deleted on purpose":

* the backup excludes every recorded run (:func:`prune_excludes`);
* ``device_storage.classify_run`` accepts an ethoscope's file when the record names
  it at the same size and mtime, so Free up space still clears it.

Merged videos are a special case: ``device_storage`` only trusts a chunk list
(``<video>.mp4.json``) while its video is on the node, so the chunks a deleted list
named are carried into the record's ``chunks``.

Which runs to delete is decided by age, on demand: a run goes when the newest data
the ethoscope wrote into it is older than the retention period. A run that arrived on
the node in the last :data:`ARRIVAL_GRACE_S` is still being copied and is never
deleted, whatever its age or whoever asks.
"""

import datetime
import json
import os
import re
import stat
import tempfile

from ethoscope_node.utils.device_storage import merged_chunks
from ethoscope_node.utils.node_runs import (
    PRUNE_RECORD,
    is_valid_run_rel_dir,
    validate_run_dir,
)

DEFAULT_RETENTION_DAYS = 365
ARRIVAL_GRACE_S = 7 * 24 * 3600
CHUNK_LIST_SUFFIX = ".mp4.json"

# A chunk name fit for an rsync exclude line: no path separator, no wildcard.
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.@-]+$")


def retention_days(settings: dict | None) -> int:
    """
    Return the node's default retention period in days.

    Args:
        settings (dict | None): The node configuration (``config.content``).

    Returns:
        int: ``settings["retention"]["days"]`` as a non-negative integer, or
        :data:`DEFAULT_RETENTION_DAYS` when missing or invalid. ``0`` means keep
        everything.
    """
    try:
        days = int((settings or {}).get("retention", {}).get("days"))
    except (TypeError, ValueError, AttributeError):
        return DEFAULT_RETENTION_DAYS
    return days if days >= 0 else DEFAULT_RETENTION_DAYS


def read_record(run_dir: str) -> dict | None:
    """
    Read a run's prune record.

    Args:
        run_dir (str): The run directory.

    Returns:
        dict | None: The record, or None when absent or unreadable. ``files`` and
        ``chunks`` are always lists of dicts.
    """
    try:
        with open(os.path.join(run_dir, PRUNE_RECORD), encoding="utf-8") as f:
            record = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    for key in ("files", "chunks"):
        entries = record.get(key)
        record[key] = (
            [e for e in entries if isinstance(e, dict)]
            if isinstance(entries, list)
            else []
        )
    return record


def _merge(old: list[dict], new: list[dict]) -> list[dict]:
    """Merge record entries by name, the newer entry winning."""
    merged = {e.get("name"): e for e in old}
    merged.update({e["name"]: e for e in new})
    return [merged[k] for k in sorted(merged) if k]


def write_record(
    run_dir: str, files: list[dict], chunks: list[dict], now: float | None = None
) -> dict:
    """
    Write (or extend) a run's prune record atomically.

    Args:
        run_dir (str): The run directory.
        files (list[dict]): ``{"name", "size", "mtime"}`` of the files about to go.
        chunks (list[dict]): ``{"name", "size"}`` of chunks held by merged videos
            about to go.
        now (float | None): Timestamp for ``pruned_at``; defaults to now.

    Returns:
        dict: The record written.
    """
    old = read_record(run_dir) or {}
    record = {
        "pruned_at": datetime.datetime.fromtimestamp(
            now if now is not None else datetime.datetime.now().timestamp()
        ).isoformat(timespec="seconds"),
        "files": _merge(old.get("files", []), files),
        "chunks": _merge(old.get("chunks", []), chunks),
    }
    fd, tmp = tempfile.mkstemp(dir=run_dir, prefix=PRUNE_RECORD, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(run_dir, PRUNE_RECORD))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return record


def _run_files(run_dir: str) -> list[tuple[str, str, os.stat_result]]:
    """Return ``(name relative to the run, full path, stat)`` of its regular files."""
    found = []
    for dirpath, _dirnames, filenames in os.walk(run_dir):
        for filename in filenames:
            full = os.path.join(dirpath, filename)
            name = os.path.relpath(full, run_dir).replace(os.sep, "/")
            if name == PRUNE_RECORD:
                continue
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                found.append((name, full, st))
    return found


def _chunks_of(chunk_list_path: str) -> list[dict]:
    """Return the ``{"name", "size"}`` chunk entries of a merged video's chunk list."""
    try:
        with open(chunk_list_path, encoding="utf-8") as f:
            chunks = json.load(f).get("chunks", [])
        return [
            {"name": str(c["name"]), "size": int(c["size"])}
            for c in chunks
            if isinstance(c, dict)
        ]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def prune_run(path: str, roots: dict[str, str], now: float | None = None) -> dict:
    """
    Delete a run's files from the node, leaving its folder and a record.

    The record is written before anything is deleted; a failure part-way leaves the
    remaining files listed, and running this again finishes the job.

    Args:
        path (str): Absolute run directory.
        roots (dict[str, str]): Root key to directory, as for ``node_runs.list_runs``.
        now (float | None): Timestamp for the record.

    Returns:
        dict: ``{"path", "freed_bytes", "files"}``.

    Raises:
        ValueError: If ``path`` is not a run directory under the roots.
        OSError: If the record cannot be written (nothing is deleted then).
    """
    _, real = validate_run_dir(path, roots)
    if not os.path.isdir(real):
        raise FileNotFoundError("no such run directory")

    found = _run_files(real)
    chunks: list[dict] = []
    for name, full, _st in found:
        if name.endswith(CHUNK_LIST_SUFFIX):
            chunks.extend(_chunks_of(full))

    write_record(
        real,
        [{"name": n, "size": st.st_size, "mtime": st.st_mtime} for n, _f, st in found],
        chunks,
        now,
    )

    freed = 0
    for _name, full, st in found:
        os.unlink(full)
        freed += st.st_size

    # Reason: keep the run folder (it holds the record) but drop any emptied
    # sub-folders, deepest first.
    for dirpath, _dirnames, _filenames in os.walk(real, topdown=False):
        if dirpath != real:
            try:
                os.rmdir(dirpath)
            except OSError:
                pass

    return {"path": path, "freed_bytes": freed, "files": len(found)}


def _held_back(run: dict, now: float) -> bool:
    """True while a run is still arriving on the node."""
    return run.get("arrived") is not None and now - run["arrived"] < ARRIVAL_GRACE_S


def select_expired(runs: list[dict], days: int, now: float) -> dict:
    """
    Pick the runs whose data is older than ``days``.

    Args:
        runs (list[dict]): Summaries from ``node_runs.list_runs``.
        days (int): Retention period; ``0`` or less selects nothing.
        now (float): Current time (node clock).

    Returns:
        dict: ``{"selected": [...], "held": [...]}``. ``held`` are old runs that
        arrived within the grace period. Runs with no files left are ignored.
    """
    selected: list[dict] = []
    held: list[dict] = []
    if days <= 0:
        return {"selected": selected, "held": held}

    cutoff = now - days * 86400
    for run in runs:
        if not run.get("n_files") or run.get("data_mtime") is None:
            continue
        if run["data_mtime"] >= cutoff:
            continue
        (held if _held_back(run, now) else selected).append(run)
    return {"selected": selected, "held": held}


def select_named(runs: list[dict], rel_dirs: list[str], now: float) -> dict:
    """
    Pick the runs a user chose by name.

    Args:
        runs (list[dict]): Summaries from ``node_runs.list_runs`` for one root.
        rel_dirs (list[str]): The chosen ``rel_dir`` values.
        now (float): Current time (node clock).

    Returns:
        dict: ``{"selected": [...], "held": [...], "unknown": [...]}``. ``held`` are
        runs that arrived within the grace period; ``unknown`` are names that match
        no run with files.
    """
    by_rel = {r["rel_dir"]: r for r in runs if r.get("n_files")}
    selected: list[dict] = []
    held: list[dict] = []
    unknown: list[str] = []
    for rel in dict.fromkeys(rel_dirs or []):
        run = by_rel.get(rel)
        if run is None:
            unknown.append(rel)
        elif _held_back(run, now):
            held.append(run)
        else:
            selected.append(run)
    return {"selected": selected, "held": held, "unknown": unknown}


def _run_dirs(root: str | None):
    """
    Yield ``(rel_dir, path)`` for every well-formed run folder under ``root``.

    Walks exactly three levels with ``scandir`` (machine id, name, date), never
    following symlinks, so it costs a few thousand directory reads on a full node.
    """
    if not root or not os.path.isdir(root):
        return
    try:
        machines = list(os.scandir(root))
    except OSError:
        return
    for machine in machines:
        if not machine.is_dir(follow_symlinks=False):
            continue
        try:
            names = list(os.scandir(machine.path))
        except OSError:
            continue
        for name in names:
            if not name.is_dir(follow_symlinks=False):
                continue
            try:
                dates = list(os.scandir(name.path))
            except OSError:
                continue
            for date in dates:
                rel = f"{machine.name}/{name.name}/{date.name}"
                if date.is_dir(follow_symlinks=False) and is_valid_run_rel_dir(rel):
                    yield rel, date.path


def prune_excludes(root: str | None) -> list[str]:
    """
    Return rsync exclude lines for every run under ``root`` that has a record.

    Args:
        root (str | None): A node data root (results or videos).

    Returns:
        list[str]: Anchored ``/<machine_id>/<name>/<date>/`` lines, sorted, only for
        well-formed run paths, so no line can hold an rsync wildcard.
    """
    return sorted(
        f"/{rel}/"
        for rel, path in _run_dirs(root)
        if os.path.isfile(os.path.join(path, PRUNE_RECORD))
    )


def merged_chunk_excludes(root: str | None) -> list[str]:
    """
    Return rsync exclude lines for chunks a merged video holds and the node deleted.

    The nightly merge deletes chunks once their video has settled
    (``accessories/h264_to_mp4.py``); its chunk list is the record that they went on
    purpose, as ``.pruned.json`` is for whole runs. Only lists whose video is still on
    the node count (``device_storage.merged_chunks``, the rule Free up space uses), and
    only chunks missing on the node are excluded: present ones rsync still checks.

    Args:
        root (str | None): A node data root (videos).

    Returns:
        list[str]: Anchored ``/<machine_id>/<name>/<date>/<chunk>`` lines, sorted;
        chunk names that could read as an rsync pattern are skipped.
    """
    lines = []
    for rel, path in _run_dirs(root):
        for chunk in merged_chunks(path):
            if SAFE_NAME_RE.match(chunk) and not os.path.lexists(
                os.path.join(path, chunk)
            ):
                lines.append(f"/{rel}/{chunk}")
    return sorted(lines)


def backup_excludes(root: str | None) -> list[str]:
    """Everything under ``root`` the node removed on purpose, for rsync to skip."""
    return prune_excludes(root) + merged_chunk_excludes(root)


def write_exclude_file(lines: list[str]) -> str | None:
    """
    Write rsync exclude lines to a temporary file.

    Args:
        lines (list[str]): Lines from :func:`prune_excludes`.

    Returns:
        str | None: The file's path (the caller deletes it), or None when there is
        nothing to exclude.
    """
    if not lines:
        return None
    fd, path = tempfile.mkstemp(prefix="ethoscope_pruned_", suffix=".exclude")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path

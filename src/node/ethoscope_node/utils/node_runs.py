"""
The runs held in the node's own results and videos folders.

The backup mirrors every ethoscope's data onto the node with rsync, so the node's
folders have the same layout as a device's::

    <results root>/<machine_id>/<machine_name>/<YYYY-MM-DD_HH-MM-SS>/...
    <videos root>/<machine_id>/<machine_name>/<YYYY-MM-DD_HH-MM-SS>/...

Each such directory is a *run*. This module lists them, one summary per run instead
of one row per file, and validates paths sent back by a browser before anything acts
on them. Its layout rules and validation are a copy of the device's
``ethoscope.utils.storage`` (the two packages must not import each other), extended
with what only the node knows:

* how old a run's *data* is: the newest mtime among the files the ethoscope wrote.
  rsync preserves mtimes, so this is the ethoscope's own date. Files the node writes
  into a run folder (hidden files such as ``.<db>.quick_check.log``, and the merged
  ``*.mp4`` / ``*.mp4.json``) are left out, otherwise a nightly merge or a database
  check would make an old run look new;
* when the run last *arrived*: the newest ctime, which is the node's clock;
* whether the run was deleted on purpose, signalled by a ``.pruned.json`` record
  (see :mod:`ethoscope_node.utils.retention`).
"""

import os
import re
import stat

# <machine_id>/<machine_name>/<date_time>: the three components under a data root
# that make a run directory. Same rules as the device's ethoscope.utils.storage.
RUN_DEPTH = 3
RUN_COMPONENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
RUN_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$")

# The record left in a run folder when the node deletes the run's files on purpose.
PRUNE_RECORD = ".pruned.json"

# Files the node itself writes into run folders, by suffix.
NODE_WRITTEN_SUFFIXES = (".mp4", ".mp4.json")

# rsync writes into ``.<name>.<6 random characters>`` and renames on completion; one
# left behind is a copy that was interrupted (rsync killed mid-transfer).
PARTIAL_COPY_RE = re.compile(r"^\..+\.[A-Za-z0-9]{6}$")


def is_valid_run_rel_dir(rel_dir: str) -> bool:
    """
    Check that ``rel_dir`` has the shape of a run directory relative to a root.

    Args:
        rel_dir (str): Path relative to a data root, ``/``-separated.

    Returns:
        bool: True for ``<machine_id>/<name>/<YYYY-MM-DD_HH-MM-SS>`` made only of
        letters, digits, ``_``, ``.`` and ``-`` (so never an rsync wildcard).
    """
    if not isinstance(rel_dir, str):
        return False
    parts = rel_dir.split("/")
    return (
        len(parts) == RUN_DEPTH
        and all(RUN_COMPONENT_RE.match(p) and p not in (".", "..") for p in parts)
        and bool(RUN_DATETIME_RE.match(parts[-1]))
    )


def is_node_written(name: str) -> bool:
    """
    Tell whether a file in a run folder was written by the node, not the ethoscope.

    Args:
        name (str): File name, possibly relative to the run directory.

    Returns:
        bool: True for hidden files (check logs, rsync temporaries, the prune
        record) and for merged videos and their chunk lists.
    """
    base = os.path.basename(name)
    return base.startswith(".") or base.endswith(NODE_WRITTEN_SUFFIXES)


def is_partial_copy(name: str) -> bool:
    """True for rsync's temporary file of a copy that never finished."""
    return bool(PARTIAL_COPY_RE.match(os.path.basename(name)))


def _new_run(key: str, root: str, run_rel: str) -> dict:
    """Return an empty run summary."""
    parts = run_rel.split(os.sep)
    return {
        "root": key,
        "rel_dir": "/".join(parts),
        "path": os.path.join(root, run_rel),
        "machine_id": parts[0],
        "name": parts[1],
        "date": parts[2],
        "n_files": 0,
        "n_chunks": 0,
        "merged": False,
        "size_bytes": 0,
        "data_mtime": None,
        "_any_mtime": None,
        "arrived": None,
        "pruned_at": None,
        "files": [],
    }


def _add_file(run: dict, name: str, st: os.stat_result, with_files: bool) -> None:
    """Fold one regular file into its run summary."""
    if name == PRUNE_RECORD:
        run["pruned_at"] = st.st_mtime
        return

    run["n_files"] += 1
    run["size_bytes"] += st.st_size
    run["arrived"] = max(run["arrived"] or 0, st.st_ctime)
    run["_any_mtime"] = max(run["_any_mtime"] or 0, st.st_mtime)
    if not is_node_written(name):
        run["data_mtime"] = max(run["data_mtime"] or 0, st.st_mtime)
        if name.endswith(".h264"):
            run["n_chunks"] += 1
    elif name.endswith(".mp4.json"):
        run["merged"] = True
    if with_files:
        run["files"].append({"name": name, "size": st.st_size, "mtime": st.st_mtime})


def list_runs(roots: dict[str, str], with_files: bool = False) -> dict:
    """
    Summarise every run directory under the node's data roots.

    Args:
        roots (dict[str, str]): Root key (``"results"``, ``"videos"``) to directory.
            Missing directories are skipped.
        with_files (bool): Also return each run's files (name relative to the run,
            size, mtime). Off by default: a browser needs one line per run.

    Returns:
        dict: ``{"runs": [...], "other": [...]}``. A run carries ``root``,
        ``rel_dir`` (``/``-separated), ``path``, ``machine_id``, ``name``, ``date``,
        ``n_files``, ``n_chunks`` (video chunks), ``merged`` (a merged video's chunk
        list is present), ``size_bytes``, ``data_mtime`` (newest mtime of the files the
        ethoscope wrote, or of any file when there are none), ``arrived`` (newest
        ctime), ``pruned_at`` (mtime of its ``.pruned.json``, or None) and ``files``.
        The record itself is not counted as a file. ``other`` lists files shallower
        than run depth as ``{"root", "name", "path", "size", "mtime"}``. Runs are
        sorted by date-time, oldest first.
    """
    runs: dict[str, dict] = {}
    other: list[dict] = []

    for key, root in roots.items():
        if not root:
            continue
        root = os.path.abspath(root)
        if not os.path.isdir(root):
            continue

        for dirpath, dirnames, filenames in os.walk(root):
            rel_dir = os.path.relpath(dirpath, root)
            parts = [] if rel_dir == os.curdir else rel_dir.split(os.sep)

            # Reason: above run depth, hidden entries are the node's own (the backup's
            # videos/.cache, say), not data anyone should browse or delete. Inside a
            # run they are kept: check logs and the prune record live there.
            if len(parts) < RUN_DEPTH:
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                filenames = [f for f in filenames if not f.startswith(".")]

            for filename in filenames:
                full = os.path.join(dirpath, filename)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                # Reason: only regular files are data; a symlink's size says nothing
                # about what it points at, so it neither counts nor gets reported.
                if not stat.S_ISREG(st.st_mode):
                    continue

                if len(parts) < RUN_DEPTH:
                    other.append(
                        {
                            "root": key,
                            "name": os.path.relpath(full, root).replace(os.sep, "/"),
                            "path": full,
                            "size": st.st_size,
                            "mtime": st.st_mtime,
                        }
                    )
                    continue

                run_rel = os.sep.join(parts[:RUN_DEPTH])
                run_path = os.path.join(root, run_rel)
                run = runs.get(run_path)
                if run is None:
                    run = runs[run_path] = _new_run(key, root, run_rel)
                name = os.path.relpath(full, run_path).replace(os.sep, "/")
                _add_file(run, name, st, with_files)

    ordered = sorted(runs.values(), key=lambda r: (r["date"], r["root"], r["rel_dir"]))
    for run in ordered:
        if run["data_mtime"] is None:
            run["data_mtime"] = run["_any_mtime"]
        del run["_any_mtime"]
        if not with_files:
            del run["files"]
    return {"runs": ordered, "other": other}


def _resolve_under(path: str, roots: dict[str, str]) -> tuple[str, str, list[str]]:
    """
    Resolve ``path`` and find which root it sits under.

    Returns:
        tuple: ``(root_key, resolved_path, parts relative to the root)``.

    Raises:
        ValueError: If the path is not absolute or is under none of the roots.
    """
    if not isinstance(path, str) or not os.path.isabs(path):
        raise ValueError(f"not an absolute path: {path!r}")

    real = os.path.realpath(path)
    for key, root in roots.items():
        if not root:
            continue
        rel = os.path.relpath(real, os.path.realpath(root))
        if rel == os.curdir or rel.startswith(os.pardir) or os.path.isabs(rel):
            continue
        return key, real, rel.split(os.sep)

    raise ValueError(f"outside the node data folders: {path}")


def validate_run_dir(path: str, roots: dict[str, str]) -> tuple[str, str]:
    """
    Check that ``path`` names a run directory under one of the data roots.

    Symlinks are resolved first, so a link pointing outside the roots is rejected
    along with relative paths, ``..`` tricks, and paths at the wrong depth.

    Args:
        path (str): Absolute path of the directory to validate.
        roots (dict[str, str]): Same mapping as for :func:`list_runs`.

    Returns:
        tuple[str, str]: ``(root_key, resolved_path)``.

    Raises:
        ValueError: If the path is not a well-formed run directory under a root.
    """
    key, real, parts = _resolve_under(path, roots)
    if len(parts) != RUN_DEPTH:
        raise ValueError(f"not a run directory (expected {RUN_DEPTH} levels): {path}")
    if not all(RUN_COMPONENT_RE.match(p) for p in parts):
        raise ValueError(f"unexpected characters in run path: {path}")
    if not RUN_DATETIME_RE.match(parts[-1]):
        raise ValueError(f"run directory is not named after a date-time: {path}")
    return key, real


def locate_download(path: str, roots: dict[str, str]) -> tuple[str, str]:
    """
    Check that ``path`` is a regular file under one of the roots, for download.

    Args:
        path (str): Absolute path asked for.
        roots (dict[str, str]): Name to directory of every folder that may be served.

    Returns:
        tuple[str, str]: ``(root directory, path relative to it)``, symlinks resolved.

    Raises:
        ValueError: If the file is outside every root or is not a regular file.
    """
    key, real, parts = _resolve_under(path, roots)
    if not os.path.isfile(real):
        raise ValueError(f"not a file: {path}")
    return os.path.realpath(roots[key]), os.sep.join(parts)


def validate_other_file(path: str, roots: dict[str, str]) -> tuple[str, str]:
    """
    Check that ``path`` is a loose regular file under a root, above run depth.

    Args:
        path (str): Absolute path of the file.
        roots (dict[str, str]): Same mapping as for :func:`list_runs`.

    Returns:
        tuple[str, str]: ``(root_key, resolved_path)``.

    Raises:
        ValueError: If the path is outside the roots, inside a run directory, a
            symlink, or not a regular file.
    """
    key, real, parts = _resolve_under(path, roots)
    if len(parts) > RUN_DEPTH:
        raise ValueError(f"inside a run directory: {path}")
    if os.path.islink(path):
        raise ValueError(f"a symbolic link: {path}")
    if not os.path.isfile(real):
        raise ValueError(f"not a file: {path}")
    return key, real

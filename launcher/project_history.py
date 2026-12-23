"""Resolve only explicitly assigned local threads whose old root has disappeared."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3


def folder(value):
    # The state DB can store Windows extended paths even when RPCs omit the prefix.
    path = str(value)
    if path.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + path[8:])
    return Path(path[4:] if path.startswith("\\\\?\\") else path)


def moved_threads(home, projects):
    """No name matching, no writes, no searching other Codex homes or remote hosts."""
    if not home:
        return {}
    try:
        home = Path(home)
        data = json.loads((home / ".codex-global-state.json").read_text("utf-8"))
        migration = data["app-server-project-id-by-legacy-project-id-by-host"]["local:" + str(home)]
        previous = data["local-projects"]
        assignments = data["thread-project-assignments"]
        hosts = data.get("thread-project-membership-host-ids", {})
        excluded = set(data.get("projectless-thread-ids", []))
        result = {}
        uri = (home / "state_5.sqlite").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=.25)) as db:
            db.execute("PRAGMA query_only=ON")
            roots = {}
            for pid, path in db.execute("SELECT project_id, path FROM project_roots"):
                roots.setdefault(pid, []).append(folder(path))
            changes = {}
            for legacy, pid in migration.items():
                old = previous.get(legacy, {}).get("rootPaths", [])
                current = roots.get(pid, [])
                if len(old) != 1 or len(current) != 1 or current[0] not in projects:
                    continue
                before, after = folder(old[0]), current[0]
                if (before.is_absolute() and before != after and not before.exists()
                        and after.is_dir() and after.resolve() == after):
                    changes[legacy] = (before, after, pid)
            for tid, info in assignments.items():
                if (tid in excluded or hosts.get(tid, "local") != "local"
                        or not isinstance(info, dict) or info.get("projectKind") != "local"):
                    continue
                change = changes.get(info.get("projectId"))
                if not change:
                    continue
                before, after, pid = change
                row = db.execute(
                    "SELECT cwd FROM threads WHERE id=? AND archived=0 AND source IN ('vscode','cli','appServer') "
                    "AND thread_source='user' AND attached_thread_parent_id IS NULL "
                    "AND (project_id IS NULL OR project_id=?)", (tid, pid)).fetchone()
                if row and folder(row[0]) == before:
                    result[tid] = (before, after)
        return result
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        # A new/unsupported state schema must never grant additional access.
        return {}

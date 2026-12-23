"""Read only the model fields for already authorized sessions."""
from contextlib import closing
from pathlib import Path
import sqlite3


def label(value):
    if isinstance(value, str) and value.strip() and len(value) <= 150 and value.isprintable():
        return value.strip()
    return None


def settings(info, source="server"):
    model = label(info.get("model"))
    effort = label(info.get("reasoningEffort")) or label(info.get("effort"))
    if not model and not effort:
        return {}
    return dict(model=model, effort=effort, source=source)


def saved_settings(home, ids):
    """Never read a conversation file or substitute global defaults for a thread."""
    if not home or not ids:
        return {}
    try:
        uri = (Path(home) / "state_5.sqlite").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=.2)) as db:
            db.execute("PRAGMA query_only=ON")
            result = {}
            ids = list(ids)
            for offset in range(0, len(ids), 300):
                keys = ids[offset:offset+300]
                query = ("SELECT id, model, reasoning_effort FROM threads WHERE archived=0 AND id IN ("
                         + ",".join("?" for _ in keys) + ")")
                for tid, model, effort in db.execute(query, keys):
                    result[tid] = settings(dict(model=model, effort=effort), "record")
            return result
    except (sqlite3.Error, OSError, ValueError):
        return {}


async def available_models(client, provider):
    """Return only the public model identifiers and choices advertised for this provider."""
    options = {}
    params = dict(limit=100, includeHidden=False)
    if provider:
        params["modelProvider"] = provider
    for _ in range(5):
        page = await client.call("model/list", **params)
        for item in page.get("data", []):
            model = label(item.get("model"))
            if not model or item.get("hidden") or model in options:
                continue
            modes = item.get("inputModalities") or []
            if modes and "text" not in modes:
                continue
            efforts = []
            for entry in item.get("supportedReasoningEfforts") or []:
                effort = label(entry.get("reasoningEffort")) if isinstance(entry, dict) else None
                if effort and effort not in efforts:
                    efforts.append(effort)
            default = label(item.get("defaultReasoningEffort"))
            if efforts:
                options[model] = dict(model=model, efforts=efforts, default=default if default in efforts else None,
                                      images=not modes or "image" in modes)
        cursor = page.get("nextCursor")
        if not cursor or cursor == params.get("cursor"):
            break
        params["cursor"] = cursor
    return options

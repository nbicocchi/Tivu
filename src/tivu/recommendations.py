"""Compact guide snapshots and programme recommendation reconciliation."""

import json
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from .llm import LlmDriver
from .storage import Store

_LOG = logging.getLogger(__name__)
_MAX_DESCRIPTION_CHARS = 500
_COLUMNS = [
    "id", "title", "subtitle", "year", "start_hour", "end_hour", "genres", "description",
]


def _compact(value):
    return " ".join((value or "").split())


def _guide(snapshot, zone):
    rows = [_COLUMNS]

    for identifier, programme in snapshot.items():
        description = _compact(programme.get("description"))

        if len(description) > _MAX_DESCRIPTION_CHARS:
            description = description[:_MAX_DESCRIPTION_CHARS - 1].rsplit(" ", 1)[0] + "…"

        # Local integer hours keep viewing-time context without full timestamps.
        start = datetime.fromtimestamp(programme["start"], zone).hour
        end = (
            datetime.fromtimestamp(programme["end"], zone).hour
            if programme["end"] is not None else None
        )

        rows.append([
            identifier, _compact(programme["title"]),
            _compact(programme.get("subtitle")), _compact(programme.get("year")),
            start, end,
            programme.get("categories", []), description,
        ])

    # Arrays avoid repeated field names; JSON escaping preserves row boundaries.
    return "\n".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows)


class Recommender:
    def __init__(self, config, store=None, llm=None):
        self._config = config
        self._store = store
        self._llm = llm

    def select(self, query=None):
        settings = self._config["llm"]
        llm = self._llm if self._llm is not None else LlmDriver(settings)

        if not llm.available():
            raise RuntimeError("Configure an LLM endpoint or sign in with --chatgpt-login")

        store = self._store if self._store is not None else Store(
            self._config["storage"]["database"],
        )
        # Discovery supplies transient preferences without reading or changing saved ones.
        if query is None:
            query = store.ai_query()

        if not query.strip():
            raise RuntimeError("Enter an AI query in AI scheduled recordings")

        # Exclude started programmes before deduplication and the request limit.
        now = time.time()
        snapshot = {}
        titles = set()

        for programme in store.programmes(now):
            if programme["start"] <= now:
                continue

            title = _compact(programme["title"]).casefold()

            if title in titles:
                continue

            titles.add(title)
            snapshot[len(snapshot) + 1] = programme

            if len(snapshot) >= settings["max_programmes"]:
                break

        if not snapshot:
            return []

        limit = settings["max_results"]
        zone = ZoneInfo(self._config["time"]["timezone"])
        # Report each invocation without exposing preferences or programme contents.
        _LOG.info(
            "Invoking LLM: programmes=%d max_results=%d", len(snapshot), limit,
        )
        identifiers = llm.select(_guide(snapshot, zone), query, limit)

        if not isinstance(identifiers, list):
            raise RuntimeError("LLM selection is invalid")

        selected = []
        seen = set()

        # Ignore invalid suggestions; resolve only against this request's snapshot.
        for identifier in identifiers:
            if (
                type(identifier) is not int or identifier not in snapshot
                or identifier in seen
            ):
                continue

            seen.add(identifier)
            selected.append(snapshot[identifier])

            if len(selected) >= limit:
                break

        if len(selected) != len(identifiers):
            _LOG.warning("LLM discarded %d selection IDs", len(identifiers) - len(selected))

        return selected

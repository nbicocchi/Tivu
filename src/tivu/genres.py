"""Normalize guide categories without changing programme or filter shapes."""

import logging

from .llm import MAX_GENRES, LlmDriver

_LOG = logging.getLogger("tv-recorder")


class GenreNormalizer:
    def __init__(self, settings, llm=None):
        self._settings = settings
        self._llm = llm

    def normalize(self, programmes):
        categories = sorted({
            category for programme in programmes
            for category in programme.get("categories", [])
        })

        if not categories:
            return

        # Validate the whole mapping before replacing any original category.
        try:
            driver = self._llm if self._llm is not None else LlmDriver(self._settings)

            if not driver.available():
                return

            _LOG.info(
                "Invoking LLM: model=%s categories=%d",
                self._settings["model"], len(categories),
            )
            mapping = self._validate(driver.normalize(categories), categories)
        except Exception:
            _LOG.exception("Could not normalize EPG categories; keeping originals")
            return

        for programme in programmes:
            programme["categories"] = list(dict.fromkeys(
                genre for category in programme.get("categories", [])
                for genre in mapping[category]
            ))

    def _validate(self, mapping, categories):
        if not isinstance(mapping, dict) or set(mapping) != set(categories):
            raise RuntimeError("LLM returned an incomplete category mapping")

        result = {}
        labels = {}

        for category, genres in mapping.items():
            if not isinstance(genres, list) or not genres:
                raise RuntimeError("LLM returned invalid categories")

            cleaned = []

            for genre in genres:
                if not isinstance(genre, str) or not genre.strip():
                    raise RuntimeError("LLM returned an invalid category")

                label = " ".join(genre.split())
                cleaned.append(labels.setdefault(label.casefold(), label))

            result[category] = list(dict.fromkeys(cleaned))

        if len(labels) > MAX_GENRES:
            raise RuntimeError(
                f"LLM returned {len(labels)} distinct genres; expected at most {MAX_GENRES}"
            )

        return result

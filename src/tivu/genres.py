"""Normalize guide categories without changing programme or filter shapes."""

import logging

_LOG = logging.getLogger(__name__)


class GenreNormalizer:
    def __init__(self, llm):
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
            driver = self._llm

            if not driver.available():
                return

            _LOG.info("Invoking LLM: categories=%d", len(categories))
            mapping = self._validate(driver.normalize(categories), categories)
        except Exception:
            _LOG.exception("Could not normalize EPG categories; keeping originals")
            return

        for programme in programmes:
            programme["categories"] = list(dict.fromkeys(
                genre for category in programme.get("categories", [])
                for genre in mapping[category]
            ))

        normalized = {genre for genres in mapping.values() for genre in genres}
        _LOG.info("EPG genres normalized: categories=%d genres=%d", len(categories), len(normalized))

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

        return result

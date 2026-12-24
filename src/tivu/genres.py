"""The fixed 24-genre library taxonomy."""

import re
import unicodedata

GENRES = (
    "Action", "Adventure", "Animation", "Biography", "Comedy", "Crime",
    "Documentary", "Drama", "Family", "Fantasy", "History", "Horror", "Music",
    "Mystery", "News", "Reality", "Romance", "Science Fiction", "Sport",
    "Talk Show", "Thriller", "War", "Western", "Other",
)
_INDEX = {name.casefold(): name for name in GENRES}


def normalize_word(value):
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def normalize_genre(value):
    if not isinstance(value, str):
        return "Other"
    return _INDEX.get(value.strip().casefold(), "Other")

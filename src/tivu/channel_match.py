"""Channel identity and programme matching shared by parsing and storage."""

import re
import unicodedata


def channel_key(value):
    value = unicodedata.normalize("NFKD", value).casefold()
    value = re.sub(r"\[[^]]*]|\([^)]*\)", "", value)
    value = re.sub(r"\b(?:uhd|fhd|hd|sd|4k|\d{3,4}p)\b", "", value)
    return "".join(c for c in value if c.isalnum())


def _match_channels(definitions, channels):
    matches = {}

    # Ambiguous names cannot select a guide safely.
    for channel in channels:
        if channel["epg_id"] in definitions:
            matches.setdefault(channel["epg_id"], []).append(channel)
            continue

        names = {channel_key(channel["name"]), channel_key(channel["alias"])} - {""}
        candidates = [
            key for key, aliases in definitions.items()
            if names & {channel_key(name) for name in aliases}
        ]

        if len(candidates) == 1:
            matches.setdefault(candidates[0], []).append(channel)

    return matches


def match_programmes(definitions, channels, entries):
    matches = _match_channels(definitions, channels)
    programmes = []

    for entry in entries:
        matched = matches.get(entry["epg_id"])

        if not matched:
            continue

        programme = dict(entry)
        del programme["epg_id"]

        for channel in matched:
            programmes.append({
                **programme, "channel": channel["name"], "url": channel["url"],
            })

    return sorted(programmes, key=lambda p: (p["start"], p["channel"], p["title"]))

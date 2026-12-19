"""Shared playlist and guide for parser and recorder tests."""

from tivu.channel_match import match_programmes
from tivu.sources import parse_epg

_PLAYLIST = """#EXTM3U
#EXTINF:-1 tvg-id="one",Channel One HD
https://example.com/one
#EXTINF:-1 tvg-id="sky",Sky Cinema
https://example.com/sky
"""
_EPG = b"""<tv>
<channel id="one"><display-name>Channel One</display-name></channel>
<channel id="two"><display-name>Channel Two</display-name></channel>
<programme channel="one" start="20991210200000 +0000" stop="20991210210000 +0000">
<title>Available programme</title></programme>
<programme channel="two" start="20991210200000 +0000" stop="20991210210000 +0000">
<title>Unavailable programme</title></programme></tv>"""


def matched_epg(data, channels, now):
    definitions, programmes = parse_epg(data, now)
    return match_programmes(definitions, channels, programmes)


def seed_guide(store, programmes, now, padding):
    # Give synthetic programmes the same channel lookup as downloaded data.
    channels = {}
    entries = []

    for row in programmes:
        name = row["channel"]
        channels.setdefault(name, {"name": name, "epg_id": name, "alias": "", "url": row["url"]})
        entries.append({"categories": [], "subtitle": "", "year": "", **row, "epg_id": name})

    if channels:
        store.save_channels(list(channels.values()), now, padding)

    store.save_epg({name: [name] for name in channels}, entries, now, padding)

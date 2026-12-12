"""Shared playlist and guide for parser and recorder tests."""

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

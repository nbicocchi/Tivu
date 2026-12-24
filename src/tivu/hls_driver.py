"""Live HLS capture that survives provider program changes."""

import logging
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urljoin

from .domain import FFMPEG_COMMAND
from .probe_driver import probe_once
from .safe_http import FetchError, fetch_url

_LOG = logging.getLogger(__name__)

_MAX_PLAYLIST_BYTES = 2 * 1024 * 1024
_MAX_SEGMENT_BYTES = 64 * 1024 * 1024
_MAX_KEY_BYTES = 64
_TIMEOUT = 15
_ATTEMPTS = 3
_RETRY_DELAY = 0.5
_LIVE_SEGMENTS = 3
_POLL_SECONDS = 1.0
_OPENSSL_COMMAND = "openssl"
_AES_METHOD = "AES-128"
_ATTR_RE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')
_EXTENSION_RE = re.compile(r"\.[A-Za-z0-9]{2,5}$")
_DEFAULT_TARGET = 4.0

HLS_FALLBACK = 2


class HlsUnsupported(RuntimeError):
    """Playlist feature not handled by segment collector."""


class HlsFailed(RuntimeError):
    """Playlist or segment capture failed."""


def _attrs(text):
    return {key: value.strip('"') for key, value in _ATTR_RE.findall(text)}


def _url(base, value):
    return urljoin(base, value.strip())


def _area(value):
    try:
        width, height = str(value or "").lower().split("x")
        return int(width) * int(height)
    except ValueError:
        return 0


def _number(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _fetch_text(url):
    for attempt in range(_ATTEMPTS):
        try:
            response, data = fetch_url(
                url, max_bytes=_MAX_PLAYLIST_BYTES, timeout=_TIMEOUT,
            )
            return data.decode("utf-8", errors="replace"), response.geturl()
        except FetchError as error:
            if attempt + 1 >= _ATTEMPTS:
                raise HlsFailed(str(error)) from None
            time.sleep(_RETRY_DELAY * (attempt + 1))


def _fetch_bytes(url, limit):
    for attempt in range(_ATTEMPTS):
        try:
            _response, data = fetch_url(
                url, max_bytes=limit, timeout=_TIMEOUT,
            )
            return data
        except FetchError as error:
            if attempt + 1 >= _ATTEMPTS:
                raise HlsFailed(str(error)) from None
            time.sleep(_RETRY_DELAY * (attempt + 1))


def _select_audio(entries, group, base):
    choices = [
        (attrs, uri) for attrs, uri in entries
        if attrs.get("TYPE") == "AUDIO" and group
        and attrs.get("GROUP-ID") == group and attrs.get("URI")
    ]
    if not choices:
        return None
    best = next(
        (pair for pair in choices if pair[0].get("DEFAULT") == "YES"),
        next((pair for pair in choices if pair[0].get("AUTOSELECT") == "YES"), choices[0]),
    )
    return _url(base, best[1])


def _parse_master(text, base):
    entries = []
    audio = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF:"):
            next_line = next(
                (lines[pos].strip() for pos in range(index + 1, len(lines))
                 if lines[pos].strip() and not lines[pos].startswith("#")),
                "",
            )
            if next_line:
                entries.append((_attrs(line.split(":", 1)[1]), next_line))
        elif line.startswith("#EXT-X-MEDIA:"):
            attrs = _attrs(line.split(":", 1)[1])
            if attrs.get("URI"):
                audio.append((attrs, attrs["URI"]))
    if not entries:
        return None
    variant_attrs, variant_uri = max(
        entries,
        key=lambda pair: (
            _area(pair[0].get("RESOLUTION")),
            _number(pair[0].get("BANDWIDTH")),
        ),
    )
    audio_uri = _select_audio(audio, variant_attrs.get("AUDIO"), base)
    return _url(base, variant_uri), audio_uri


def _key_from(line, base):
    attrs = _attrs(line.split(":", 1)[1])
    method = attrs.get("METHOD", "NONE")
    if method == "NONE":
        return None
    if method != _AES_METHOD or not attrs.get("URI"):
        raise HlsUnsupported(f"Unsupported HLS encryption: {method}")
    iv = attrs.get("IV", "").lower()
    if iv.startswith("0x"):
        iv = iv[2:]
    return {"uri": _url(base, attrs["URI"]), "iv": iv or None}


def _parse_media(text, base):
    sequence = 0
    target = _DEFAULT_TARGET
    endlist = False
    key = None
    duration = None
    segments = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            sequence = _number(line.split(":", 1)[1], 0)
        elif line.startswith("#EXT-X-TARGETDURATION:"):
            try:
                target = max(1.0, float(line.split(":", 1)[1]))
            except ValueError:
                pass
        elif line.startswith("#EXTINF:"):
            try:
                duration = float(line.split(":", 1)[1].split(",", 1)[0])
            except ValueError:
                duration = None
        elif line.startswith("#EXT-X-KEY:"):
            key = _key_from(line, base)
        elif line.startswith("#EXT-X-MAP:") or line.startswith("#EXT-X-BYTERANGE:"):
            raise HlsUnsupported("Byte-range or fragmented HLS segments")
        elif line.startswith("#EXT-X-ENDLIST"):
            endlist = True
        elif not line.startswith("#"):
            if duration is None:
                continue
            segments.append({
                "seq": sequence,
                "duration": duration,
                "url": _url(base, line),
                "key": key,
            })
            sequence += 1
            duration = None
    return {"segments": segments, "target": target, "endlist": endlist}


def _segment_extension(url):
    match = _EXTENSION_RE.search(url.split("?", 1)[0])
    return match.group(0) if match else ".seg"


def _decrypt(data, key, sequence):
    iv = key["iv"] or f"{sequence:032x}"
    result = subprocess.run(
        [
            _OPENSSL_COMMAND, "enc", "-d", "-aes-128-cbc",
            "-K", key["material"].hex(), "-iv", iv.rjust(32, "0"),
        ],
        input=data, capture_output=True, timeout=_TIMEOUT,
    )
    if result.returncode != 0:
        raise HlsFailed("Encrypted HLS segment could not be decrypted")
    return result.stdout


def _valid_ts(data):
    return (
        len(data) >= 188
        and len(data) % 188 == 0
        and all(data[offset] == 0x47 for offset in range(0, len(data), 188))
    )


class _Track:
    def __init__(self, name, url, directory):
        self.name = name
        self.url = url
        self.directory = directory
        self.downloaded = {}
        self.last_seq = -1
        self.endlist = False
        self.interval = _POLL_SECONDS
        self._keys = {}

    def _key_material(self, uri):
        if uri not in self._keys:
            data = _fetch_bytes(uri, _MAX_KEY_BYTES)
            if len(data) != 16:
                raise HlsFailed("Invalid HLS decryption key")
            self._keys[uri] = data
        return self._keys[uri]

    def _download(self, segment):
        extension = _segment_extension(segment["url"])
        for attempt in range(_ATTEMPTS):
            data = _fetch_bytes(segment["url"], _MAX_SEGMENT_BYTES)
            key = segment.get("key")
            if key:
                material = dict(key, material=self._key_material(key["uri"]))
                data = _decrypt(data, material, segment["seq"])
            if not data:
                raise HlsFailed("Empty HLS segment")
            if extension != ".ts" and not data.startswith(b"\x47"):
                break
            if _valid_ts(data):
                break
            if attempt + 1 >= _ATTEMPTS:
                raise HlsFailed("Corrupt HLS segment")
            time.sleep(_RETRY_DELAY * (attempt + 1))
        path = self.directory / f"{self.name}-{segment['seq']}{extension}"
        path.write_bytes(data)
        self.downloaded[segment["seq"]] = path

    def fetch(self, initial=False):
        text, base = _fetch_text(self.url)
        manifest = _parse_media(text, base)
        segments = manifest["segments"]
        if initial:
            start = max(0, len(segments) - _LIVE_SEGMENTS)
            self.last_seq = segments[start]["seq"] - 1 if segments else -1
        for segment in segments:
            if segment["seq"] <= self.last_seq:
                continue
            self._download(segment)
            self.last_seq = segment["seq"]
        self.endlist = manifest["endlist"]
        self.interval = max(1.0, min(5.0, manifest["target"]))
        return len(segments)


def _concat_path(path):
    return "'" + str(path).replace("'", "'\\''") + "'"


class HlsCollector:
    """Download HLS segments, then remux them with FFmpeg concat demuxer."""

    def __init__(self, output, url, recording):
        self._output = Path(output).resolve()
        self._url = url
        self._recording = recording
        self._directory = self._output.parent / (self._output.name + ".segments")
        self._abort = threading.Event()
        self._finish = threading.Event()
        self._result = None
        self._thread = None
        self._process = None

    def start(self):
        self._directory.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def finish(self):
        self._finish.set()

    def abort(self):
        self._abort.set()
        if self._process is not None and self._process.poll() is None:
            self._process.kill()

    def poll(self):
        return self._result

    def _run(self):
        try:
            video, audio = self._collect()
            if self._abort.is_set():
                self._result = 1
                return
            self._mux(video, audio)
            self._result = 0
        except HlsUnsupported as error:
            _LOG.info("HLS collector fallback: %s", error)
            self._result = HLS_FALLBACK
        except Exception as error:
            if not self._abort.is_set():
                _LOG.warning("HLS capture failed: %s", error)
            self._result = 1
        finally:
            shutil.rmtree(self._directory, ignore_errors=True)
            self._output.with_name(self._output.name + ".mux").unlink(missing_ok=True)

    def _collect(self):
        text, base = _fetch_text(self._url)
        parsed = _parse_master(text, base)
        if parsed is None:
            video_url, audio_url = self._url, None
        else:
            video_url, audio_url = parsed
        video = _Track("v", video_url, self._directory)
        audio = _Track("a", audio_url, self._directory) if audio_url else None
        video.fetch(initial=True)
        if audio is not None:
            audio.fetch(initial=True)
        deadline = float(self._recording.get("end") or 0)
        while not self._abort.is_set() and not self._finish.is_set():
            if deadline and time.time() >= deadline:
                break
            if video.endlist and (audio is None or audio.endlist):
                break
            if self._finish.wait(_POLL_SECONDS):
                break
            if self._abort.is_set():
                break
            if deadline and time.time() >= deadline:
                break
            video.fetch()
            if audio is not None:
                audio.fetch()
        if not video.downloaded:
            raise HlsFailed("HLS playlist contained no recording segments")
        return video, audio

    def _write_list(self, name, segments):
        listing = self._directory / name
        listing.write_text(
            "".join(f"file {_concat_path(path)}\n" for _seq, path in segments),
            encoding="utf-8",
        )
        return listing

    def _mux(self, video, audio):
        ordered_video = sorted(video.downloaded.items())
        first = ordered_video[0][1]
        info = probe_once(first)
        has_audio = any(
            stream.get("codec_type") == "audio" for stream in info.get("streams", [])
        )
        command = [
            FFMPEG_COMMAND, "-hide_banner", "-loglevel", "warning", "-nostdin", "-y",
            "-protocol_whitelist", "file", "-fflags", "+discardcorrupt+genpts",
            "-f", "concat", "-safe", "0",
            "-i", str(self._write_list("video.txt", ordered_video)),
        ]
        if not has_audio:
            if audio is None or not audio.downloaded:
                raise HlsFailed("HLS stream has no audio track")
            command.extend([
                "-fflags", "+discardcorrupt+genpts",
                "-f", "concat", "-safe", "0",
                "-i", str(self._write_list("audio.txt", sorted(audio.downloaded.items()))),
                "-map", "0:v:0", "-map", "1:a:0",
            ])
        else:
            command.extend(["-map", "0:v:0", "-map", "0:a:0?"])
        temporary = self._output.with_name(self._output.name + ".mux")
        temporary.unlink(missing_ok=True)
        log = self._directory / "mux.log"
        command.extend(["-c", "copy", "-f", "matroska", str(temporary)])
        with log.open("wb") as error_log:
            self._process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=error_log,
            )
            while self._process.poll() is None:
                if self._abort.is_set():
                    self._process.kill()
                    break
                time.sleep(0.05)
            code = self._process.wait()
            self._process = None
        if code != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
            tail = log.read_text(errors="replace").strip()[-300:] if log.exists() else ""
            raise HlsFailed(f"HLS remux failed ({code}): {tail}")
        temporary.replace(self._output)

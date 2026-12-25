"""Local artwork storage: video frames and fallback SVGs."""

import hashlib
import html
import logging
import math
import random
import subprocess
import tempfile
from pathlib import Path

from .domain import FFMPEG_COMMAND
from .probe_driver import media_duration, probe_once
from .safe_http import FetchError, fetch_image

_LOG = logging.getLogger(__name__)
_FRAME_TIMEOUT = 20
_LOGO_TIMEOUT = 3
_LOGO_CONVERT_TIMEOUT = 10
_POSTER_WIDTH = 600
_POSTER_HEIGHT = 900
_POSTER_QUALITY = 75
_LOGO_WIDTH = 320
_LOGO_HEIGHT = 180
_LOGO_QUALITY = 80
_POSTER_FILTER = (
    "crop=w='min(iw,ih*2/3)':h='min(ih,iw*3/2)':x='(iw-ow)/2':y='(ih-oh)/2',"
    f"scale={_POSTER_WIDTH}:{_POSTER_HEIGHT}:flags=lanczos"
)
_LOGO_FILTER = (
    f"scale=w='min({_LOGO_WIDTH},iw)':h='min({_LOGO_HEIGHT},ih)':"
    "force_original_aspect_ratio=decrease:flags=lanczos"
)
_WEBP_ARGS = ["-frames:v", "1", "-c:v", "libwebp", "-quality", str(_POSTER_QUALITY)]
_LOGO_WEBP_ARGS = ["-frames:v", "1", "-c:v", "libwebp", "-quality", str(_LOGO_QUALITY)]

_PALETTE = (
    ("#123b3a", "#0b1f24"), ("#33234a", "#131124"), ("#4a2b25", "#1c1215"),
    ("#263a4f", "#0d1824"), ("#3f3a1f", "#17150c"), ("#2d4132", "#0f1914"),
)


def _digest(value):
    return hashlib.sha1(str(value).encode("utf-8")).hexdigest()[:16]


def _midpoint(duration):
    try:
        value = float(duration)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return value / 2


def _initial(title):
    for char in str(title or "").strip():
        if char.isalnum():
            return char.upper()
    return "T"


class Artwork:
    """Writes and resolves only managed, local artwork files."""

    def __init__(self, directory):
        self._root = Path(directory).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def resolve(self, relative):
        if not relative or not isinstance(relative, str):
            return None
        candidate = self._root / relative
        if Path(relative).is_absolute():
            return None
        current = self._root
        for part in Path(relative).parts:
            current = current / part
            if current.is_symlink():
                return None
        path = candidate.resolve()
        if self._root not in path.parents or not path.is_file():
            return None
        return path

    def _write(self, path, data):
        with tempfile.NamedTemporaryFile(dir=self._root, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(data)
                stream.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)

    def fallback_poster(self, media_id, title):
        folder = self._root / "posters"
        folder.mkdir(exist_ok=True)
        name = f"fallback-{_digest(media_id)}.svg"
        path = folder / name
        if not path.exists():
            depth = int(_digest(media_id)[:4], 16) % len(_PALETTE)
            top, bottom = _PALETTE[depth]
            safe_title = html.escape(str(title or "Untitled"))
            initial = html.escape(_initial(title))
            words = " ".join(str(title or "Untitled").split())[:46]
            words = html.escape(words)
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="600" '
                'viewBox="0 0 400 600" role="img" aria-label="Tivu placeholder poster">'
                f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
                f'<stop offset="0" stop-color="{top}"/><stop offset="1" stop-color="{bottom}"/>'
                '</linearGradient></defs>'
                '<rect width="400" height="600" fill="url(#g)"/>'
                '<circle cx="330" cy="90" r="120" fill="#ffffff" opacity="0.05"/>'
                '<circle cx="60" cy="520" r="150" fill="#ffffff" opacity="0.04"/>'
                f'<text x="36" y="150" font-family="system-ui,sans-serif" font-size="92" '
                f'font-weight="700" fill="#ffffff" opacity="0.22">{initial}</text>'
                f'<text x="36" y="520" font-family="system-ui,sans-serif" font-size="22" '
                f'font-weight="600" fill="#f2f5f4">{words}</text>'
                f'<text x="36" y="554" font-family="system-ui,sans-serif" font-size="13" '
                f'letter-spacing="2" fill="#ffffff" opacity="0.55">TIVU</text>'
                f'<title>{safe_title}</title></svg>'
            )
            self._write(path, svg.encode())
        return f"posters/{name}"

    def channel_logo(self, channel_id, name):
        """Return the deterministic local placeholder logo for a channel."""
        folder = self._root / "logos"
        folder.mkdir(exist_ok=True)
        name_file = f"channel-{_digest(channel_id)}.svg"
        path = folder / name_file
        if not path.exists():
            label = html.escape(_initial(name))
            short = html.escape(" ".join(str(name or "").split())[:28])
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="192" height="108" '
                'viewBox="0 0 192 108" role="img" aria-label="Channel logo">'
                '<rect width="192" height="108" rx="12" fill="#1d2a2c"/>'
                '<rect x="1" y="1" width="190" height="106" rx="11" fill="none" '
                'stroke="#2c8f88" stroke-opacity="0.45"/>'
                '<text x="20" y="58" font-family="system-ui,sans-serif" font-size="34" '
                f'font-weight="700" fill="#7fd8cf">{label}</text>'
                '<text x="20" y="86" font-family="system-ui,sans-serif" font-size="12" '
                f'fill="#dce8e6">{short}</text></svg>'
            )
            self._write(path, svg.encode())
        return f"logos/{name_file}"

    def _convert(self, source, target, video_filter, codec_args, timeout):
        """Run FFmpeg on an image through a temporary file and replace target."""
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=target.parent, suffix=target.suffix, delete=False,
            ) as stream:
                temporary = Path(stream.name)
            command = [
                FFMPEG_COMMAND, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-i", str(source), "-vf", video_filter, *codec_args, str(temporary),
            ]
            result = subprocess.run(
                command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=timeout, check=False,
            )
            if result.returncode != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
                temporary.unlink(missing_ok=True)
                return False
            temporary.replace(target)
            return True
        except (OSError, subprocess.SubprocessError):
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            return False

    def fetch_logo(self, source):
        """Fetch and normalize a remote channel logo; None on failure."""
        folder = self._root / "logos"
        folder.mkdir(exist_ok=True)
        name = f"channel-{_digest(source)}.webp"
        path = folder / name
        if path.is_file() and not path.is_symlink():
            return f"logos/{name}"
        try:
            data, extension = fetch_image(source, timeout=_LOGO_TIMEOUT)
        except FetchError:
            return None
        input_path = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=folder, suffix=extension, delete=False,
            ) as stream:
                stream.write(data)
                input_path = Path(stream.name)
            if not self._convert(
                input_path, path, _LOGO_FILTER, _LOGO_WEBP_ARGS, _LOGO_CONVERT_TIMEOUT,
            ):
                return None
            return f"logos/{name}"
        finally:
            if input_path is not None:
                input_path.unlink(missing_ok=True)

    def _extract_poster(self, video_path, name, seek):
        folder = self._root / "posters"
        folder.mkdir(exist_ok=True)
        path = folder / name
        temporary = folder / (name + ".tmp.webp")
        command = [
            FFMPEG_COMMAND, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-ss", f"{seek:.3f}", "-i", str(video_path),
            "-vf", _POSTER_FILTER, *_WEBP_ARGS, str(temporary),
        ]
        try:
            result = subprocess.run(
                command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=_FRAME_TIMEOUT, check=False,
            )
            if result.returncode != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
                temporary.unlink(missing_ok=True)
                return None
            temporary.replace(path)
            return f"posters/{name}"
        except (OSError, subprocess.SubprocessError):
            temporary.unlink(missing_ok=True)
            return None

    def frame(self, video_path, key, duration=None):
        folder = self._root / "posters"
        folder.mkdir(exist_ok=True)
        name = f"frame-{_digest(key)}.webp"
        if (folder / name).exists():
            return f"posters/{name}"
        seek = _midpoint(duration)
        if seek is None:
            try:
                seek = _midpoint(media_duration(probe_once(video_path))) or 0.0
            except Exception:
                seek = 0.0
        return self._extract_poster(video_path, name, seek)

    def random_frame(self, video_path, key, duration=None):
        try:
            total = float(duration)
        except (TypeError, ValueError):
            total = 0.0
        if total <= 0:
            try:
                total = float(media_duration(probe_once(video_path)) or 0)
            except Exception:
                total = 0.0
        if total <= 0:
            return None
        seek = random.uniform(total * 0.10, total * 0.90)
        name = f"frame-{_digest(key)}.webp"
        return self._extract_poster(video_path, name, seek)

    def cleanup_orphans(self, referenced):
        """Remove managed artwork not referenced by media or channels."""
        keep = {str(item) for item in referenced if item}
        removed = 0
        for sub in ("posters", "logos"):
            folder = self._root / sub
            if not folder.is_dir():
                continue
            for path in folder.iterdir():
                relative = f"{sub}/{path.name}"
                if relative in keep or not path.is_file() or path.is_symlink():
                    continue
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    _LOG.warning("Could not remove orphan artwork %s", relative)
        return removed


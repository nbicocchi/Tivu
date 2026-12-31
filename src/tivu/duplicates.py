"""Aligned comparison of frame-hash sequences and duplicate selection."""

from dataclasses import dataclass
from itertools import combinations

from .phash import parse_hash

DEFAULT_THRESHOLD = 6
MAX_BAND_THRESHOLD = 7
_BAND_SHIFTS = (0, 9, 18, 27, 36, 45, 54)
_BAND_MASKS = (0x1FF, 0x1FF, 0x1FF, 0x1FF, 0x1FF, 0x1FF, 0x3FF)
_RARE_MAX_VIDEOS = 5
_RARE_MIN_SHARED = 5
_ALIGN_MAX_GAP_SECONDS = 30
_ALIGN_MIN_BLOCK_SECONDS = 600
_ALIGN_MIN_MATCHES = 60
_ALIGN_MIN_UNIQUE = 20
_ALIGN_JITTER = 1


@dataclass
class VideoHashes:
    media_id: str
    title: str
    file_name: str
    hashes: tuple
    bands: list
    times: tuple
    sequence: tuple

    @classmethod
    def build(cls, media_id, title, file_name, frames):
        ordered = sorted(frames, key=lambda row: int(row["timestamp_s"]))
        times = tuple(int(row["timestamp_s"]) for row in ordered)
        sequence = tuple(parse_hash(row["phash"]) for row in ordered)
        hashes = tuple(sorted(set(sequence)))
        bands = [dict() for _ in _BAND_SHIFTS]
        for value in hashes:
            for band, (shift, mask) in enumerate(zip(_BAND_SHIFTS, _BAND_MASKS)):
                bands[band].setdefault((value >> shift) & mask, []).append(value)
        return cls(
            media_id=media_id,
            title=title,
            file_name=file_name,
            hashes=hashes,
            bands=bands,
            times=times,
            sequence=sequence,
        )


def _candidates(video, value, threshold):
    if threshold > MAX_BAND_THRESHOLD:
        return video.hashes
    values = []
    for band, (shift, mask) in enumerate(zip(_BAND_SHIFTS, _BAND_MASKS)):
        values.extend(video.bands[band].get((value >> shift) & mask, ()))
    return values


def _rare_candidates(videos):
    # Map each hash to the videos containing it; common hashes carry no signal.
    occurrences = {}
    for video_index, video in enumerate(videos):
        for value in video.hashes:
            occurrences.setdefault(value, []).append(video_index)

    rare = [
        indices for indices in occurrences.values()
        if 2 <= len(indices) <= _RARE_MAX_VIDEOS
    ]

    # Count shared rare hashes per pair, then keep pairs above the threshold.
    pair_counts = {}
    for indices in rare:
        for left, right in combinations(indices, 2):
            key = (left, right)
            pair_counts[key] = pair_counts.get(key, 0) + 1

    return [
        pair for pair, count in pair_counts.items()
        if count >= _RARE_MIN_SHARED
    ]


def _matching_values(video, value, threshold):
    seen = set()
    matched = []
    for other in _candidates(video, value, threshold):
        if other in seen:
            continue
        seen.add(other)
        if (value ^ other).bit_count() <= threshold:
            matched.append(other)
    return matched


def _delta_times(first, second, threshold):
    second_times = {}
    for timestamp, value in zip(second.times, second.sequence):
        second_times.setdefault(value, []).append(timestamp)

    matched_by_value = {}
    delta_times = {}
    for timestamp, value in zip(first.times, first.sequence):
        matched = matched_by_value.get(value)
        if matched is None:
            matched = _matching_values(second, value, threshold)
            matched_by_value[value] = matched
        for other in matched:
            for other_time in second_times.get(other, ()):
                delta = other_time - timestamp
                delta_times.setdefault(delta, []).append(timestamp)
    return delta_times


def _segments(times):
    start = 0
    for index in range(1, len(times)):
        if times[index] - times[index - 1] - 1 > _ALIGN_MAX_GAP_SECONDS:
            yield start, index - 1
            start = index
    yield start, len(times) - 1


def align_pair(first, second, threshold=DEFAULT_THRESHOLD):
    if not first.sequence or not second.sequence:
        return 0, 0

    # Each delta groups matches sharing the same local temporal offset.
    delta_times = _delta_times(first, second, threshold)
    hash_at_time = dict(zip(first.times, first.sequence))
    best = None
    best_key = None
    for delta in delta_times:
        # Allow one-second jitter around the candidate block offset.
        times = sorted({
            timestamp
            for near in range(delta - _ALIGN_JITTER, delta + _ALIGN_JITTER + 1)
            for timestamp in delta_times.get(near, ())
        })
        for first_index, last_index in _segments(times):
            matched = last_index - first_index + 1
            if matched < _ALIGN_MIN_MATCHES:
                continue

            # Static images can produce long runs of the same hash.
            unique = len({
                hash_at_time[timestamp]
                for timestamp in times[first_index:last_index + 1]
            })
            if unique < _ALIGN_MIN_UNIQUE:
                continue

            start = times[first_index]
            end = times[last_index]
            span = end - start + 1
            key = (matched, -span, -abs(delta), -start)
            if best_key is None or key > best_key:
                best_key = key
                best = (matched, start, end, delta)
    if best is None:
        return 0, 0

    _matched, start, end, delta = best
    span = end - start + 1
    if span < _ALIGN_MIN_BLOCK_SECONDS:
        return 0, 0
    return span, delta


def _sort_results(results):
    results.sort(key=lambda row: (
        -row[2],
        abs(row[3]),
        row[0].title.casefold(),
        row[1].title.casefold(),
        row[0].file_name,
        row[1].file_name,
    ))
    return results


def compare_all(videos, threshold=DEFAULT_THRESHOLD):
    if len(videos) < 2:
        return []

    candidates = _rare_candidates(videos)
    results = []
    for left, right in candidates:
        first, second = videos[left], videos[right]
        block, offset = align_pair(first, second, threshold)
        if block:
            results.append((first, second, block, offset))
    return _sort_results(results)


def choose_delete(first, second):
    first_favorite = bool(first.get("favorite"))
    second_favorite = bool(second.get("favorite"))
    if first_favorite and second_favorite:
        return None
    if first_favorite:
        return second
    if second_favorite:
        return first

    resolution_first = _resolution(first)
    resolution_second = _resolution(second)
    if resolution_first is None or resolution_second is None:
        return None
    if resolution_first != resolution_second:
        return second if resolution_first > resolution_second else first

    duration_first = float(first.get("duration") or 0)
    duration_second = float(second.get("duration") or 0)
    if duration_first != duration_second:
        return second if duration_first > duration_second else first

    size_first = int(first.get("size") or 0)
    size_second = int(second.get("size") or 0)
    if size_first != size_second:
        return second if size_first > size_second else first

    first_id = str(first["id"])
    second_id = str(second["id"])
    if first_id == second_id:
        return None
    return second if first_id < second_id else first


def _resolution(item):
    width = item.get("width")
    height = item.get("height")
    if not width or not height:
        return None
    return int(width) * int(height)

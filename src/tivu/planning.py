"""AI queue reconciliation policy, independent of SQL."""

from .domain import SECONDS_PER_MINUTE

_AI_SHIFT_TOLERANCE = 15 * SECONDS_PER_MINUTE


def schedule_ai(store, programmes, padding, now):
    with store.ai_queue() as queue:
        _reconcile(queue, programmes, padding, now)


def _reconcile(queue, programmes, padding, now):
    # Retain active/manual recordings and reconcile only eligible future picks.
    for programme in programmes:
        start, end = programme["start"], programme["end"]

        if start <= now or end is None or end <= start:
            continue

        title, channel = programme["title"], programme["channel"]
        window = (start - _AI_SHIFT_TOLERANCE, start + _AI_SHIFT_TOLERANCE)

        if queue.excluded(title, channel, window):
            continue

        if not queue.channel_enabled(channel):
            continue

        if queue.covered(programme):
            continue

        # If pre-roll elapsed, wait for the still-future programme start.
        capture_start = start - padding["start"]

        if capture_start <= now:
            capture_start = start

        queue.save(programme, capture_start, end + padding["end"], now)

"""Serve a disposable, populated Tivu for browser.cjs."""

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from tivu.configuration import load_config
from tivu.recorder import Recorder
from tivu.storage import Store
from tivu.webserver import make_server


def main():
    with tempfile.TemporaryDirectory() as directory:
        os.environ["XDG_DATA_HOME"] = directory
        config = load_config()
        store = Store(config["storage"]["database"])
        now = time.time()
        store.save_channels([
            {
                "id": "test.it", "name": "Fixture TV", "country": "IT",
                "streams": ["https://example.com/fixture.ts"],
            },
            {
                "id": "test.fr", "name": "Télé Fixture", "country": "FR",
                "streams": ["https://example.com/fixture-fr.ts"],
            },
            {
                "id": "test.de", "name": "Off Air", "country": "DE",
                "streams": ["https://example.com/fixture-de.ts"], "state": "disabled",
            },
        ], now)
        store.replace_programmes([
            {
                "id": f"p-{index}", "title": f"Programme {index}", "channel_id": "test.it",
                "start": now + 3600 + index * 1200, "end": now + 4800 + index * 1200,
                "categories": ["Documentary"],
            }
            for index in range(30)
        ], now)
        recorder = Recorder(config, store)
        store.create_job({
            "id": "recording-fixture", "title": "Live fixture", "channel_id": "test.it",
            "channel_name": "Fixture TV", "stream_url": "https://example.com/fixture.ts",
            "start": now - 30, "end": now + 600,
            "broadcast_start": now - 30, "broadcast_end": now + 600,
            "stage": "recording", "created": now, "updated": now,
        })
        recordings = Path(config["storage"]["recordings_directory"])
        sample = Path(directory) / "sample.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=15",
            "-t", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(sample),
        ], check=True, timeout=15)
        for index in range(8):
            name = f"fixture-{index}.mp4"
            shutil.copyfile(sample, recordings / name)
            store.insert_media({
                "id": f"m-{index}", "origin_job_id": name, "relative_path": name,
                "title": f"Sea Stories {index}", "recorded_at": now - index, "added_at": now - index,
                "duration": 3, "release_year": 2020, "genres": ["Documentary"],
                "series_key": "epg:sea", "series_title": "Sea Stories", "season": 1, "episode": index + 1,
            })
        with make_server({"hosts": ["127.0.0.1"], "port": 17864}, recorder) as server:
            server.serve_forever()


if __name__ == "__main__":
    main()

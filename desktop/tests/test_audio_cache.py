"""Songs on disk before they are needed: the audio cache."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from muzika import audio_cache  # noqa: E402


def _writer(calls, delay=0.0, fail_first=0):
    def download(video_id, folder):
        calls.append(video_id)
        time.sleep(delay)
        if sum(1 for c in calls if c == video_id) <= fail_first:
            raise RuntimeError("HTTP Error 403: Forbidden")
        (folder / f"{video_id}.webm").write_bytes(b"x" * 1000)
    return download


def _wait(cond, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end and not cond():
        time.sleep(0.01)
    return cond()


def test_a_song_inside_a_mix_is_its_mixs_file_and_only_youtube_is_kept():
    assert audio_cache.source_of({"id": "H05hKwh7sfY#t=351", "duration": 180}) == "H05hKwh7sfY"
    assert audio_cache.source_of({"id": "7RIK7iDSrHc"}) == "7RIK7iDSrHc"
    assert audio_cache.source_of({"id": "abc", "source": "local"}) is None
    assert audio_cache.source_of({"id": "7RIK7iDSrHc", "source": "soundcloud"}) is None
    assert audio_cache.source_of(None) is None


def test_two_asking_for_one_song_share_one_download(tmp_path):
    calls = []
    cache = audio_cache.AudioCache(tmp_path, downloader=_writer(calls, delay=0.3))
    got = []
    threads = [threading.Thread(target=lambda: got.append(cache.fetch("7RIK7iDSrHc"))) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls == ["7RIK7iDSrHc"] and len(got) == 3 and all(p.exists() for p in got)
    assert cache.fetch("7RIK7iDSrHc") == got[0] and calls == ["7RIK7iDSrHc"]   # from disk now


def test_a_refused_download_is_tried_again(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_cache.time, "sleep", lambda _s: None)
    calls = []
    cache = audio_cache.AudioCache(tmp_path, downloader=_writer(calls, fail_first=2))
    assert cache.fetch("7RIK7iDSrHc").exists() and len(calls) == 3


def test_an_unfinished_download_is_not_a_song(tmp_path):
    (tmp_path / "7RIK7iDSrHc.webm.part").write_bytes(b"x")
    cache = audio_cache.AudioCache(tmp_path, downloader=_writer([]))
    assert not cache.has("7RIK7iDSrHc")


def test_the_wished_for_songs_are_downloaded_in_order_and_a_new_wish_replaces_the_old(tmp_path):
    calls = []
    cache = audio_cache.AudioCache(tmp_path, downloader=_writer(calls, delay=0.2))
    cache.want(["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"])
    assert _wait(lambda: len(calls) >= 1)
    cache.want(["ddddddddddd", "aaaaaaaaaaa"])           # skipped ahead: b and c no longer matter
    assert _wait(lambda: cache.has("ddddddddddd") and cache.has("aaaaaaaaaaa"))
    time.sleep(0.5)
    assert calls == ["aaaaaaaaaaa", "ddddddddddd"]


def test_the_oldest_files_go_first_but_never_one_wanted_now(tmp_path):
    cache = audio_cache.AudioCache(tmp_path, limit_bytes=2500, downloader=_writer([]))
    for n, vid in enumerate(["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "ddddddddddd"]):
        (tmp_path / f"{vid}.webm").write_bytes(b"x" * 1000)
        os.utime(tmp_path / f"{vid}.webm", (1000 + n, 1000 + n))
    cache._wanted = ["aaaaaaaaaaa"]
    cache.trim()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["aaaaaaaaaaa.webm", "ddddddddddd.webm"]

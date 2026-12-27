"""Recognising a song: one request to Shazam, and what happens when it is busy."""

import array
import threading
import types

import pytest

from muzika import recognise
from muzika.db import Store

HIT = {"title": "Swingle Jingle", "artist": "Lionel Hampton", "thumb": None,
       "offset": 61.5, "service": recognise.SHAZAM}
AUDD_HIT = dict(HIT, offset=None, service=recognise.AUDD)


@pytest.fixture
def services(monkeypatch):
    """What each service answers, in order, and who was asked."""
    asked, answers = [], {"shazam": [], "audd": []}

    def ask(name):
        def call(*_args):
            asked.append(name)
            answer = answers[name].pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return call
    monkeypatch.setattr(recognise, "shazam", ask("shazam"))
    monkeypatch.setattr(recognise, "audd", ask("audd"))
    monkeypatch.setattr(recognise, "RETRY_AFTER_S", 0.01)
    return types.SimpleNamespace(asked=asked, answers=answers)


def test_shazam_answers_and_nobody_else_is_asked(services):
    services.answers["shazam"] = [HIT]
    assert recognise.identify(b"", "key") == HIT
    assert services.asked == ["shazam"]


def test_unknown_to_shazam_is_an_answer_not_a_reason_to_ask_audd(services):
    services.answers["shazam"] = [None]
    assert recognise.identify(b"", "key") is None
    assert services.asked == ["shazam"]


def test_busy_with_a_key_goes_to_audd_at_once(services):
    services.answers.update(shazam=[recognise.Busy()], audd=[AUDD_HIT])
    waited = []
    assert recognise.identify(b"", "key", on_waiting=lambda: waited.append(1)) == AUDD_HIT
    assert services.asked == ["shazam", "audd"] and not waited


def test_busy_without_a_key_asks_shazam_once_more(services):
    services.answers["shazam"] = [recognise.Busy(), HIT]
    waited = []
    assert recognise.identify(b"", "", on_waiting=lambda: waited.append(1)) == HIT
    assert services.asked == ["shazam", "shazam"] and waited == [1]


def test_busy_twice_says_so_and_stops(services):
    services.answers["shazam"] = [recognise.Busy(), recognise.Busy()]
    with pytest.raises(recognise.Busy):
        recognise.identify(b"")
    assert services.asked == ["shazam", "shazam"]


def test_closing_the_dialog_stops_the_second_request(services):
    services.answers["shazam"] = [recognise.Busy()]
    cancelled = threading.Event()
    assert recognise.identify(b"", "", cancelled, cancelled.set) is None
    assert services.asked == ["shazam"]


LOUD = array.array("h", [900, -900]).tobytes()


def _listen(services, key="", loud=LOUD, **kwargs):
    """What was recorded when each question was asked, in seconds."""
    lengths = []

    def heard(seconds):
        lengths.append(seconds)
        return loud * (seconds * recognise.RATE // 2)
    return lengths, lambda: recognise.listen(heard, key, **kwargs)


def test_a_song_named_early_ends_the_listening(services):
    services.answers["shazam"] = [HIT]
    lengths, run = _listen(services)
    assert run() == HIT
    assert lengths == [3] and services.asked == ["shazam"]


def test_not_named_early_listens_on_and_asks_three_times_at_most(services):
    services.answers["shazam"] = [None, None, None]
    full = []
    lengths, run = _listen(services, "key", on_full=full.append)
    assert run() is None
    assert lengths == [3, 6, 12] and services.asked == ["shazam"] * 3
    assert len(full[0]) == 12 * recognise.RATE * 2


def test_busy_early_leaves_shazam_alone_until_the_end(services):
    services.answers.update(shazam=[recognise.Busy()], audd=[AUDD_HIT])
    lengths, run = _listen(services, "key")
    assert run() == AUDD_HIT
    assert lengths == [3, 12] and services.asked == ["shazam", "audd"]
    services.asked.clear()
    services.answers["shazam"] = [recognise.Busy(), HIT]
    assert _listen(services)[1]() == HIT
    assert services.asked == ["shazam", "shazam"]


def test_silence_asks_nobody(services):
    with pytest.raises(recognise.Silent):
        _listen(services, "key", loud=bytes(4))[1]()
    assert services.asked == []


def test_cancelled_while_listening(services):
    assert recognise.listen(lambda _s: None) is None
    assert services.asked == []


def test_offline_is_not_busy(services):
    services.answers["shazam"] = [recognise.Offline()]
    with pytest.raises(recognise.Offline):
        recognise.identify(b"", "key")
    assert services.asked == ["shazam"]


def test_without_the_fingerprint_library_a_key_still_works(services):
    services.answers.update(shazam=[recognise.NotInstalled()], audd=[AUDD_HIT])
    assert recognise.identify(b"", "key") == AUDD_HIT


def _answers(monkeypatch, status, body):
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return types.SimpleNamespace(status_code=status, json=lambda: body)
    monkeypatch.setattr(recognise, "_signature", lambda pcm: ("data:sig", 192000))
    monkeypatch.setattr(recognise.requests, "post", post)
    return calls


def test_a_429_is_busy_after_exactly_one_request(monkeypatch):
    calls = _answers(monkeypatch, 429, {})
    with pytest.raises(recognise.Busy):
        recognise.shazam(b"")
    assert len(calls) == 1


def test_shazam_is_sent_the_fingerprint_and_no_sound(monkeypatch):
    calls = _answers(monkeypatch, 200, {
        "matches": [{"offset": 61.5}],
        "track": {"title": "Swingle Jingle", "subtitle": "Lionel Hampton"}})
    assert recognise.shazam(b"") == HIT
    assert calls[0][1]["json"]["signature"]["uri"] == "data:sig"
    assert "files" not in calls[0][1]


def test_no_track_is_no_match():
    assert recognise.parse_shazam({"matches": []}) is None
    assert recognise.parse_audd({"status": "success", "result": None}) is None


def test_audd_answers_and_refusals():
    found = recognise.parse_audd({"status": "success", "result": {
        "artist": "Lionel Hampton", "title": "Swingle Jingle", "timecode": "01:13"}})
    assert found == AUDD_HIT
    for code, words in ((900, "does not accept"), (901, "used up"), (19, "odd")):
        with pytest.raises(recognise.AuddError, match=words):
            recognise.parse_audd({"status": "error",
                                  "error": {"error_code": code, "error_message": "odd"}})


def test_silence_is_noticed_before_anyone_is_asked():
    assert recognise.peak(bytes(3200)) == 0
    assert recognise.peak(array.array("h", [0, -900, 40]).tobytes()) == 900


def test_play_from_here_only_when_it_can_be_trusted():
    track = {"title": "Swingle Jingle", "duration": 180}
    assert recognise.spot(HIT, track, 15) == 76.5
    assert recognise.spot(HIT, dict(track, title="Swingle Jingle (Live)"), 15) is None
    assert recognise.spot(HIT, dict(track, duration=80), 15) is None        # as good as over
    assert recognise.spot(AUDD_HIT, track, 15) is None
    feat = dict(HIT, title="Swingle Jingle (feat. Someone)")
    assert recognise.spot(feat, track, 15) == 76.5


def test_background_naming_waits_for_the_user():
    recognise.user_waiting.set()
    threading.Timer(0.3, recognise.user_waiting.clear).start()
    recognise.give_way(5)
    assert not recognise.user_waiting.is_set()


def test_a_refusal_pauses_naming_at_once(monkeypatch):
    from muzika import split_detect
    asked = []

    def busy(_pcm):
        asked.append(1)
        raise recognise.Busy("429")
    monkeypatch.setattr(split_detect, "clip", lambda *a, **k: b"")
    monkeypatch.setattr(recognise, "shazam", busy)
    songs = [{"title": "Part 1", "artist": "", "start": 0, "end": 200_000}]
    with pytest.raises(split_detect.ShazamBusy):
        split_detect.name_with_shazam("x.webm", songs)
    assert asked == [1]


def test_recognised_songs_are_kept_newest_first(tmp_path):
    store = Store(tmp_path / "m.db")
    a, b = ({"id": i, "title": i, "subtitle": "x", "duration": 10} for i in "ab")
    for track in (a, b, a):
        store.record_recognised(track)
    assert [t["id"] for t in store.recognised()] == ["a", "b"]
    store.clear_recognised()
    assert store.recognised() == []


def test_the_key_file_is_private(tmp_path, monkeypatch):
    from muzika import sync
    monkeypatch.setattr(sync, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(sync, "CONFIG_FILE", tmp_path / "config.json")
    sync.put("audd_key", "secret")
    assert (tmp_path / "config.json").stat().st_mode & 0o077 == 0

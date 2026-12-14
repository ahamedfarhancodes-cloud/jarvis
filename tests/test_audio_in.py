"""
Tests for the recording logic in audio_in.py. Run with:  pytest

No microphone needed: FakeStream pretends to be the mic and hands out
audio we made up (quiet random noise, with a loud tone standing in for a voice).
"""

import queue
from contextlib import contextmanager

import numpy as np
import pytest

from jarvis import audio_in

RATE = audio_in.SAMPLE_RATE


def noise(seconds, level=0.02):
    """Random background hiss."""
    rng = np.random.default_rng(0)
    return (rng.standard_normal(int(seconds * RATE)) * level).astype(np.float32)


def tone(seconds, level=0.3):
    """A 1000 Hz beep: inside the speech band, so it counts like a voice."""
    t = np.arange(int(seconds * RATE)) / RATE
    return (np.sin(2 * np.pi * 1000 * t) * level).astype(np.float32)


class FakeStream:
    """Acts like audio_in.Listener but reads from a prepared array."""

    def __init__(self, audio):
        self.audio = audio
        self.pos = 0

    def read(self, n, timeout=2.0):
        block = self.audio[self.pos:self.pos + n]
        self.pos += n
        if len(block) < n:                       # ran out: pad with silence
            block = np.concatenate([block, np.zeros(n - len(block), np.float32)])
        return block


@pytest.fixture
def fake_mic(monkeypatch):
    """Returns a function that makes record_audio() 'hear' the given audio."""
    monkeypatch.setattr(audio_in, "AFTER_SPEAKING_PAUSE", 0)   # don't skip audio in tests

    def use(audio):
        @contextmanager
        def fake_listen():
            yield FakeStream(audio)
        monkeypatch.setattr(audio_in, "listen", fake_listen)
    return use


def test_speech_level_ignores_low_hum():
    hum = (np.sin(2 * np.pi * 50 * np.arange(1600) / RATE) * 0.5).astype(np.float32)
    assert audio_in.speech_level(hum) < 0.01            # 50 Hz hum: outside the band
    assert audio_in.speech_level(tone(0.1)) > 0.15     # 1 kHz: inside the band


def test_no_speech_returns_empty(fake_mic):
    fake_mic(noise(12))
    assert audio_in.record_audio().size == 0


def test_waits_for_speech_to_start(fake_mic):
    # 0.6 s of room, 5 s of nothing, 2 s "speech", then quiet.
    # The very first code gave up after 5 s; now it waits up to 8 s.
    audio = np.concatenate([noise(5.6), noise(2) + tone(2), noise(5)])
    fake_mic(audio)
    seconds = audio_in.record_audio().size / RATE
    # Everything is kept: ~5.5 s waiting + 2 s speech + 1.2 s silence.
    assert 8.3 <= seconds <= 9.2


def test_talking_during_calibration_is_still_caught(fake_mic):
    # The bug from the live test: the user starts talking straight away, so the
    # first 0.5 s (when we listen to the "room") is actually their voice.
    audio = np.concatenate([noise(2.5) + tone(2.5), noise(6)])
    fake_mic(audio)
    recorded = audio_in.record_audio()
    seconds = recorded.size / RATE
    assert 3.4 <= seconds <= 4.2          # ~2.4 s speech + 1.2 s silence, not empty
    # The start of the speech is kept: the first chunks are loud.
    assert audio_in.speech_level(recorded[:1600]) > 0.15


def test_short_pause_between_words_does_not_stop(fake_mic):
    # "word" - 0.6 s pause - "word": should be ONE recording, not cut at the pause.
    audio = np.concatenate([noise(1.6), noise(1) + tone(1), noise(0.6),
                            noise(1) + tone(1), noise(5)])
    fake_mic(audio)
    seconds = audio_in.record_audio().size / RATE
    assert seconds >= 5.2   # includes both words and the final 1.2 s of quiet


def test_mic_startup_burst_is_not_speech(fake_mic, monkeypatch):
    # The bug from the live test: right after the mic opens, a fading burst
    # (0.015 -> 0.004) was counted as speech, starting the silence timer early.
    # With the 0.5 s pause done with the mic open, the burst is thrown away.
    monkeypatch.setattr(audio_in, "AFTER_SPEAKING_PAUSE", 0.5)
    burst = np.concatenate([noise(0.1, level=x) for x in (0.05, 0.03, 0.015, 0.008, 0.004)])
    fake_mic(np.concatenate([burst, noise(10, level=0.001)]))
    assert audio_in.record_audio().size == 0   # nobody spoke


def test_listener_glues_frames_into_any_size():
    # The mic delivers 1280-sample frames; record_audio() wants 1600 at a time.
    listener = audio_in.Listener()
    for i in range(3):
        listener.queue.put(np.full(1280, i, dtype=np.float32))
    first = listener.read(1600)
    second = listener.read(1600)
    assert len(first) == len(second) == 1600
    assert first[0] == 0 and first[-1] == 1      # crossed from frame 0 into frame 1
    assert second[-1] == 2


def test_listener_times_out_when_no_audio():
    with pytest.raises(queue.Empty):
        audio_in.Listener().read(1600, timeout=0.05)


def test_chime_is_not_mistaken_for_speech(fake_mic, monkeypatch):
    # The bug from the live test: the chime was still coming out of the
    # speakers when recording began, so it counted as "speech started", and
    # the quiet after it as "finished": recording stopped before you spoke.
    monkeypatch.setattr(audio_in.speech, "play_chime", lambda: None)
    chime = tone(0.6, level=0.5)          # what the mic hears of the chime
    fake_mic(np.concatenate([chime, noise(10, level=0.001)]))
    assert audio_in.record_audio(chime=True).size == 0     # nobody spoke


def test_quick_answer_after_chime_is_kept(fake_mic, monkeypatch):
    # You start talking 0.4 s after the chime starts, while the chime's echo
    # is still ignored. Your first word must still be in the recording.
    monkeypatch.setattr(audio_in.speech, "play_chime", lambda: None)
    audio = np.concatenate([tone(0.4, level=0.5),                 # chime
                            noise(2, level=0.001) + tone(2, level=0.05),   # you talking
                            noise(5, level=0.001)])
    fake_mic(audio)
    recorded = audio_in.record_audio(chime=True)
    # Everything from the chime start is kept: 0.4 s chime + 2 s speech + ~1.2 s quiet.
    assert 3.4 <= recorded.size / RATE <= 4.0



def test_record_command_shows_what_was_heard(monkeypatch, capsys):
    monkeypatch.setattr(audio_in, "record_audio", lambda **kwargs: "audio")
    monkeypatch.setattr(audio_in, "transcribe", lambda audio: "Make it louder.")
    assert audio_in.record_command() == "Make it louder."
    assert "You: Make it louder." in capsys.readouterr().out

    monkeypatch.setattr(audio_in, "transcribe", lambda audio: "")
    audio_in.record_command()
    assert "You: (nothing heard)" in capsys.readouterr().out

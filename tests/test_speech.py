"""Tests for speech.py helpers that don't need speakers or internet. Run with:  pytest"""

from jarvis.speech import split_sentences


def test_splits_on_sentence_endings():
    assert split_sentences("Hello sir. How are you? Great!") == ["Hello sir.", "How are you?", "Great!"]


def test_drops_pieces_without_words():
    # "..." alone can't be spoken; the voice engines would raise an error on it.
    assert split_sentences("Done. ...") == ["Done."]


def test_empty_text():
    assert split_sentences("   ") == []


# ---------- speak() reports how many sentences were played ----------

def test_speak_counts_sentences_played(monkeypatch):
    from jarvis import speech
    monkeypatch.setattr(speech, "_make_edge_mp3", lambda sentence, path: path.write_bytes(b""))
    results = iter([True, True, False])        # the 3rd sentence is cut off by "hey jarvis"

    def fake_play(path):
        finished = next(results)
        if not finished:
            speech.stop_speaking()
        return finished
    monkeypatch.setattr(speech, "_play_file", fake_play)
    assert speech.speak("One. Two. Three. Four.") == 2
    assert speech.speak("") == 0


# ---------- the HUD's voice meter ----------

def test_level_rises_fast_and_falls_slowly():
    from jarvis.speech import smooth_level
    up = smooth_level(0.0, 0.25)          # loud block: 0.25 RMS -> target 1.0
    assert 0.4 < up <= 1.0
    down = smooth_level(up, 0.0)          # silence: falls back only a little
    assert up * 0.8 < down < up
    assert smooth_level(0.0, 5.0) <= 1.0  # never above 1


def test_player_stops_at_once_when_told(monkeypatch):
    import numpy as np
    import sounddevice as sd
    from jarvis import speech
    speech._stop_flag.clear()             # an earlier test may have left it set
    player = speech._Player(np.ones((1000, 2), dtype=np.float32) * 0.1)
    out = np.zeros((100, 2), dtype=np.float32)
    player.callback(out, 100, None, None)
    assert player.position == 100 and out[0, 0] > 0
    speech.stop_speaking()
    try:
        player.callback(out, 100, None, None)
        raise AssertionError("expected CallbackStop")
    except sd.CallbackStop:
        pass
    assert not out.any()                  # silence, not the next block
    speech._stop_flag.clear()


def test_player_pads_the_last_block_with_silence():
    import numpy as np
    import sounddevice as sd
    from jarvis import speech
    speech._stop_flag.clear()
    player = speech._Player(np.ones((50, 2), dtype=np.float32))
    out = np.full((100, 2), 9, dtype=np.float32)
    try:
        player.callback(out, 100, None, None)
        raise AssertionError("expected CallbackStop")
    except sd.CallbackStop:
        pass
    assert out[:50].all() and not out[50:].any()

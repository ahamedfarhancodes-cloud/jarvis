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
    monkeypatch.setattr(speech, "_init_mixer", lambda: None)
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

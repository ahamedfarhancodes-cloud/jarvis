"""Tests for speech.py helpers that don't need speakers or internet. Run with:  pytest"""

from jarvis.speech import split_sentences


def test_splits_on_sentence_endings():
    assert split_sentences("Hello sir. How are you? Great!") == ["Hello sir.", "How are you?", "Great!"]


def test_drops_pieces_without_words():
    # "..." alone can't be spoken; the voice engines would raise an error on it.
    assert split_sentences("Done. ...") == ["Done."]


def test_empty_text():
    assert split_sentences("   ") == []

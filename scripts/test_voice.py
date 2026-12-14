"""
test_voice.py - try the voice and microphone by hand.

Run from the project root (with the venv active):
    python scripts/test_voice.py            # normal
    python scripts/test_voice.py --debug    # also print mic levels every 0.1 s

Jarvis says "Say something", records you, repeats what it heard,
and prints how long transcription took.
"""

import argparse
import sys
import time
from pathlib import Path

# Let this script find the "jarvis" package in the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis import audio_in, speech  # noqa: E402  (import after the path fix)


def main() -> None:
    # argparse reads options typed after the script name, like --debug.
    parser = argparse.ArgumentParser(description="Test Jarvis's voice and microphone.")
    parser.add_argument("--debug", action="store_true",
                        help="print noise floor, thresholds and live mic level every 0.1 s")
    args = parser.parse_args()

    print("Loading speech model (the first run downloads it)...")
    start = time.perf_counter()
    audio_in.load_model()
    print(f"Model loaded in {time.perf_counter() - start:.1f} s")

    speech.speak("Say something.")
    print("Listening... (start within 8 s; stop talking for about a second to finish)")

    audio = audio_in.record_audio(debug=args.debug)
    if audio.size == 0:
        print("No speech detected. Try --debug to see the mic levels.")
        speech.speak("Sorry, I didn't hear anything.")
        return
    print(f"Recorded {audio.size / audio_in.SAMPLE_RATE:.1f} s of audio")

    start = time.perf_counter()
    text = audio_in.transcribe(audio)
    took = time.perf_counter() - start

    print(f"Heard: {text!r}")
    print(f"Transcription took {took:.2f} s")

    if text:
        speech.speak(f"You said: {text}")
    else:
        speech.speak("Sorry, I didn't catch that.")


if __name__ == "__main__":
    try:
        main()
    finally:
        audio_in.stop_microphone()   # record_audio() opened the shared mic; close it

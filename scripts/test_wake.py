"""
test_wake.py - see how the wake word model scores your voice, live.

Run from the project root (with the venv active):
    python scripts/test_wake.py            # runs for 30 s
    python scripts/test_wake.py 60         # runs for 60 s

Every 0.5 s it prints the highest "hey jarvis" score in that half second
(0 = definitely not, 1 = definitely yes) and how loud the mic was.
Jarvis triggers when the score reaches wake_threshold in config.yaml.
"""

import sys
import time
import warnings
from pathlib import Path

# Let this script find the "jarvis" package in the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from openwakeword.model import Model  # noqa: E402

from jarvis import audio_in  # noqa: E402
from jarvis.config import load_config  # noqa: E402


def main() -> None:
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 30
    threshold = load_config()["wake_threshold"]
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=".*CUDAExecutionProvider.*")
        model = Model(wakeword_model_paths=[str(audio_in._ensure_wake_model())])

    print(f"Say 'hey jarvis' a few times. Threshold is {threshold}. Running for {seconds:.0f} s.")
    frames_per_line = 6                      # 6 x 80 ms = about 0.5 s per line
    end = time.monotonic() + seconds
    best_overall = 0.0
    with audio_in.listen() as mic:
        while time.monotonic() < end:
            best, loudest = 0.0, 0.0
            for _ in range(frames_per_line):
                frame = mic.read(audio_in.MIC_FRAME)
                pcm = np.clip(frame * 32767, -32768, 32767).astype(np.int16)
                best = max(best, max(model.predict(pcm).values()))
                loudest = max(loudest, float(np.sqrt(np.mean(frame ** 2))))
            best_overall = max(best_overall, best)
            bar = "#" * int(best * 40)       # a little bar chart of the score
            mark = "  <-- WAKE" if best >= threshold else ""
            print(f"score {best:.3f} |{bar:<40}| mic level {loudest:.3f}{mark}")
    print(f"Highest score: {best_overall:.3f} (threshold {threshold})")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    finally:
        audio_in.stop_microphone()

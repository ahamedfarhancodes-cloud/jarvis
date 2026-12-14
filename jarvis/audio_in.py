"""
audio_in.py - listens to the microphone and turns speech into text.

    load_model()                 load faster-whisper ONCE at start-up (takes a few seconds)
    record_audio(debug=False)    record until you stop talking -> numpy array
    transcribe(audio)            numpy array -> text
    record_command(debug=False)  record_audio() + transcribe() in one call

The wake word ("hey jarvis") will be added here in a later step.

How recording decides when you've started and finished talking:
  1. Wait until Jarvis has stopped speaking, so its own voice isn't heard.
     Then open the mic and throw away the first 0.5 s: that covers any echo,
     and the mic's own start-up burst, which fades over about half a second.
  2. Read the mic in 0.1 s chunks and remember how loud each one was.
  3. The "noise floor" is the quietest 10% of everything heard so far.
     It's recalculated every chunk, so if you start talking straight away
     (before Jarvis has heard the quiet room), it corrects itself as soon
     as you pause.
  4. Speech has STARTED once 0.2 s in a row is clearly louder than the
     noise floor. Give up if that hasn't happened within 8 s.
  5. After speech has started, 1.2 s of quiet means you've finished.
  6. Never record more than 15 s of speech.

All audio from the moment the mic opened is kept and sent to Whisper, so no
words are lost. Extra silence costs almost nothing: Whisper always works on a
30 s window, and its silence filter (vad_filter) skips the quiet parts.

"Loudness" here only counts the speech frequencies (300-3400 Hz).
Laptop mics pick up a lot of low hum (fans, electrical noise) and high hiss;
ignoring those frequencies makes your voice stand out much more clearly.
"""

import os
import time

import numpy as np
import sounddevice as sd
from faster_whisper import WhisperModel

from jarvis import speech
from jarvis.config import load_config
from jarvis.logger import get_logger

log = get_logger(__name__)

SAMPLE_RATE = 16_000        # 16,000 samples per second: what Whisper expects
BLOCK_SECONDS = 0.1         # we read the mic in 0.1 s chunks
BLOCK_SIZE = int(SAMPLE_RATE * BLOCK_SECONDS)   # = 1600 samples per chunk

AFTER_SPEAKING_PAUSE = 0.5  # mic audio thrown away after Jarvis talks (echo + mic start-up burst)
NOISE_SECONDS = 0.5         # listen at least this long before judging anything
NOISE_PERCENTILE = 10       # noise floor = the quietest 10% of chunks heard so far
START_TIMEOUT = 8.0         # give up if speech hasn't started within this long
START_BLOCKS = 2            # speech must be loud for 2 chunks (0.2 s) in a row to count
SILENCE_SECONDS = 1.2       # this much quiet AFTER speech started = finished
MAX_SPEECH_SECONDS = 15.0   # never record more than this much speech

# Thresholds are "noise floor times something". Two different ones on purpose
# (called hysteresis): it takes a clearly loud sound to START, but only a return
# to near the noise floor to count as quiet. Otherwise the short dips between
# words would look like silence.
START_FACTOR = 1.8          # start = 1.8x the noise floor (about +5 dB)
QUIET_FACTOR = 1.3          # quiet = below 1.3x the noise floor
MIN_LEVEL = 0.005           # thresholds never go below this (very quiet rooms)

SPEECH_LOW_HZ = 300         # the frequency range we measure loudness in
SPEECH_HIGH_HZ = 3400

# Which FFT bins (frequency slots) fall inside the speech band. Worked out once.
_freqs = np.fft.rfftfreq(BLOCK_SIZE, d=1 / SAMPLE_RATE)
_SPEECH_BINS = (_freqs >= SPEECH_LOW_HZ) & (_freqs <= SPEECH_HIGH_HZ)

# The Whisper model is stored here after load_model(); None means "not loaded yet".
_model = None
# Words Whisper should expect, read from config.yaml in load_model().
_prompt = None


def load_model() -> None:
    """Load faster-whisper. Call once at start-up; later calls do nothing."""
    global _model, _prompt
    if _model is not None:
        return
    cfg = load_config()
    name = cfg["whisper_model"]
    _prompt = cfg["whisper_prompt"] or None   # empty string in config -> no hint
    # os.cpu_count() works on Ubuntu and Windows. "or 1" covers the rare case
    # where Python can't tell (it returns None).
    threads = os.cpu_count() or 1
    log.info("loading whisper model %s with %d CPU threads", name, threads)
    # device="cpu" + compute_type="int8": runs on any laptop, no graphics card needed.
    # cpu_threads: use every core, so transcription finishes sooner.
    # The first run downloads the model (~140 MB for base.en) and caches it.
    _model = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=threads)
    _warm_up()
    log.info("whisper model loaded and warmed up")


def _warm_up() -> None:
    """
    Run two throwaway transcriptions of 1 s of silence, so your first real
    command isn't slow. The first transcription is always slower because
    libraries set up memory and load extra pieces the first time they're used.

    Two calls, because each warms a different part:
      - vad_filter=True loads the silence-detector model. On pure silence it
        then skips Whisper itself, so...
      - vad_filter=False makes Whisper actually run on the audio.
    Whatever text comes out (Whisper sometimes "hears" words in silence) is ignored.
    """
    silence = np.zeros(SAMPLE_RATE, dtype=np.float32)
    for use_vad in (True, False):
        segments, _info = _model.transcribe(silence, language="en", vad_filter=use_vad,
                                            beam_size=1, initial_prompt=_prompt)
        list(segments)  # the work only happens when we read the results


def speech_level(block: np.ndarray) -> float:
    """
    How loud this chunk is, counting only speech frequencies (300-3400 Hz).

    The FFT splits the chunk into its frequencies (like the bars on a music
    equaliser). We keep only the speech-band bars and turn their energy back
    into an RMS loudness, on the same 0..1 scale as the audio itself.
    """
    spectrum = np.fft.rfft(block)
    energy = np.sum(np.abs(spectrum[_SPEECH_BINS]) ** 2)
    # The factor 2 and the division by the length come from Parseval's theorem:
    # they make this equal to the RMS of the band-limited signal.
    return float(np.sqrt(2 * energy) / len(block))


def _wait_until_jarvis_is_quiet() -> None:
    """Don't listen while Jarvis is talking, or we'd hear its voice as speech."""
    while speech.is_speaking():
        time.sleep(0.05)


def _read_block(stream) -> np.ndarray:
    """Read one 0.1 s chunk from the mic as a 1-D array."""
    block, _overflowed = stream.read(BLOCK_SIZE)
    return block[:, 0]  # shape (1600, 1) -> (1600,)


def _noise_floor(levels: list[float]) -> float:
    """
    The background noise level: the quietest 10% of the chunks heard so far.
    Using a low percentile (not the average) means talking doesn't push it up,
    as long as there's been at least a little quiet.
    """
    return float(np.percentile(levels, NOISE_PERCENTILE))


def _find_speech_start(levels: list[float], threshold: float):
    """
    Return the index of the first chunk where START_BLOCKS chunks in a row are
    above the threshold, or None if that hasn't happened.
    We search ALL chunks each time, because the threshold can drop: speech that
    happened before the noise floor was known still counts.
    """
    in_a_row = 0
    for i, level in enumerate(levels):
        if level > threshold:
            in_a_row += 1
            if in_a_row >= START_BLOCKS:
                return i - START_BLOCKS + 1
        else:
            in_a_row = 0
    return None


def _quiet_seconds_at_end(levels: list[float], threshold: float) -> float:
    """How long it's been quiet, counting back from the newest chunk."""
    count = 0
    for level in reversed(levels):
        if level >= threshold:
            break
        count += 1
    return count * BLOCK_SECONDS


def record_audio(debug: bool = False) -> np.ndarray:
    """
    Record one spoken command from the default microphone.
    Returns a 1-D float32 numpy array at 16 kHz, or an empty array if
    nobody started talking within START_TIMEOUT seconds.
    With debug=True, prints the level, noise floor and thresholds every 0.1 s.
    """
    _wait_until_jarvis_is_quiet()

    chunks = []    # the audio itself
    levels = []    # how loud each chunk was (speech band only)

    # channels=1 (mono), float32 samples between -1.0 and 1.0.
    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                        blocksize=BLOCK_SIZE) as stream:
        # Throw away the first AFTER_SPEAKING_PAUSE seconds. We do the pause HERE,
        # with the mic already open, rather than sleeping before opening it:
        # that way the mic's start-up burst happens during the pause and is
        # thrown away too, instead of being mistaken for you talking.
        # (Always at least one chunk, since the very first is often a click.)
        for _ in range(max(1, round(AFTER_SPEAKING_PAUSE / BLOCK_SECONDS))):
            _read_block(stream)

        while True:
            block = _read_block(stream)
            chunks.append(block)
            levels.append(speech_level(block))
            elapsed = len(levels) * BLOCK_SECONDS

            if elapsed < NOISE_SECONDS:
                if debug:
                    print(f"[debug] t={elapsed:4.1f}s  level {levels[-1]:.4f}  (listening to the room)")
                continue

            # Recalculate everything from the full history each chunk.
            noise_floor = _noise_floor(levels)
            start_threshold = max(noise_floor * START_FACTOR, MIN_LEVEL)
            quiet_threshold = max(noise_floor * QUIET_FACTOR, MIN_LEVEL)
            start_index = _find_speech_start(levels, start_threshold)
            quiet = _quiet_seconds_at_end(levels, quiet_threshold)

            if debug:
                state = "waiting" if start_index is None else f"speech, quiet for {quiet:.1f}s"
                loud = "  LOUD" if levels[-1] > start_threshold else ""
                print(f"[debug] t={elapsed:4.1f}s  level {levels[-1]:.4f}  floor {noise_floor:.4f}  "
                      f"start>{start_threshold:.4f}  quiet<{quiet_threshold:.4f}  {state}{loud}")

            if start_index is None:
                # Speech hasn't started yet.
                if elapsed >= NOISE_SECONDS + START_TIMEOUT:
                    log.info("no speech started within %.0f s (noise floor %.4f)",
                             START_TIMEOUT, noise_floor)
                    if debug:
                        print("[debug] no speech started, giving up")
                    return np.zeros(0, dtype=np.float32)
                continue

            # Speech has started. The quiet stretch at the end always comes after
            # the start (the start chunks were loud), so this is "silence after speech".
            if quiet >= SILENCE_SECONDS:
                break
            if elapsed - start_index * BLOCK_SECONDS >= MAX_SPEECH_SECONDS:
                log.info("hit the %.0f s limit", MAX_SPEECH_SECONDS)
                break

    log.info("recorded %.1f s (noise floor %.4f)", len(chunks) * BLOCK_SECONDS, noise_floor)
    return np.concatenate(chunks)


def transcribe(audio: np.ndarray) -> str:
    """Turn recorded audio into text with faster-whisper."""
    if audio.size == 0:
        return ""
    load_model()  # does nothing if already loaded
    # vad_filter=True cuts out silent parts first: faster, and stops Whisper
    # "hallucinating" words like "Thank you." from pure silence.
    # beam_size=1: Whisper keeps only its single best guess at each step instead
    # of comparing 5 (the default). Much faster, and nearly as accurate for
    # short commands.
    # initial_prompt: text Whisper treats as "what was said just before", so it
    # expects these words and spells them our way ("Farhan", not "for Han").
    segments, _info = _model.transcribe(audio, language="en", vad_filter=True,
                                        beam_size=1, initial_prompt=_prompt)
    # 'segments' is a generator: the real work happens as we loop over it.
    text = " ".join(seg.text.strip() for seg in segments)
    return text.strip()


def record_command(debug: bool = False) -> str:
    """Record one command and return it as text. Returns "" on silence or error."""
    try:
        audio = record_audio(debug=debug)
        start = time.perf_counter()
        text = transcribe(audio)
        log.info("heard %r (%.2f s to transcribe)", text, time.perf_counter() - start)
        return text
    except Exception:
        # Never crash. The caller sees "" and can say "Sorry sir, I didn't catch that."
        log.exception("record_command failed")
        return ""

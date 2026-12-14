"""
audio_in.py - the microphone, the wake word, and speech to text.

    start_microphone()        open the ONE mic stream used by the whole program
    stop_microphone()         close it (on exit)
    start_wake_word(on_wake)  listen for "hey jarvis" in a background thread
    stop_wake_word()
    wake_event                a threading.Event that is set when "hey jarvis" is heard
    load_model()              load faster-whisper ONCE at start-up (takes a few seconds)
    record_audio()            record until you stop talking -> numpy array
    transcribe(audio)         numpy array -> text
    record_command()          record_audio() + transcribe() in one call

How the single microphone is shared:
  sounddevice calls _on_audio() every 80 ms with a new frame of audio.
  _on_audio() puts a copy of that frame into the queue of every current
  "listener". The wake-word thread is always a listener; record_audio()
  becomes one only while it records. Each has its OWN queue, so neither can
  steal audio from the other, and there is only ever one stream open.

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
import queue
import threading
import time
import warnings
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import requests
import sounddevice as sd
from faster_whisper import WhisperModel
from openwakeword.model import Model as WakeWordModel

from jarvis import speech
from jarvis.config import load_config
from jarvis.logger import get_logger

log = get_logger(__name__)

SAMPLE_RATE = 16_000        # 16,000 samples per second: what Whisper expects
BLOCK_SECONDS = 0.1         # we read the mic in 0.1 s chunks
BLOCK_SIZE = int(SAMPLE_RATE * BLOCK_SECONDS)   # = 1600 samples per chunk

MIC_FRAME = 1280            # samples per mic frame (80 ms): the size openwakeword wants

AFTER_SPEAKING_PAUSE = 0.5  # mic audio thrown away after Jarvis talks (echo + mic start-up burst)
CHIME_IGNORE_SECONDS = 0.8  # after the chime starts, don't use this much audio to detect
                            # speech: we measured the chime reaching the mic until ~0.6 s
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


# ---------- the one shared microphone ----------

_stream = None                   # the sounddevice stream, or None when closed
_listener_queues = []            # one queue per current listener
_listeners_lock = threading.Lock()   # _on_audio runs in another thread: guard the list


def _on_audio(indata, frames, time_info, status) -> None:
    """
    Called by sounddevice in its own thread every 80 ms with new mic audio.
    Must be quick: it only copies the frame into each listener's queue.
    """
    if status:
        log.debug("mic status: %s", status)   # e.g. "input overflow" if we fell behind
    frame = indata[:, 0].copy()   # shape (1280, 1) -> (1280,). copy(): indata gets reused
    with _listeners_lock:
        for q in _listener_queues:
            q.put(frame)


def start_microphone() -> None:
    """Open the mic stream. Safe to call more than once: it only opens one."""
    global _stream
    if _stream is not None:
        return
    # channels=1 (mono), float32 samples between -1.0 and 1.0.
    _stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                             blocksize=MIC_FRAME, callback=_on_audio)
    _stream.start()
    log.info("microphone opened")


def stop_microphone() -> None:
    """Close the mic stream (on exit)."""
    global _stream
    if _stream is None:
        return
    _stream.stop()
    _stream.close()
    _stream = None
    log.info("microphone closed")


class Listener:
    """
    One reader's copy of the mic audio.
    The mic delivers 1280-sample frames; read(n) glues frames together and
    hands back exactly n samples, keeping any leftover for the next read.
    """

    def __init__(self):
        self.queue = queue.Queue()
        self._leftover = np.zeros(0, dtype=np.float32)

    def read(self, n: int, timeout: float = 2.0) -> np.ndarray:
        """Return the next n samples. Raises queue.Empty if no audio arrives within timeout."""
        while len(self._leftover) < n:
            frame = self.queue.get(timeout=timeout)
            self._leftover = np.concatenate([self._leftover, frame])
        out = self._leftover[:n]
        self._leftover = self._leftover[n:]
        return out


@contextmanager
def listen():
    """
    Use as:  with listen() as mic:  samples = mic.read(1600)
    Opens the mic if needed, and always unsubscribes at the end, even after an error.
    """
    start_microphone()
    listener = Listener()
    with _listeners_lock:
        _listener_queues.append(listener.queue)
    try:
        yield listener
    finally:
        with _listeners_lock:
            _listener_queues.remove(listener.queue)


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


def record_audio(debug: bool = False, chime: bool = False) -> np.ndarray:
    """
    Record one spoken command from the shared microphone.
    Returns a 1-D float32 numpy array at 16 kHz, or an empty array if
    nobody started talking within START_TIMEOUT seconds.
    chime=True: play the "I'm listening" chime first (main.py does this after
    the wake word).
    With debug=True, prints the level, noise floor and thresholds every 0.1 s.
    """
    _wait_until_jarvis_is_quiet()

    chunks = []    # the audio itself
    levels = []    # how loud each chunk was (speech band only)

    with listen() as mic:
        if chime:
            # Start listening BEFORE the chime, then ignore the chime (and its
            # echo) when deciding whether you've started talking. That audio
            # is still KEPT for Whisper, so if you answer quickly, your first
            # word isn't lost. Whisper ignores a plain musical tone.
            speech.play_chime()
            for _ in range(round(CHIME_IGNORE_SECONDS / BLOCK_SECONDS)):
                chunks.append(mic.read(BLOCK_SIZE))
        else:
            # After Jarvis *talks*, throw the first AFTER_SPEAKING_PAUSE away
            # completely: an echo of Jarvis's own words could get transcribed.
            # We do this pause with the mic open: if the mic has only just
            # opened, its start-up burst happens now and is thrown away too.
            # (Always at least one chunk, since the very first is often a click.)
            for _ in range(max(1, round(AFTER_SPEAKING_PAUSE / BLOCK_SECONDS))):
                mic.read(BLOCK_SIZE)

        while True:
            block = mic.read(BLOCK_SIZE)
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


# True when the last record_command() heard only Jarvis's own voice, so
# main.py can stay quiet instead of saying "I didn't catch that".
last_was_own_voice = False


def record_command(debug: bool = False, chime: bool = False) -> str:
    """Record one command and return it as text. Returns "" on silence or error."""
    global last_was_own_voice
    last_was_own_voice = False
    try:
        audio = record_audio(debug=debug, chime=chime)
        start = time.perf_counter()
        text = transcribe(audio)
        log.info("You: %r (%.2f s to transcribe)", text, time.perf_counter() - start)
        if speech.is_own_voice(text):
            # The microphone heard the speakers, not you. Treat it as silence,
            # so Jarvis never answers (or confirms!) its own words.
            log.warning("ignored my own voice: %r", text)
            last_was_own_voice = True
            print(f"(ignored: that was my own voice: {text})")
            return ""
        # Shown in the terminal too, so you can see exactly what Whisper heard.
        print(f"You: {text}" if text else "You: (nothing heard)")
        return text
    except Exception:
        # Never crash. The caller sees "" and can say "Sorry sir, I didn't catch that."
        log.exception("record_command failed")
        return ""


# ---------- wake word: "hey jarvis" ----------

WAKE_COOLDOWN = 2.0   # after a trigger, ignore further triggers for this long
# openwakeword 0.4.0 doesn't ship the hey_jarvis model, so we download it once
# from the openWakeWord project's GitHub release.
WAKE_MODEL_URL = ("https://github.com/dscripka/openWakeWord/releases/download/"
                  "v0.5.1/hey_jarvis_v0.1.onnx")
WAKE_MODEL_PATH = Path.home() / "Jarvis" / "models" / "hey_jarvis_v0.1.onnx"

wake_event = threading.Event()   # set when "hey jarvis" is heard; main.py clears it
_wake_stop = threading.Event()   # set by stop_wake_word() to end the thread
_wake_thread = None


def _ensure_wake_model() -> Path:
    """Download the hey_jarvis model the first time; afterwards just return its path."""
    if WAKE_MODEL_PATH.exists():
        return WAKE_MODEL_PATH
    log.info("downloading wake word model to %s", WAKE_MODEL_PATH)
    WAKE_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    response = requests.get(WAKE_MODEL_URL, timeout=60)
    response.raise_for_status()   # turn "404 not found" etc. into an exception
    # Write to a temporary name first, then rename: if the download is cut off,
    # we never leave a half-written file that looks like a real model.
    partial = WAKE_MODEL_PATH.with_suffix(".part")
    partial.write_bytes(response.content)
    partial.replace(WAKE_MODEL_PATH)
    return WAKE_MODEL_PATH


def start_wake_word(on_wake=None) -> None:
    """
    Start listening for "hey jarvis" in a background thread.
    on_wake: optional function to call (in that thread) each time it's heard,
    right after wake_event is set. main.py uses it to stop Jarvis mid-sentence.
    """
    global _wake_thread
    if _wake_thread is not None:
        return
    path = _ensure_wake_model()
    # openwakeword 0.4.0 always runs ONNX models (via onnxruntime).
    # It asks onnxruntime for a graphics card first and warns when there isn't one; hide that.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=".*CUDAExecutionProvider.*")
        model = WakeWordModel(wakeword_model_paths=[str(path)])
    threshold = load_config()["wake_threshold"]

    _wake_stop.clear()
    _wake_thread = threading.Thread(target=_wake_loop, args=(model, threshold, on_wake),
                                    daemon=True, name="wake-word")
    _wake_thread.start()
    log.info("wake word listening (threshold %.2f)", threshold)


def stop_wake_word() -> None:
    """Stop the wake word thread and wait for it to finish."""
    global _wake_thread
    if _wake_thread is None:
        return
    _wake_stop.set()
    _wake_thread.join(timeout=2)
    _wake_thread = None


def _wake_loop(model, threshold: float, on_wake) -> None:
    """The wake word thread: score every 80 ms frame, fire when it's 'hey jarvis'."""
    last_trigger = -WAKE_COOLDOWN   # so the very first trigger isn't ignored
    with listen() as mic:
        while not _wake_stop.is_set():
            try:
                # Short timeout so we notice _wake_stop quickly even if audio stops.
                frame = mic.read(MIC_FRAME, timeout=0.5)
            except queue.Empty:
                continue
            try:
                # openwakeword wants 16-bit whole numbers, not -1..1 decimals.
                pcm = np.clip(frame * 32767, -32768, 32767).astype(np.int16)
                scores = model.predict(pcm)        # e.g. {"hey_jarvis_v0.1": 0.93}
                score = max(scores.values())
                now = time.monotonic()
                if score >= threshold and now - last_trigger >= WAKE_COOLDOWN:
                    last_trigger = now
                    log.info("wake word heard (score %.2f)", score)
                    wake_event.set()
                    if on_wake is not None:
                        on_wake()
            except Exception:
                # Never let the wake word thread die: log, pause briefly, carry on.
                log.exception("wake word frame failed")
                time.sleep(0.1)

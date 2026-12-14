"""
speech.py - makes Jarvis talk.

    speak(text)       say something; blocks until finished (or stopped). Returns how
                      many sentences were played to the end (reading a document uses it
                      to carry on from the right place after an interruption)
    stop_speaking()   cut Jarvis off at once; safe to call from any thread
    is_speaking()     True while audio is playing
    play_chime()      a short two-note "I'm listening" sound, made with numpy
    is_own_voice(text)  True if a transcript is just Jarvis's own words from the last
                        10 seconds (the microphone picked up the speakers)

How it works (two threads working together):

    generator thread:  sentence 1 -> mp3, sentence 2 -> mp3, ...  --+
                                                                    | queue
    speak() (player):  play mp3 1, play mp3 2, ...  <---------------+

So sentence 1 starts playing while sentence 2 is still being made.
Each sentence becomes an audio file made by edge-tts (online, nice voice).
If edge-tts fails (e.g. no internet) we switch to pyttsx3 (offline, robotic)
for the rest of the text. pyttsx3 also writes a file, so both voices are
played the same way and stop_speaking() works the same for both.

Playing a file: miniaudio decodes the mp3 (or wav) into numbers, and a
sounddevice output stream feeds them to the speakers, one small block at a
time. For each block we also measure how loud it is (RMS) and send that to the
HUD about 30 times a second, so the arc reactor pulses with the voice.
"""

import asyncio
import difflib
import queue
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

import edge_tts
import miniaudio
import numpy as np
import pyttsx3
import sounddevice as sd

from jarvis.config import load_config
from jarvis.hud import hud
from jarvis.logger import get_logger
from jarvis.os_helper import prepare_thread_for_offline_voice

log = get_logger(__name__)

VOICE = load_config()["voice"]
EDGE_TIMEOUT_SECONDS = 10    # give up on edge-tts after this long and use the offline voice
POLL_SECONDS = 0.03          # how often the player checks "should I stop?" (30 ms feels instant)

# An Event is a thread-safe on/off flag. stop_speaking() turns it on.
_stop_flag = threading.Event()
# Only one speak() may run at a time, otherwise two voices would overlap.
_speak_lock = threading.Lock()

# Put on the queue by the generator to say "no more sentences".
_DONE = None

# What Jarvis said recently, to spot the microphone hearing the speakers.
# Each entry: [list of sentences, time it finished]; the time is None while
# it's still being said.
OWN_VOICE_SECONDS = 10
OWN_VOICE_SIMILARITY = 0.8    # 0..1: how alike a transcript and a sentence must be
_recent = []
_recent_lock = threading.Lock()


# ---------- small helpers ----------

CHANNELS = 2              # stereo: the same voice in both speakers
BLOCKS_PER_SECOND = 50    # the speakers ask for audio in 20 ms blocks

# The HUD's voice meter.
LEVEL_SENDS_PER_SECOND = 30
LEVEL_GAIN = 4.0          # speech RMS is about 0.03-0.25, so x4 spreads it over 0..1
LEVEL_RISE = 0.5          # smoothing: jump up quickly when the voice gets louder...
LEVEL_FALL = 0.15         # ...and fall back slowly, so the pulse doesn't flicker


def _output_rate() -> int:
    """
    The speakers' own sample rate (usually 44100 or 48000). Audio is converted to
    it while decoding, because some sound cards refuse other rates (edge-tts is 24000).
    """
    return int(sd.query_devices(kind="output")["default_samplerate"])


def split_sentences(text: str) -> list[str]:
    """
    Split text into sentences at . ! or ? followed by a space.
    "Hi sir. It is 5 pm!" -> ["Hi sir.", "It is 5 pm!"]
    Pieces with no letters or digits (like "...") are dropped,
    because the voice engines can't say them and would raise an error.
    """
    pieces = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p for p in pieces if re.search(r"[A-Za-z0-9]", p)]


def _make_edge_mp3(sentence: str, path: Path) -> None:
    """Ask edge-tts (Microsoft's online voice) to save the sentence as an mp3."""
    async def _save():
        communicate = edge_tts.Communicate(sentence, VOICE)
        await communicate.save(str(path))

    # edge-tts is written with asyncio; asyncio.run() runs it from normal code.
    # wait_for() puts a time limit on it so a slow network can't freeze Jarvis.
    asyncio.run(asyncio.wait_for(_save(), timeout=EDGE_TIMEOUT_SECONDS))


def _make_offline_wav(engine, sentence: str, path: Path) -> None:
    """Use pyttsx3 (offline voice) to save the sentence as a wav file."""
    engine.save_to_file(sentence, str(path))
    engine.runAndWait()  # actually writes the file


# ---------- the generator thread ----------

def _generate_audio(sentences: list[str], folder: Path, out: queue.Queue,
                    cancel: threading.Event) -> None:
    """
    Runs in a background thread: turns each sentence into an audio file
    and puts the file's path on the queue for the player.
    'cancel' belongs to this one speak() call, so an old reply's thread
    stops even if a new reply has already cleared the global stop flag.
    """
    use_offline = False
    engine = None
    try:
        for i, sentence in enumerate(sentences):
            if cancel.is_set():
                break  # user said stop: no point making more audio

            if not use_offline:
                path = folder / f"{i}.mp3"
                try:
                    _make_edge_mp3(sentence, path)
                except Exception as e:
                    # Most likely no internet. Log it once and stay offline for this reply.
                    log.warning("edge-tts failed (%s), using offline voice", e)
                    use_offline = True

            if use_offline:
                if engine is None:
                    prepare_thread_for_offline_voice()
                    engine = pyttsx3.init()
                path = folder / f"{i}.wav"
                _make_offline_wav(engine, sentence, path)

            out.put(path)
    except Exception:
        log.exception("could not generate speech audio")
    finally:
        out.put(_DONE)  # always tell the player we're finished, even after an error


# ---------- playback ----------

def _decode(path: Path, rate: int) -> np.ndarray:
    """mp3 or wav file -> float samples between -1 and 1, shape (frames, CHANNELS)."""
    decoded = miniaudio.decode_file(str(path), output_format=miniaudio.SampleFormat.FLOAT32,
                                    nchannels=CHANNELS, sample_rate=rate)
    # decoded.samples is one long list: left, right, left, right, ...
    # reshape() pairs them up into rows of [left, right].
    return np.frombuffer(decoded.samples, dtype=np.float32).reshape(-1, CHANNELS)


def smooth_level(previous: float, rms: float) -> float:
    """Next value of the HUD's voice meter (0..1), given this block's loudness."""
    target = min(1.0, rms * LEVEL_GAIN)
    speed = LEVEL_RISE if target > previous else LEVEL_FALL
    return previous + (target - previous) * speed


class _Player:
    """
    Feeds one decoded sentence to the speakers. sounddevice calls callback()
    from its own audio thread whenever the speakers need the next block.
    """

    def __init__(self, samples: np.ndarray):
        self.samples = samples
        self.position = 0              # how many frames have been played so far
        self.level = 0.0               # the smoothed loudness sent to the HUD
        self.last_sent = 0.0
        self.done = threading.Event()  # set by sounddevice when the stream has stopped

    def callback(self, outdata, frames, time_info, status) -> None:
        # Must be quick and must not wait for anything: the speakers are waiting.
        if _stop_flag.is_set():
            outdata.fill(0)
            raise sd.CallbackStop      # stop_speaking(): no more sound
        block = self.samples[self.position:self.position + frames]
        count = len(block)
        outdata[:count] = block
        outdata[count:] = 0            # the last block is usually short: pad with silence
        self.position += count
        self._measure(block)
        if count < frames:
            raise sd.CallbackStop      # that was the end of the sentence

    def _measure(self, block: np.ndarray) -> None:
        """RMS loudness of this block, smoothed, sent to the HUD ~30 times a second."""
        rms = float(np.sqrt(np.mean(np.square(block)))) if len(block) else 0.0
        self.level = smooth_level(self.level, rms)
        now = time.monotonic()
        if now - self.last_sent >= 1 / LEVEL_SENDS_PER_SECOND:
            self.last_sent = now
            hud.set_level(self.level)  # only puts it on a queue: quick


def _play_file(path: Path) -> bool:
    """Play one audio file. Returns False if stop_speaking() cut it off."""
    rate = _output_rate()
    player = _Player(_decode(path, rate))
    stream = sd.OutputStream(samplerate=rate, channels=CHANNELS, dtype="float32",
                             blocksize=rate // BLOCKS_PER_SECOND,
                             callback=player.callback, finished_callback=player.done.set)
    try:
        with stream:   # starts the stream now, and closes it at the end
            while not player.done.wait(POLL_SECONDS):
                if _stop_flag.is_set():
                    # abort() throws away the audio already queued for the speakers,
                    # so the voice stops at once (stop() would play it out first).
                    stream.abort()
                    break
    finally:
        hud.set_level(0)
    return not _stop_flag.is_set() and player.position >= len(player.samples)


def speak(text: str) -> int:
    """
    Say text out loud. Blocks until done or until stop_speaking() is called.
    Returns how many sentences (as split_sentences() splits them) were played to the end.
    """
    sentences = split_sentences(text)
    played = 0
    if not sentences:
        return played

    print(f"Jarvis: {text}")
    said = [sentences, None]
    with _recent_lock:
        _forget_old_speech()
        _recent.append(said)
    with _speak_lock:
        _stop_flag.clear()  # forget any old stop request
        folder = Path(tempfile.mkdtemp(prefix="jarvis_tts_"))
        files: queue.Queue = queue.Queue()
        worker = None
        cancel = threading.Event()
        previous_state = hud.current_state()
        hud.set_state("speaking")
        hud.set_transcript(jarvis=text)
        try:
            worker = threading.Thread(target=_generate_audio,
                                      args=(sentences, folder, files, cancel), daemon=True)
            worker.start()

            while True:
                # Wait for the next file, but wake up regularly to check the stop flag.
                try:
                    path = files.get(timeout=POLL_SECONDS)
                except queue.Empty:
                    if _stop_flag.is_set():
                        break
                    continue
                if path is _DONE or _stop_flag.is_set():
                    break
                if _play_file(path):
                    played += 1
        except Exception:
            # Never crash: log the details. We can't *say* "sorry" here,
            # because talking is exactly the thing that just failed.
            log.exception("speak() failed for text: %r", text)
        finally:
            hud.set_state(previous_state)
            said[1] = time.monotonic()   # finished: remember it for OWN_VOICE_SECONDS more
            cancel.set()  # tell the generator to stop making more audio
            # If we were stopped, the generator may still be busy making a sentence
            # nobody will hear. Don't wait for it: a tiny helper thread waits, then
            # deletes the temp folder, so speak() returns immediately.
            threading.Thread(target=_cleanup_later, args=(worker, folder), daemon=True).start()
    return played


def _cleanup_later(worker, folder: Path) -> None:
    """Wait for the generator thread to finish, then delete the temp audio files."""
    if worker is not None:
        worker.join()
    shutil.rmtree(folder, ignore_errors=True)


def _forget_old_speech() -> None:
    """Drop what finished more than OWN_VOICE_SECONDS ago. Call with _recent_lock held."""
    now = time.monotonic()
    _recent[:] = [r for r in _recent if r[1] is None or now - r[1] <= OWN_VOICE_SECONDS]


def _simplify(text: str) -> str:
    """'Reminder, sir: Build it!' -> 'reminder sir build it' (Whisper's punctuation differs)."""
    return " ".join(re.findall(r"[a-z0-9']+", text.lower()))


def is_own_voice(text: str) -> bool:
    """
    True if text closely matches something Jarvis said in the last 10 seconds
    (or is saying now): one sentence, or the whole reply. A short command the user
    repeats from a longer reply ("volume up" from "Try saying volume up, sir.")
    isn't similar enough to count.
    """
    heard = _simplify(text)
    if not heard:
        return False
    with _recent_lock:
        _forget_old_speech()
        recent = [list(sentences) for sentences, _finished in _recent]
    for sentences in recent:
        for candidate in sentences + [" ".join(sentences)]:
            similarity = difflib.SequenceMatcher(None, heard, _simplify(candidate)).ratio()
            if similarity >= OWN_VOICE_SIMILARITY:
                return True
    return False


def stop_speaking() -> None:
    """Stop talking now. Safe to call from another thread (e.g. the wake word listener)."""
    _stop_flag.set()  # speak() notices within POLL_SECONDS and stops the music


def is_speaking() -> bool:
    """True while Jarvis is in the middle of speak()."""
    return _speak_lock.locked()


# ---------- the "I'm listening" chime ----------

def _make_chime(rate: int) -> np.ndarray:
    """
    Build a two-note chime (880 Hz then 1320 Hz, a rising "ding-ding") from
    sine waves. No sound file needed.
    """
    notes = [(880, 0.09), (1320, 0.12)]   # (frequency in Hz, length in seconds)
    pieces = []
    for hz, seconds in notes:
        t = np.arange(int(rate * seconds)) / rate   # time of each sample
        wave = np.sin(2 * np.pi * hz * t)
        # Fade in and out over 10 ms. A sound that starts or stops suddenly
        # makes an audible "click".
        fade = np.minimum(1.0, np.minimum(t, seconds - t) / 0.01)
        pieces.append(wave * fade)
    wave = np.concatenate(pieces) * 0.3                 # 30% volume: a chime, not an alarm
    stereo = np.column_stack([wave, wave])              # same sound in both speakers
    return stereo.astype(np.float32)


def play_chime() -> None:
    """Play the chime and wait for it to finish (about 0.2 s). Never raises."""
    try:
        rate = _output_rate()
        sd.play(_make_chime(rate), rate)
        sd.wait()
    except Exception:
        log.exception("could not play chime")

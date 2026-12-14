"""
router.py - decides whether a command is a fast local one.

    handle(text) -> the reply to speak, or None if no local command matches
                    (main.py then sends it to Claude with claude_bridge.ask)

How it works:
  1. clean() tidies what Whisper wrote: lower case, no end punctuation, and
     no filler like "Jarvis, can you please ..." at the start or end.
  2. The cleaned text is checked against ROUTES, a list of
     (regular expression, function) pairs, top to bottom. The first pattern
     that matches the WHOLE command runs its function, which makes the reply.
     A function can return None to say "not mine after all" (e.g. "open"
     with an app we don't know), and the search carries on down the list.

Patterns must match the whole command on purpose: "what time is it" is a
local command, but "what time is it in Tokyo" isn't, so it goes to Claude
instead of getting a wrong answer.
"""

import re

from jarvis import claude_bridge
from jarvis.config import load_config
from jarvis.logger import get_logger
from jarvis.skills import (hud_control, location, music, notes, power, reminders, shortcuts,
                           system, time_date, weather, web)

log = get_logger(__name__)

# Removed from the START or END of a command (never from the middle, so a
# note like "take a note: please call mom" keeps its "please").
LEADING_FILLER = ["hey", "hi", "ok", "okay", "jarvis", "please", "can you", "could you",
                  "would you", "will you", "can u", "i want you to", "i'd like you to"]
TRAILING_FILLER = ["please", "jarvis", "for me", "thanks", "thank you", "now"]

CAPABILITIES = ("I can tell the time and weather, open apps and websites, search Google "
                "and YouTube, play music, and control volume, brightness and the screen. "
                "I can also take notes, set timers and reminders, research topics and "
                "build small projects in the background, read you the news, open and read your shortcuts, "
                "and answer anything else with Claude.")


def clean(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"\b([ap])\.m\.", r"\1m", text)              # "5 p.m." -> "5 pm"
    text = re.sub(r"\s+dot\s+(com|org|net|in|io|dev|ai|edu)\b", r".\1", text)  # "github dot com"
    text = re.sub(r"[,!?;\"]", " ", text)                       # commas etc. -> spaces
    text = re.sub(r"\s+", " ", text).strip(" .")                # end full stops; keep "github.com"

    # Strip filler words from both ends until nothing more changes.
    changed = True
    while changed:
        changed = False
        for word in LEADING_FILLER:
            if text == word or text.startswith(word + " "):
                text = text[len(word):].strip(" .")
                changed = True
        for word in TRAILING_FILLER:
            if text == word or text.endswith(" " + word):
                text = text[: len(text) - len(word)].strip(" .")
                changed = True
    return text


# ---------- the routes ----------
# Each entry: (pattern, function). The function receives the regex match
# and the user's title ("sir") and returns the reply.
# Order matters: more specific patterns come before general ones
# (e.g. "play X on youtube" before plain "play").

APP_LIKE = r"(?:the )?(.+?)(?: app| application)?"
PROJECT_WORDS = (r"(?:project|app|application|website|web ?site|web ?app|web ?page|site|script"
                 r"|game|tool|program|bot|api|server|extension|cli|dashboard|page)")
PERCENT = r"(\d{1,3})(?: ?%| percent)?"
# "reminder" as Whisper may write it: "remainder", "remind her", or a plural.
REMINDER = r"(?:reminders?|remainders?|remind her)"
REMINDERS = r"(?:reminders|remainders)"      # only a plural: "clear my reminders"
# "HUD" as Whisper may write it: "hud", "h.u.d", "h u d", "heads up display".
HUD = r"(?:the |my )?(?:hud|h\.? ?u\.? ?d\.?|heads?[ -]?up display)"
DEVICE_WORDS = r"(?:louder|quieter|softer|brighter|dimmer|volume|brightness|mute|unmute)"
# "make it ", "make the screen a bit ", or nothing; then the comparison word.
MAKE_IT = r"(?:make (?:it|the screen|the sound|the volume) )?(?:a (?:bit|little) |much )?"
VOLUME_UP = (r"(?:turn )?(?:the )?(?:volume|sound) up|turn up (?:the )?(?:volume|sound)"
             r"|(?:increase|raise) (?:the )?(?:volume|sound)|turn it up"
             rf"|{MAKE_IT}louder")
VOLUME_DOWN = (r"(?:turn )?(?:the )?(?:volume|sound) down|turn down (?:the )?(?:volume|sound)"
               r"|(?:decrease|lower|reduce) (?:the )?(?:volume|sound)|turn it down"
               rf"|{MAKE_IT}(?:quieter|softer)")

ROUTES = [
    # --- time and date ---
    (r"(?:what(?:'s| is) the time|what time is it|tell me the time|time)(?: now| right now)?",
     lambda m, t: time_date.tell_time(t)),
    (r"(?:what(?:'s| is) (?:the |today's )?date|what date is it|today's date)(?: today)?",
     lambda m, t: time_date.tell_date(t)),
    (r"(?:what day is (?:it|today)|what(?:'s| is) the day|which day is (?:it|today))(?: today)?",
     lambda m, t: time_date.tell_day(t)),

    # --- help ---
    (r"what can you do|what are your (?:skills|features|commands)|help",
     lambda m, t: CAPABILITIES),

    # --- power (cancel first, so "cancel shutdown" isn't read as "shutdown") ---
    (r"(?:cancel|abort|stop) (?:the )?(?:shutdown|shut down|restart|reboot|log ?out|log off|sign out)",
     lambda m, t: power.cancel(t)),
    (r"(?:shut ?down|power off|turn off)(?: the)?(?: computer| pc| laptop| system)?",
     lambda m, t: power.power("shutdown", t)),
    (r"(?:restart|reboot)(?: the)?(?: computer| pc| laptop| system)?",
     lambda m, t: power.power("restart", t)),
    (r"(?:log ?out|log off|sign out)",
     lambda m, t: power.power("logout", t)),
    (r"lock(?: the)?(?: screen| computer| pc| laptop)?",
     lambda m, t: system.lock(t)),

    # --- Claude background research (before "search ..." and "open <app>") ---
    (r"(?:do |start )?(?:some |a )?research (?:on |about |into )?(.+)"
     r"|(?:do |take )?(?:a )?deep dive (?:on|into) (.+)"
     r"|find out everything (?:about|on) (.+)",
     lambda m, t: claude_bridge.research(_first_group(m), t)),
    (r"what are you (?:working on|doing in the background)(?: right now| now)?"
     r"|what(?:'s| is) running in the background|(?:list|show)(?: me)? (?:the )?background jobs",
     lambda m, t: claude_bridge.describe_jobs(t)),
    (r"open (?:my |the )?(?:last|latest|newest|most recent) (?:research )?report",
     lambda m, t: claude_bridge.open_last_report(t)),

    # --- Claude build mode: follow-ups and project control (before "open <app>") ---
    # (Starting a NEW build is near the bottom, so "make a note..." isn't read as a build.)
    (r"(?:cancel|stop|abort|kill) (?:the |my )?build",
     lambda m, t: claude_bridge.cancel_build(t)),
    (r"how(?:'s| is) (?:the |my )?build(?: going| doing)?|(?:what(?:'s| is) the )?build status"
     r"|is (?:the |my )?build (?:done|finished|ready)",
     lambda m, t: claude_bridge.build_status(t)),
    (r"open (?:the |my )?(?:current |active )?project(?: in (?:vs ?code|visual studio code))?",
     lambda m, t: claude_bridge.open_project(t)),
    (r"switch (?:to )?(?:the )?project (?:to )?(.+)|switch to (?:the )?(.+?) project",
     lambda m, t: claude_bridge.switch_project(_first_group(m), t)),
    (r"in the project (.+)",
     lambda m, t: claude_bridge.build_follow_up(m.group(1), t)),
    (r"add .+ to the project",
     lambda m, t: claude_bridge.build_follow_up(m.group(0), t)),
    (r"continue (?:the |my )?project(?: (?:and|with|by) (.+))?",
     lambda m, t: claude_bridge.build_follow_up(m.group(1) or "Continue where you left off.", t)),
    (r"rename (?:the |my |this )?project (?:to|as) (.+)|call (?:the |my |this )?project (.+)"
     r"|rename it (?:to|as) (.+)",
     lambda m, t: claude_bridge.rename_project(_first_group(m), t)),
    (r"undo (?:the |that |my |last )?(?:project )?rename|rename it back|undo (?:the )?name change",
     lambda m, t: claude_bridge.undo_rename(t)),
    (r"delete (?:the |my |this )?(?:current |active )?project",
     lambda m, t: claude_bridge.delete_project(t)),

    # --- the HUD window (before "open <app>", so "open the HUD" isn't an app) ---
    (rf"(?:show|open|bring back|start)(?: me)? {HUD}(?: again)?",
     lambda m, t: hud_control.show(t)),
    (rf"(?:hide|close|minimi[sz]e) {HUD}",
     lambda m, t: hud_control.hide(t)),
    (rf"{HUD} (?:on top|in front|to (?:the )?front)|(?:put|bring|keep) {HUD} (?:on top|in front|to (?:the )?front)",
     lambda m, t: hud_control.on_top(t)),

    # --- websites, search and YouTube (before "open <app>" and plain "play") ---
    (r"(?:open|go to|launch) ([a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|in|io|dev|ai|edu|co))",
     lambda m, t: web.open_site(m.group(1), t)),
    (r"play (.+?) (?:on|from) youtube",
     lambda m, t: web.play_on_youtube(m.group(1), t)),
    (r"search youtube for (.+)|search (?:for )?(.+?) on youtube|youtube search (?:for )?(.+)",
     lambda m, t: web.search_youtube(_first_group(m), t)),
    (r"search google for (.+)|search (?:for )?(.+?) on google|google (?:search )?(?:for )?(.+)|search (?:for )?(.+)",
     lambda m, t: web.search_google(_first_group(m), t)),
    # Your shortcuts (shortcuts.yaml) come before built-in apps. None = not a shortcut.
    (r"open (.+)",
     lambda m, t: shortcuts.open_shortcut(m.group(1), t)),
    (rf"(?:open|launch|start) {APP_LIKE}",
     lambda m, t: web.open_app(m.group(1), t)),

    # --- volume ---
    # "volume up", "turn the volume up", "turn up the volume", "increase the sound",
    # "turn it up", "louder", "make it (a bit) louder". "Turn it up/down" means volume.
    (VOLUME_UP,
     lambda m, t: system.volume_up(t)),
    (VOLUME_DOWN,
     lambda m, t: system.volume_down(t)),
    (rf"(?:set |change |turn (?:up |down )?)?(?:the )?volume (?:to |at )?{PERCENT}",
     lambda m, t: system.volume_set(m.group(1), t)),
    (r"unmute(?: the)?(?: volume| sound| audio)?",
     lambda m, t: system.unmute(t)),
    (r"mute(?: the)?(?: volume| sound| audio)?",
     lambda m, t: system.mute(t)),

    # --- brightness ---
    # "brightness up", "turn up the brightness", "make it brighter", "make the screen dimmer".
    (r"(?:turn |increase |raise )?(?:the )?brightness up|(?:increase|raise|turn up) (?:the )?brightness"
     rf"|{MAKE_IT}brighter",
     lambda m, t: system.brightness_up(t)),
    (r"(?:turn |decrease |lower )?(?:the )?brightness down"
     r"|(?:decrease|lower|reduce|dim|turn down) (?:the )?(?:brightness|screen)"
     rf"|{MAKE_IT}dimmer",
     lambda m, t: system.brightness_down(t)),
    (rf"(?:set |change |turn )?(?:the )?brightness (?:to |at )?{PERCENT}",
     lambda m, t: system.brightness_set(m.group(1), t)),

    # --- music: YouTube by default (music.py); the media keys for pause/next/previous ---
    # "play" or "resume" ALONE is the media key (carry on with what was paused).
    (r"play|resume(?: the)?(?: music| song| video)?|resume playing|unpause(?: the)?(?: music| song)?",
     lambda m, t: system.media("play", t)),
    (r"(?:pause|stop)(?: the| this)?(?: music| song| video)|pause",
     lambda m, t: system.media("pause", t)),
    (r"(?:play )?(?:the )?next (?:song|track)|next|(?:skip|next)(?: the| this)?(?: song| track)?",
     lambda m, t: system.media("next", t)),
    (r"(?:play )?(?:the )?previous(?: song| track)?|go back(?: a)?(?: song| track)?|(?:play )?(?:the )?last (?:song|track)",
     lambda m, t: system.media("previous", t)),
    (r"play (?:my|the) playlist|open my playlist|play (?:my|the) (?:music )?playlist",
     lambda m, t: music.play_playlist(t)),
    # No song named: default_music from config.yaml.
    (r"play(?: me)?(?: some| the)? (?:music|songs?)|play something|play a song|put on (?:some )?music",
     lambda m, t: music.play_default(t)),
    (r"play(?: me)?(?: some)? (?:songs|music) (?:by|from) (.+)",
     lambda m, t: music.play_songs_by(m.group(1), t)),
    # Anything else after "play" is a song or an artist: first YouTube result.
    (r"play(?: me)? (.+)",
     lambda m, t: music.play_song(m.group(1), t)),

    # --- screenshot ---
    (r"(?:take )?(?:a )?screen ?shot", lambda m, t: system.screenshot(t)),

    # --- notes ---
    (r"(?:take|make|write) (?:a |down a )?note(?: that)?[.:]? (.+)|note (?:down )?(?:that )?(.+)",
     lambda m, t: notes.take_note(_first_group(m), t)),
    (r"(?:read|show|tell)(?: me)? my notes|what are my notes",
     lambda m, t: notes.read_notes(t)),

    # --- timers and reminders ---
    # "set a timer for 20 minutes", "20 minute timer", "start a timer" (asks how long).
    # The words before "timer" must be a duration, so "cancel the timer" isn't matched.
    (r"(?:set |start )?(?:a |an )?(?:(?:\S+ ){1,4}(?:seconds?|minutes?|hours?|mins?) )?timer(?: for .+)?",
     lambda m, t: reminders.add_timer(m.group(0), t)),
    # list / clear / cancel come before "reminder ..." (which would set a new one).
    # REMINDER also accepts what Whisper mishears ("remainder", "remind her").
    (rf"(?:list|show|read|tell)(?: me)?(?: all)? my {REMINDER}|what are my {REMINDER}"
     rf"|what {REMINDER} do i have|do i have any {REMINDER}|(?:my|any) {REMINDERS}",
     lambda m, t: reminders.list_reminders(t)),
    # Clearing everything needs "all" or a plural, so "cancel the remainder"
    # (one reminder, misheard) can never wipe them all.
    (rf"(?:clear|delete|remove|cancel) (?:all (?:of )?(?:my |the )?{REMINDER}|(?:my |the )?{REMINDERS})",
     lambda m, t: reminders.clear_reminders(t)),
    (rf"(?:cancel|delete|remove) (?:the |my )?{REMINDER}(?: (?:about|to|for|that says|called) (.+))?"
     rf"|(?:cancel|delete|remove) (?:the |my )?(.+?) {REMINDER}",
     lambda m, t: reminders.cancel_reminder(_first_group(m) or "", t)),
    # "for" is left in the text: in "set a reminder for 5 pm" it's part of the time.
    (rf"(?:remind me|set an? {REMINDER}|{REMINDER}) (.+)",
     lambda m, t: reminders.add_reminder(m.group(1), t)),

    # --- shortcuts: list, read aloud, continue (after "read my notes" and "read my reminders") ---
    (r"(?:list|show|read|tell)(?: me)?(?: all)? my shortcuts|what are my shortcuts"
     r"|what shortcuts do i have|(?:my|any) shortcuts",
     lambda m, t: shortcuts.list_shortcuts(t)),
    (r"(?:continue|keep|carry on|go on|resume)(?: with(?: the)?)? reading|read (?:some )?more",
     lambda m, t: shortcuts.continue_reading(t)),
    (r"read(?: me)? (.+?)(?: out loud| aloud| out)?",
     lambda m, t: shortcuts.read_shortcut(m.group(1), t)),

    # --- location (lasts until midnight) ---
    (r"(?:i'm|i am|im) (?:in|at) (.+)|(?:set|change|update) my (?:location|city) to (.+)|my (?:location|city) is (.+)",
     lambda m, t: location.set_location(_first_group(m), t)),
    (r"where am i(?: right now| now)?|what(?:'s| is) my (?:current )?(?:location|city)|which city am i in",
     lambda m, t: location.where_am_i(t)),

    # --- weather ---
    (r"(?:(?:what(?:'s| is)|how(?:'s| is)) )?(?:the )?weather(?: like)?(?: (?:today|now|outside|right now))?"
     r"(?: in (?P<city>.+?))?(?: (?:today|now|right now))?",
     lambda m, t: weather.weather(m.group("city"), t)),

    # --- Claude build mode: a new project. Last, so notes, reminders etc. win.
    # The thing to build must be named in the first few words ("make a list of
    # programs" isn't a build: "programs" isn't one of the PROJECT_WORDS).
    (rf"(?:build|create|make)(?: me)? (?:a|an) (?:\S+ ){{0,3}}{PROJECT_WORDS}\b.*",
     lambda m, t: claude_bridge.build_new(m.group(0), t)),

    # --- a change to the active project, said naturally ("make it dark",
    # "fix the website", "add a button to my to-do website"). Very last, so every
    # local command wins first. If there's no active project, change_follow_up
    # returns None and it goes to Claude. Sound and screen words are left out,
    # so "make it louder" is never sent to the project.
    (rf"(?!.*\b{DEVICE_WORDS}\b)"
     rf"(?=.*\b(?:add|change|fix|make|rename|remove)\b)"
     rf"(?=.*\b(?:it|(?:the|my|this)(?: \S+){{0,2}} {PROJECT_WORDS})\b).+",
     lambda m, t: claude_bridge.change_follow_up(m.group(0), t)),
]

# Compile once at start-up (faster than re-reading the patterns every time).
_COMPILED = [(re.compile(pattern), function) for pattern, function in ROUTES]


def _first_group(match):
    """Patterns with several alternatives ("A|B") capture in different groups; return whichever
    matched (None if none did, e.g. a plain "cancel the reminder")."""
    return next((g for g in match.groups() if g), None)


# "brief me", "what's the news", "read me the news", "give me the news briefing" ...
# Not in ROUTES: the briefing speaks section by section and listens for "skip",
# so main.py runs it itself instead of speaking one reply.
BRIEFING = re.compile(
    r"brief me|(?:give me |read me )?(?:the |my |a )?(?:news|morning) briefing"
    r"|what(?:'s| is) (?:in )?the news(?: today)?|(?:give|read|tell) me the news(?: today)?"
    r"|(?:the )?news(?: today| please)?|what(?:'s| is) happening (?:in the world|today)")


# Commands about Jarvis itself. main.py runs these (they change its main loop).
# Matched on the plain words WITHOUT clean(): clean() drops a trailing "jarvis",
# and "restart jarvis" must not turn into "restart" (that restarts the computer).
LIFECYCLE = [
    ("sleep", re.compile(r"(?:go to sleep|go to bed|sleep|take a nap|stop listening)(?: for (?:a while|now))?")),
    ("wake", re.compile(r"wake up|start listening(?: again)?|i'm back")),
    ("restart", re.compile(r"restart (?:yourself|jarvis)|reboot (?:yourself|jarvis)|reload yourself")),
    ("quit", re.compile(r"quit(?: jarvis)?|exit(?: jarvis)?|close jarvis|stop jarvis"
                        r"|shut (?:yourself|jarvis) down|turn (?:yourself|jarvis) off|go offline")),
]


def lifecycle_command(text: str):
    """ "sleep", "wake", "restart", "quit", or None for any other command."""
    words = re.sub(r"[^a-z' ]", " ", text.lower()).split()
    # Leading "hey jarvis, please ..." and a trailing "please" don't change the meaning.
    while words and words[0] in ("hey", "ok", "okay", "jarvis", "please"):
        words = words[1:]
    if words and words[-1] == "please":
        words = words[:-1]
    command = " ".join(words)
    for name, pattern in LIFECYCLE:
        if pattern.fullmatch(command):
            return name
    return None


def is_briefing(text: str) -> bool:
    """True if the command asks for the news briefing."""
    return BRIEFING.fullmatch(clean(text)) is not None


def handle(text: str):
    """Return a reply for a local command, or None if nothing matches."""
    command = clean(text)
    if not command:
        return None
    title = load_config()["user_title"]

    for pattern, function in _COMPILED:
        match = pattern.fullmatch(command)
        if not match:
            continue
        try:
            reply = function(match, title)
        except Exception:
            # Never crash: one short sentence, details in the log.
            log.exception("command %r failed", command)
            return f"Sorry {title}, that didn't work."
        if reply is not None:
            return reply
        # None: this route declined, so keep looking.
    return None

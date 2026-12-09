#!/usr/bin/env python3
"""
Resolve Import & Append

Imports one or more camera cards into the day's bin in the DaVinci Resolve
media pool, then appends each card to the end of the day's timeline using the
settings last saved by Append It (append_it.py).

    python3 resolve_import_append.py /path/to/CARD [/path/to/CARD ...]

Run from a Finder Quick Action or a Silverstack post-step, with Resolve Studio
open. Python 3.9 compatible (macOS system python).

For every card (the folder passed in, e.g. A666CU5N):

  1. The day folder is the nearest parent whose name starts with YYYYMMDD_
     (e.g. 20261207_Day00). No such parent: the card is skipped.
  2. If that date is not today, a dialog asks before going on. The answer is
     remembered for that date until OVERRIDE_CUTOFF_HOUR the next morning.
     Cancel stops the whole run.
  3. Media pool: Master / <day bin> / <card bin>. The day bin is found by exact
     name, or as the only root bin containing YYYYMMDD, or created. A card
     whose bin already exists (in the day bin or at the root) is skipped.
  4. Timeline: exact day folder name, else the only timeline containing
     YYYYMMDD, else a new empty one named after the day folder, made inside
     the day bin. Several candidates: that day is skipped.
  5. Each card is appended to the end of that timeline with Append It's
     gaps, clip order, reel gaps, markers and clip colours. WAVs are imported
     but not appended. No head gap on an empty timeline. Cards selected
     together go in order of their earliest source timecode.
  6. The timeline and page that were open before are put back.

The placement code (gaps through filler clips, reels, markers, colours) is
copied from Append It v1.0, MIT licence:
https://github.com/Briantoma/Davinci-resolve-append-clips
The card import workflow is modelled on Christy Kail's Resolve Auto Import:
https://github.com/ChristyKail/resolve_auto_import
"""

import datetime
import json
import math
import os
import re
import subprocess
import sys
import time
import traceback

VERSION = "1.1.1"

HERE = os.path.dirname(os.path.abspath(__file__))

APP_TITLE = "Resolve Import & Append"
LOG_FILE = os.path.join(HERE, "resolve_import_append.log")
OVERRIDE_FILE = os.path.join(HERE, "date_override.json")
EXTENSIONS_FILE = os.path.join(HERE, "media_file_extensions.txt")

# A "use the folder date" answer stays valid until this hour (local time)
# the morning after it was given, so a shoot running past midnight is only
# asked once.
OVERRIDE_CUTOFF_HOUR = 6

DAY_FOLDER_RE = re.compile(r"^(\d{8})_")

DEFAULT_EXTENSIONS = ["mxf", "mov", "arx", "ari", "r3d", "mp4", "dpx", "exr",
                      "wav", "braw", "dng", "cine"]
NOT_ON_TIMELINE = ("wav",)

# About this many files per ImportMedia call (a folder is never split). Resolve is frozen for the whole of each call,
# so smaller batches keep every freeze short.
IMPORT_BATCH = 8

# Where Append It keeps its settings. The most recently written file wins.
APPEND_IT_DIR = os.path.expanduser(
    "~/Library/Application Support/Blackmagic Design/DaVinci Resolve/"
    "Fusion/Scripts/Utility")
APPEND_IT_SETTINGS = [
    os.path.join(APPEND_IT_DIR, "append_it_settings.json"),
    os.path.expanduser("~/append_it_settings.json"),
    os.path.join(APPEND_IT_DIR, "append_clips_settings.json"),
    os.path.expanduser("~/append_clips_settings.json"),
]


class Abort(Exception):
    """Stops the whole run."""


class Skip(Exception):
    """Skips one card or one day."""


# ------------------------------------------------------------- log, notify


def log(message):
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = "%s  %s" % (stamp, message)
    print(line)
    try:
        with open(LOG_FILE, "a") as handle:
            handle.write(line + "\n")
    except Exception:
        pass


def notify(text):
    log("notify: " + text)
    subprocess.call([
        "osascript",
        "-e", "on run argv",
        "-e", "display notification (item 1 of argv) with title (item 2 of argv)",
        "-e", "end run",
        text, APP_TITLE])


def ask_use_folder_date(day_folder, today):
    """Blocking dialog. True to go on with the folder date, False to cancel."""
    button = "Use %s" % day_folder
    text = ("The card folder date does not match today.\n\n"
            "Folder:  %s\nToday:  %s\n\n"
            "Import and append to %s anyway?"
            % (day_folder, today.strftime("%Y%m%d"), day_folder))
    result = subprocess.run([
        "osascript",
        "-e", "on run argv",
        "-e", "display dialog (item 1 of argv) with title (item 3 of argv) "
              "buttons {\"Cancel\", item 2 of argv} default button 2 "
              "cancel button 1 with icon caution",
        "-e", "end run",
        text, button, APP_TITLE], capture_output=True, text=True)
    return result.returncode == 0 and button in result.stdout


# ------------------------------------------------------------- date check


def find_day_folder(card_path):
    """(day folder name, 'YYYYMMDD') from the nearest dated parent, or None."""
    parent = os.path.dirname(card_path)
    while parent and parent != os.path.dirname(parent):
        name = os.path.basename(parent)
        m = DAY_FOLDER_RE.match(name)
        if m:
            try:
                datetime.datetime.strptime(m.group(1), "%Y%m%d")
                return name, m.group(1)
            except ValueError:
                pass
        parent = os.path.dirname(parent)
    return None


def override_expiry(now):
    """The next OVERRIDE_CUTOFF_HOUR after now."""
    cutoff = now.replace(hour=OVERRIDE_CUTOFF_HOUR, minute=0, second=0,
                         microsecond=0)
    if cutoff <= now:
        cutoff += datetime.timedelta(days=1)
    return cutoff


def load_overrides():
    try:
        with open(OVERRIDE_FILE, "r") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_overrides(data):
    try:
        with open(OVERRIDE_FILE, "w") as handle:
            json.dump(data, handle, indent=2)
    except Exception as err:
        log("could not save date override: %s" % err)


def confirm_day(day_folder, date, now, ask=ask_use_folder_date):
    """True if the day may be used. Asks at most once per date and window."""
    if date == now.strftime("%Y%m%d"):
        return True
    overrides = load_overrides()
    until = overrides.get(date)
    if until:
        try:
            if now < datetime.datetime.fromisoformat(until):
                log("date %s accepted earlier, valid until %s" % (date, until))
                return True
        except ValueError:
            pass
    if not ask(day_folder, now):
        return False
    overrides = dict((k, v) for k, v in overrides.items()
                     if _still_valid(v, now))
    overrides[date] = override_expiry(now).isoformat(timespec="minutes")
    save_overrides(overrides)
    log("date %s accepted until %s" % (date, overrides[date]))
    return True


def _still_valid(until, now):
    try:
        return now < datetime.datetime.fromisoformat(until)
    except (TypeError, ValueError):
        return False


# ------------------------------------------------------------- files


def load_extensions():
    try:
        with open(EXTENSIONS_FILE, "r") as handle:
            found = [x.strip().lower().lstrip(".")
                     for x in handle.read().replace(",", "\n").splitlines()]
        found = [x for x in found if x]
        if found:
            return found
    except Exception:
        pass
    return DEFAULT_EXTENSIONS


def media_files(card_path, extensions):
    out = []
    for walk_root, dirs, files in os.walk(card_path):
        dirs.sort()
        for name in sorted(files):
            if name.startswith("._"):
                continue
            if name.lower().rsplit(".", 1)[-1] in extensions:
                out.append(os.path.join(walk_root, name))
    return out


# ------------------------------------------------------------- card order


ROLL_RE = re.compile(r"^([A-Za-z]{1,2})[ _-]?(\d{2,4})")


def roll_key(card_name):
    """A001 < B001 < A002: roll number first, then camera letter."""
    m = ROLL_RE.match(card_name)
    if not m:
        return (1, 0, "", card_name.lower())
    return (0, int(m.group(2)), m.group(1).upper(), card_name.lower())


def tc_to_seconds(tc, fps):
    if not tc or not fps:
        return None
    parts = re.split(r"[:;.]", str(tc).strip())
    if len(parts) != 4:
        return None
    try:
        h, m, s, f = (int(p) for p in parts)
        fps = float(fps)
    except ValueError:
        return None
    if fps <= 0:
        return None
    return h * 3600 + m * 60 + s + f / fps


def card_start_seconds(clips):
    """Earliest source timecode of a card's clips, in seconds, or None."""
    best = None
    for mpi in clips:
        try:
            sec = tc_to_seconds(mpi.GetClipProperty("Start TC"),
                                mpi.GetClipProperty("FPS"))
        except Exception:
            sec = None
        if sec is not None and (best is None or sec < best):
            best = sec
    return best


def order_cards(cards):
    """cards: list of dicts with 'name' and 'start'. TC order if every card
    has one, otherwise roll number then camera letter."""
    if cards and all(c["start"] is not None for c in cards):
        return sorted(cards, key=lambda c: (c["start"], roll_key(c["name"])))
    return sorted(cards, key=lambda c: roll_key(c["name"]))


# ------------------------------------------------------------- Append It
# Everything from here to the next banner is copied from Append It v1.0
# (MIT), minus the GUI. Keep it in step with append_it.py if that changes.

DEFAULTS = {
    "gap_seconds": 30.0,
    "clip_order": "name",
    "clip_order_reverse": False,
    "reel_gaps": True,
    "reel_preset": "cam_letter",
    "reel_pattern": r"^(?P<cam>[A-Za-z]{1,2})[ _-]?(?P<reel>\d{2,4})",
    "reel_chars": 4,
    "reel_gap_same": True,
    "reel_gap_seconds": 30.0,
    "reel_markers": True,
    "colour_clips": False,
    "jump_to_colour": False,
    "marker_colors": "A:Red/Violet, B:Blue/Navy, *:Cream/Tan",
}

GAP_BASIS = "wallclock"
GAP_ROUNDING = "nearest"
FRAME_OFFSET = 1
FILLER_VIDEO_ONLY = True
COLOUR_AUDIO = True
MAX_CALIBRATION_TRIES = 3
MAX_FILLER_SEGMENTS = 200
MARKER_FRAME_RELATIVE = True

MARKER_COLOURS = ["Blue", "Cyan", "Green", "Yellow", "Red", "Pink", "Purple",
                  "Fuchsia", "Rose", "Lavender", "Sky", "Mint", "Lemon",
                  "Sand", "Cocoa", "Cream"]
CLIP_COLOURS = ["Orange", "Apricot", "Yellow", "Lime", "Olive", "Green",
                "Teal", "Navy", "Blue", "Purple", "Violet", "Pink", "Tan",
                "Beige", "Brown", "Chocolate"]
CLIP_COLOUR_FOR_MARKER = {
    "Blue": "Blue", "Green": "Green", "Yellow": "Yellow", "Purple": "Purple",
    "Pink": "Pink", "Red": "Orange", "Cyan": "Teal", "Fuchsia": "Violet",
    "Rose": "Apricot", "Lavender": "Violet", "Sky": "Navy", "Mint": "Lime",
    "Lemon": "Yellow", "Sand": "Apricot", "Cocoa": "Brown", "Cream": "Beige",
}

REEL_PRESETS = [
    ("cam_letter", r"^(?P<cam>[A-Za-z]{1,2})[ _-]?(?P<reel>\d{2,4})"),
    ("cam_word", r"^(?P<cam>[A-Za-z]{1,4})[ _-]?(?P<reel>\d{2,4})"),
    ("number", r"^(?P<reel>\d{2,4})"),
    ("first_n", None),
    ("custom", None),
]
PRESET_KEYS = [k for k, _ in REEL_PRESETS]
PRESET_REGEX = dict(REEL_PRESETS)


class Config(object):

    def __init__(self, **kw):
        for key, value in DEFAULTS.items():
            setattr(self, key, kw.get(key, value))

    def head_gap_seconds(self):
        return float(self.gap_seconds)

    def preset_key(self):
        return self.reel_preset if self.reel_preset in PRESET_KEYS \
            else PRESET_KEYS[0]

    def effective_pattern(self):
        key = self.preset_key()
        if key == "custom":
            return self.reel_pattern
        return PRESET_REGEX[key]

    def reel_gap_value(self):
        if self.reel_gap_same:
            return float(self.gap_seconds)
        return float(self.reel_gap_seconds)


def load_append_settings():
    existing = [p for p in APPEND_IT_SETTINGS if os.path.isfile(p)]
    if not existing:
        log("no Append It settings found, using defaults")
        return Config()
    path = max(existing, key=os.path.getmtime)
    try:
        with open(path, "r") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError("not a settings object")
        log("Append It settings from %s" % path)
        return Config(**data)
    except Exception as err:
        log("could not read %s (%s), using defaults" % (path, err))
        return Config()


def as_list(obj):
    if not obj:
        return []
    if isinstance(obj, dict):
        return [obj[k] for k in sorted(obj.keys())]
    return list(obj)


def items_in_track(timeline, track_type, index):
    getter = (getattr(timeline, "GetItemListInTrack", None) or
              getattr(timeline, "GetItemsInTrack", None))
    return as_list(getter(track_type, index)) if getter else []


def timeline_item_count(timeline):
    total = 0
    for kind in ("video", "audio", "subtitle"):
        for i in range(1, int(timeline.GetTrackCount(kind) or 0) + 1):
            total += len(items_in_track(timeline, kind, i))
    return total


def timeline_content_end(timeline):
    """Exclusive end of the last clip on any track."""
    scanned = 0
    for kind in ("video", "audio", "subtitle"):
        count = timeline.GetTrackCount(kind) or 0
        for i in range(1, int(count) + 1):
            for item in items_in_track(timeline, kind, i):
                try:
                    scanned = max(scanned, int(item.GetEnd()))
                except Exception:
                    pass
    reported = timeline.GetEndFrame()
    reported = int(reported) if reported is not None else 0
    return max(scanned, reported)


def item_duration(item):
    try:
        d = item.GetDuration()
        if d:
            return int(d)
    except Exception:
        pass
    return int(item.GetEnd()) - int(item.GetStart())


def timeline_fps(timeline):
    raw = timeline.GetSetting("timelineFrameRate")
    try:
        fps = float(raw)
    except (TypeError, ValueError):
        fps = 0.0
    if fps <= 0 or fps > 1000:
        raise Skip("timelineFrameRate came back as %r" % raw)
    return fps, raw


def gap_frames_from_seconds(fps, seconds):
    rate = round(fps) if GAP_BASIS == "timecode" else fps
    exact = seconds * rate
    if GAP_ROUNDING == "nearest":
        frames = int(round(exact))
    elif GAP_ROUNDING == "up":
        frames = int(math.ceil(exact))
    else:
        frames = int(math.floor(exact))
    if frames < 0:
        raise Skip("gap works out to %d frames" % frames)
    return frames


def clip_extent(mpi):
    def prop(key):
        try:
            return mpi.GetClipProperty(key)
        except Exception:
            return None

    frames = prop("Frames")
    try:
        frames = int(frames) if frames else 0
    except (TypeError, ValueError):
        frames = 0
    try:
        start, end = int(prop("Start")), int(prop("End"))
    except (TypeError, ValueError):
        start, end = None, None
    if start is None or end is None or end < start:
        if frames < 1:
            return None
        start, end = 0, frames - 1
    return start, end


def natural_key(text):
    return [int(t) if t.isdigit() else t.lower()
            for t in re.split(r"(\d+)", text or "")]


def tc_to_frames(tc, fps):
    if not tc:
        return None
    parts = re.split(r"[:;]", tc.strip())
    if len(parts) != 4:
        return None
    try:
        h, m, s, f = (int(p) for p in parts)
    except ValueError:
        return None
    nominal = int(round(fps)) or 1
    total = ((h * 60 + m) * 60 + s) * nominal + f
    if ";" in tc:
        per_min = 2 * (nominal // 30)
        minutes = h * 60 + m
        total -= per_min * (minutes - minutes // 10)
    return total


SORT_ALIASES = {
    "pool": "pool", "selection": "pool", "media pool": "pool", "none": "pool",
    "name": "name", "filename": "name", "clipname": "name", "clip name": "name",
    "timecode": "timecode", "tc": "timecode", "start tc": "timecode",
    "source tc": "timecode",
    "duration": "duration", "length": "duration", "frames": "duration",
}


def resolve_sort_mode(raw):
    if not isinstance(raw, str):
        raise Skip("sort order must be a string, got %r" % (raw,))
    mode = SORT_ALIASES.get(" ".join(raw.strip().lower().split()))
    if mode is None:
        raise Skip("sort order %r is not recognised" % (raw,))
    return mode


def sort_clips(clips, fps, cfg):
    mode = resolve_sort_mode(cfg.clip_order)
    if mode == "pool":
        ordered = list(clips)
    elif mode == "name":
        ordered = sorted(clips, key=lambda c: natural_key(c[0].GetName()))
    elif mode == "duration":
        ordered = sorted(clips, key=lambda c: c[2] - c[1])
    else:
        def key(c):
            try:
                tc = c[0].GetClipProperty("Start TC")
            except Exception:
                tc = None
            frames = tc_to_frames(tc, fps)
            if frames is None:
                return (1, 0, natural_key(c[0].GetName()))
            return (0, frames, [])
        ordered = sorted(clips, key=key)
    if cfg.clip_order_reverse:
        ordered.reverse()
    return ordered


def parse_marker_pairs(text):
    pairs, seen = [], set()
    for part in re.split(r"[,;\n]", text or ""):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise Skip("%r should look like A:Red" % part)
        letter, colours = part.split(":", 1)
        letter = letter.strip().upper()[:2]
        if not letter:
            raise Skip("%r has no camera letter" % part)
        if "/" in colours:
            marker, clip = colours.split("/", 1)
        else:
            marker, clip = colours, ""
        marker = marker.strip().title()
        clip = clip.strip().title()
        if marker not in MARKER_COLOURS:
            raise Skip("%s is not a Resolve marker colour" % marker)
        if not clip:
            clip = CLIP_COLOUR_FOR_MARKER.get(marker, CLIP_COLOURS[0])
        if clip not in CLIP_COLOURS:
            raise Skip("%s is not a Resolve clip colour" % clip)
        if letter in seen:
            raise Skip("%s is listed twice" % letter)
        seen.add(letter)
        pairs.append((letter, marker, clip))
    if not pairs:
        raise Skip("no camera colours set")
    return pairs


def marker_maps(text):
    pairs = parse_marker_pairs(text)
    return (dict((l, m) for l, m, _ in pairs),
            dict((l, c) for l, _, c in pairs))


def colour_for(key, mapping):
    letters = ""
    for char in key or "":
        if not char.isalpha():
            break
        letters += char.upper()
        if len(letters) == 2:
            break
    for candidate in (letters, letters[:1]):
        if candidate and candidate in mapping:
            return mapping[candidate]
    return mapping.get("*")


def reel_key(name, cfg):
    if not name:
        return None
    pattern = cfg.effective_pattern()
    if pattern is None:
        count = int(cfg.reel_chars)
        if count < 1 or len(name) < count:
            return None
        return name[:count].upper()
    try:
        m = re.match(pattern, name)
    except re.error as err:
        raise Skip("reel pattern is not valid: %s" % err)
    if not m:
        return None
    try:
        cut = m.end("reel")
    except Exception:
        raise Skip("reel pattern needs a named group called 'reel'")
    return name[:cut].upper()


def group_by_reel(clips, cfg):
    groups, unmatched, current = [], [], None
    for clip in clips:
        key = reel_key(clip[0].GetName(), cfg)
        if key is None:
            unmatched.append(clip)
            continue
        if key != current:
            groups.append((key, []))
            current = key
        groups[-1][1].append(clip)
    if unmatched:
        groups.append(("unmatched", unmatched))
    return groups


def build_plan(clips, fps, cfg, head_gap=True):
    """Returns (plan, groups). plan is [("pad", frames) | ("clips", [...])].
    head_gap False drops the gap before the first block (empty timeline)."""
    head = gap_frames_from_seconds(fps, cfg.head_gap_seconds())
    first = head if head_gap else 0
    mode = resolve_sort_mode(cfg.clip_order)
    use_reel_gaps = bool(cfg.reel_gaps) and mode == "name"
    groups = group_by_reel(clips, cfg) if mode == "name" else None

    if not use_reel_gaps:
        plan = [("pad", first)] if first > 0 else []
        return plan + [("clips", clips)], groups

    reel = head if cfg.reel_gap_same else \
        gap_frames_from_seconds(fps, cfg.reel_gap_value())
    plan = []
    for index, (_, members) in enumerate(groups):
        frames = first if index == 0 else reel
        if frames > 0:
            plan.append(("pad", frames))
        plan.append(("clips", members))
    return plan, groups


def run_filler(media_pool, filler, needed, offset):
    f_mpi, f_start, f_max = filler
    items, delivered = [], 0
    while delivered < needed:
        if len(items) >= MAX_FILLER_SEGMENTS:
            raise Skip("gave up after %d filler segments" % MAX_FILLER_SEGMENTS)
        want = min(needed - delivered, f_max - max(offset, 0))
        if want < 1:
            raise Skip("filler source too short for a %d frame gap" % needed)
        info = {"mediaPoolItem": f_mpi, "startFrame": f_start,
                "endFrame": f_start + want - 1 + offset}
        if FILLER_VIDEO_ONLY:
            info["mediaType"] = 1
        got = as_list(media_pool.AppendToTimeline([info]))
        if not got:
            raise Skip("filler append returned nothing (asked %d frames)" % want)
        got_len = item_duration(got[0])
        items.extend(got)
        delivered += got_len
        if got_len != want:
            return items, delivered, want - got_len
    return items, delivered, 0


def pad(media_pool, timeline, filler, needed, offset):
    for _ in range(MAX_CALIBRATION_TRIES):
        items, delivered, mismatch = run_filler(
            media_pool, filler, needed, offset)
        if mismatch == 0 and delivered == needed:
            return items, offset
        if items:
            timeline.DeleteClips(items, False)
        log("  filler came back %d frames off at offset %d, retrying"
            % (mismatch, offset))
        offset += mismatch
        if abs(offset) > 2:
            raise Skip("calibration ran away, offset %d" % offset)
    raise Skip("could not calibrate clip length")


def place_with_filler(media_pool, timeline, plan, all_clips):
    filler_mpi, f_start, f_end = max(all_clips, key=lambda c: c[2] - c[1])
    filler = (filler_mpi, f_start, f_end - f_start + 1)

    offset = int(FRAME_OFFSET)
    filler_items, appended_all, landings = [], [], []

    for kind, payload in plan:
        if kind == "pad":
            if payload <= 0:
                continue
            items, offset = pad(media_pool, timeline, filler, payload, offset)
            filler_items.extend(items)
            continue
        expected = timeline_content_end(timeline)
        infos = [{"mediaPoolItem": m, "startFrame": s, "endFrame": e + offset}
                 for m, s, e in payload]
        appended = as_list(media_pool.AppendToTimeline(infos))
        if not appended:
            raise Skip("AppendToTimeline returned nothing")
        appended_all.extend(appended)
        landings.append((expected, appended[0]))
        for (mpi, s, e), item in zip(payload, appended):
            want, got = e - s + 1, item_duration(item)
            if got != want:
                log("  WARNING: %s appended as %d frames, source is %d"
                    % (mpi.GetName(), got, want))

    if filler_items:
        ok = timeline.DeleteClips(filler_items, False)  # False = no ripple
        log("  removed %d filler item(s): %s" % (len(filler_items), ok))
    return appended_all, landings


def reel_runs(items, cfg):
    runs = []
    for item in items:
        key = reel_key(item.GetName(), cfg) or "unmatched"
        if runs and runs[-1][0] == key:
            runs[-1][2] = item
        else:
            runs.append([key, item, item])
    return runs


def add_marker(timeline, frame, colour, name, note, duration):
    offset = int(timeline.GetStartFrame() or 0) if MARKER_FRAME_RELATIVE else 0
    for position in (frame - offset, frame):
        try:
            ok = timeline.AddMarker(position, colour, name, note, duration)
        except Exception:
            ok = False
        if not ok:
            try:
                ok = timeline.AddMarker(position, colour, name, note,
                                        duration, "")
            except Exception:
                ok = False
        if ok:
            return True
        if offset == 0:
            break
    return False


def add_reel_markers(timeline, appended, cfg):
    mapping, _ = marker_maps(cfg.marker_colors)
    written = 0
    for key, first, last in reel_runs(appended, cfg):
        colour = colour_for(key, mapping)
        if colour is None:
            continue
        start = int(first.GetStart())
        duration = int(last.GetEnd()) - start
        if add_marker(timeline, start, colour, key, "", duration):
            written += 1
    return written


def matching_audio(timeline, appended):
    by_name, by_span = {}, {}
    for item in appended:
        try:
            start = int(item.GetStart())
            by_name[(item.GetName(), start)] = item
            by_span[(start, int(item.GetEnd()))] = item
        except Exception:
            continue
    found = []
    try:
        count = int(timeline.GetTrackCount("audio") or 0)
    except Exception:
        return found
    for track in range(1, count + 1):
        for item in items_in_track(timeline, "audio", track):
            try:
                start = int(item.GetStart())
                video = by_name.get((item.GetName(), start))
                if video is None:
                    video = by_span.get((start, int(item.GetEnd())))
            except Exception:
                continue
            if video is not None:
                found.append((item, video))
    return found


def colour_appended_clips(timeline, appended, cfg):
    _, clips = marker_maps(cfg.marker_colors)
    targets = [(item, item) for item in appended]
    if COLOUR_AUDIO:
        targets.extend(matching_audio(timeline, appended))
    done = 0
    for item, source in targets:
        key = reel_key(source.GetName(), cfg) or "unmatched"
        clip_colour = colour_for(key, clips)
        if clip_colour is None:
            continue
        try:
            if item.SetClipColor(clip_colour):
                done += 1
        except Exception:
            pass
    return done


# ------------------------------------------------------------- Resolve


RESOLVE_MODULES = ("/Library/Application Support/Blackmagic Design/"
                   "DaVinci Resolve/Developer/Scripting/Modules")


def connect():
    """(resolve, project) through Resolve's own scripting module."""
    try:
        import DaVinciResolveScript as dvr_script
    except ImportError:
        api = os.environ.get("RESOLVE_SCRIPT_API")
        sys.path.append(os.path.join(api, "Modules") if api
                        else RESOLVE_MODULES)
        import DaVinciResolveScript as dvr_script
    resolve = dvr_script.scriptapp("Resolve")
    if not resolve:
        raise RuntimeError("no open Resolve Studio instance found")
    project = resolve.GetProjectManager().GetCurrentProject()
    if not project:
        raise RuntimeError("no project loaded")
    return resolve, project


def sub_bins(folder):
    return as_list(folder.GetSubFolderList())


def find_or_create_day_bin(media_pool, day_folder, date):
    root = media_pool.GetRootFolder()
    bins = sub_bins(root)
    for b in bins:
        if b.GetName() == day_folder:
            return b
    matches = [b for b in bins if date in b.GetName()]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise Skip("several bins contain %s: %s"
                   % (date, ", ".join(b.GetName() for b in matches)))
    created = media_pool.AddSubFolder(root, day_folder)
    if not created:
        raise Skip("could not create bin %s" % day_folder)
    log("created bin %s" % day_folder)
    return created


def all_timelines(project):
    out = []
    for i in range(1, int(project.GetTimelineCount() or 0) + 1):
        tl = project.GetTimelineByIndex(i)
        if tl:
            out.append(tl)
    return out


def find_timeline(project, day_folder, date):
    timelines = all_timelines(project)
    for tl in timelines:
        if tl.GetName() == day_folder:
            return tl
    matches = [tl for tl in timelines if date in tl.GetName()]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise Skip("several timelines contain %s: %s"
                   % (date, ", ".join(t.GetName() for t in matches)))
    return None


def create_timeline(media_pool, day_bin, day_folder):
    media_pool.SetCurrentFolder(day_bin)
    tl = media_pool.CreateEmptyTimeline(day_folder)
    if not tl:
        raise Skip("could not create timeline %s" % day_folder)
    log("created timeline %s in bin %s" % (day_folder, day_bin.GetName()))
    return tl


def find_bin(folder, name):
    for b in sub_bins(folder):
        if b.GetName() == name:
            return b
    return None


def bin_is_empty(folder):
    return not as_list(folder.GetClipList()) and not sub_bins(folder)


def import_batches(files):
    """Groups of about IMPORT_BATCH files. A folder is never split, so R3D
    spans and DPX/EXR image sequences reach Resolve in one call."""
    by_dir = {}
    for f in files:
        by_dir.setdefault(os.path.dirname(f), []).append(f)
    batches, current = [], []
    for folder in sorted(by_dir):
        if current and len(current) + len(by_dir[folder]) > IMPORT_BATCH:
            batches.append(current)
            current = []
        current = current + by_dir[folder]
    if current:
        batches.append(current)
    return batches


def import_card(media_pool, day_bin, card_path, extensions):
    """Returns the imported MediaPoolItems, or raises Skip.

    An empty card bin is what an import that died half way leaves behind
    (Resolve quit or hung during ImportMedia), so it is reused rather than
    treated as already imported.
    """
    name = os.path.basename(card_path)
    files = media_files(card_path, extensions)
    if not files:
        raise Skip("no media files in %s" % name)
    root = media_pool.GetRootFolder()
    card_bin = find_bin(day_bin, name)
    if card_bin is not None and not bin_is_empty(card_bin):
        raise Skip("%s already imported" % name)
    if card_bin is None and find_bin(root, name) is not None:
        raise Skip("%s already imported (bin at the root)" % name)
    if card_bin is None:
        card_bin = media_pool.AddSubFolder(day_bin, name)
        if not card_bin:
            raise Skip("could not create bin %s" % name)
    else:
        log("reusing empty bin %s left by an earlier run" % name)

    media_pool.SetCurrentFolder(card_bin)
    notify("Importing %s (%d files). Resolve may stop responding for a "
           "few seconds at a time; let it finish." % (name, len(files)))
    clips = []
    for batch in import_batches(files):
        started = time.time()
        got = as_list(media_pool.ImportMedia(batch))
        log("  imported %d of %d file(s) in %.1f s"
            % (len(got), len(batch), time.time() - started))
        clips.extend(got)
    if not clips:
        try:
            if bin_is_empty(card_bin):
                media_pool.DeleteFolders([card_bin])
                log("removed empty bin %s" % name)
        except Exception:
            pass
        raise Skip("Resolve imported nothing from %s" % name)
    log("imported %d clip(s) from %d file(s) in %s into %s/%s"
        % (len(clips), len(files), card_path, day_bin.GetName(), name))
    return clips


def timeline_clips(clips):
    out = []
    for mpi in clips:
        name = mpi.GetName() or ""
        if name.lower().rsplit(".", 1)[-1] in NOT_ON_TIMELINE:
            continue
        try:
            kind = mpi.GetClipProperty("Type")
        except Exception:
            kind = None
        if kind and str(kind).lower() == "timeline":
            continue
        try:
            fname = mpi.GetClipProperty("File Name") or ""
        except Exception:
            fname = ""
        if fname.lower().rsplit(".", 1)[-1] in NOT_ON_TIMELINE:
            continue
        extent = clip_extent(mpi)
        if not extent:
            log("  skipping, no frame count: %s" % name)
            continue
        out.append((mpi, extent[0], extent[1]))
    return out


def append_card(project, media_pool, timeline, card, cfg):
    if not project.SetCurrentTimeline(timeline):
        raise Skip("could not open timeline %s" % timeline.GetName())
    fps, fps_raw = timeline_fps(timeline)
    clips = timeline_clips(card["clips"])
    if not clips:
        raise Skip("%s has nothing to append" % card["name"])
    clips = sort_clips(clips, fps, cfg)
    empty = timeline_item_count(timeline) == 0
    plan, groups = build_plan(clips, fps, cfg, head_gap=not empty)
    start = timeline_content_end(timeline)
    log("appending %s (%d clips) to %s at %s fps%s"
        % (card["name"], len(clips), timeline.GetName(), fps_raw,
           ", empty timeline" if empty else ""))

    appended, landings = place_with_filler(media_pool, timeline, plan, clips)

    bad = 0
    for expected, item in landings:
        if not empty and int(item.GetStart()) != expected:
            bad += 1
            log("  WARNING: %s landed at %d, expected %d"
                % (item.GetName(), int(item.GetStart()), expected))
    for item in appended:
        log("  %s  %d -> %d" % (item.GetName(), int(item.GetStart()),
                                int(item.GetEnd())))
    if bad:
        return "%d block(s) landed wrong, check %s" % (bad, timeline.GetName())

    extra = ""
    if cfg.reel_markers and groups is not None:
        try:
            extra += ", %d marker(s)" % add_reel_markers(timeline, appended, cfg)
        except Skip as err:
            log("  markers failed: %s" % err)
    if cfg.colour_clips and groups is not None:
        try:
            extra += ", %d coloured" % colour_appended_clips(
                timeline, appended, cfg)
        except Skip as err:
            log("  clip colours failed: %s" % err)
    first = int(appended[0].GetStart()) if appended else start
    return "%d clip(s) from frame %d%s" % (len(appended), first, extra)


# ------------------------------------------------------------- run


def run(paths):
    log("---- %s %s: %s" % (APP_TITLE, VERSION, ", ".join(paths)))
    now = datetime.datetime.now()

    # Group cards by day folder.
    days = {}
    for raw in paths:
        card_path = os.path.abspath(raw.rstrip("/"))
        if not os.path.isdir(card_path):
            notify("Not a folder: %s" % os.path.basename(card_path))
            continue
        found = find_day_folder(card_path)
        if not found:
            notify("No YYYYMMDD_ folder above %s, skipped"
                   % os.path.basename(card_path))
            continue
        days.setdefault(found, []).append(card_path)
    if not days:
        return

    try:
        resolve, project = connect()
    except Exception as err:
        notify("Failed to connect to Resolve. %s" % err)
        return

    for (day_folder, date) in sorted(days):
        if not confirm_day(day_folder, date, now):
            notify("Cancelled, nothing imported")
            log("cancelled at the date check for %s" % day_folder)
            return

    cfg = load_append_settings()
    extensions = load_extensions()
    media_pool = project.GetMediaPool()

    try:
        prev_page = resolve.GetCurrentPage()
    except Exception:
        prev_page = None
    prev_timeline = project.GetCurrentTimeline()
    prev_folder = media_pool.GetCurrentFolder()

    try:
        for (day_folder, date) in sorted(days):
            process_day(project, media_pool, day_folder, date,
                        days[(day_folder, date)], cfg, extensions)
    finally:
        if prev_timeline:
            try:
                project.SetCurrentTimeline(prev_timeline)
            except Exception:
                pass
        if prev_folder:
            try:
                media_pool.SetCurrentFolder(prev_folder)
            except Exception:
                pass
        if prev_page:
            try:
                if resolve.GetCurrentPage() != prev_page:
                    resolve.OpenPage(prev_page)
            except Exception:
                pass


def process_day(project, media_pool, day_folder, date, card_paths, cfg,
                extensions):
    try:
        day_bin = find_or_create_day_bin(media_pool, day_folder, date)
    except Skip as err:
        notify("%s: %s" % (day_folder, err))
        return

    cards = []
    for card_path in sorted(card_paths):
        name = os.path.basename(card_path)
        try:
            clips = import_card(media_pool, day_bin, card_path, extensions)
        except Skip as err:
            notify(str(err))
            continue
        cards.append({"name": name, "clips": clips,
                      "start": card_start_seconds(clips)})
    if not cards:
        return

    cards = order_cards(cards)
    log("append order: %s" % ", ".join(c["name"] for c in cards))

    try:
        timeline = find_timeline(project, day_folder, date) or \
            create_timeline(media_pool, day_bin, day_folder)
    except Skip as err:
        notify("Imported %s but not appended: %s"
               % (", ".join(c["name"] for c in cards), err))
        return

    for card in cards:
        try:
            result = append_card(project, media_pool, timeline, card, cfg)
            notify("%s -> %s: %s" % (card["name"], timeline.GetName(), result))
        except Skip as err:
            notify("Imported %s but not appended: %s" % (card["name"], err))
        except Exception as err:
            log(traceback.format_exc())
            notify("Imported %s but append failed: %s" % (card["name"], err))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    try:
        run(sys.argv[1:])
    except Exception as err:
        log(traceback.format_exc())
        notify("Error: %s" % err)

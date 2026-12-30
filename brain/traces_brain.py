#!/usr/bin/env python3
"""
traces_brain.py — turns OwnTracks Recorder data into stops, trips, named places and Markdown notes.

This is the ONE place where the analysis happens. The web page draws what it gets from here
(through traces_api.py → /brain/month), and the Markdown notes are written from the same data.

  1. reads every point from <data>/store/rec/<user>/<device>/*.rec
  2. finds stops on the continuous stream of points (not per day), so a night at home that
     crosses midnight is one stop. OwnTracks goes quiet while you don't move, so a long silence
     that starts and ends at about the same spot is a stop too; a long silence where you did
     move is a "gap" (no data) — it is not counted as walking.
  3. groups stops at the same spot into "places" and names them: your own names
     (my-places.json) > Home/Work worked out from your habits > OpenStreetMap > "Place 7"
  4. cuts the timeline into days and writes viewer/places.json and Markdown notes in
     <data>/summaries/ (plain Markdown with [[links]]; point Obsidian or any notes app at it).

Only the coordinates of stops (never routes) are sent to OpenStreetMap, each place once,
and never for Home, Work or places you named yourself. Run with --no-lookup to skip it.
"""
import bisect, json, math, os, re, sys, time, urllib.parse, urllib.request
from datetime import datetime, date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import traces_modes as modes

# ---------- settings ----------
DATA = Path(os.environ.get("TRACES_DATA", Path(__file__).resolve().parent.parent / "data"))
USER = os.environ.get("TRACES_USER", "")      # OwnTracks user/device; empty = the only one there is
DEVICE = os.environ.get("TRACES_DEVICE", "")
TZ = ZoneInfo(os.environ.get("TRACES_TZ") or os.environ.get("TZ") or "UTC")
VIEWER_URL = os.environ.get("TRACES_URL", "").rstrip("/")
LANG = os.environ.get("TRACES_LANG", "en")   # language of OpenStreetMap names, e.g. "de,en"
LOOKUP = os.environ.get("TRACES_LOOKUP", "1").lower() not in ("0", "false", "no", "off")  # OpenStreetMap names  # for "open on the map" links in the notes
STAY_RADIUS = 120        # m: points closer than this belong to the same stop
STAY_MIN = 8 * 60        # s: shortest stop that counts
MAX_ACC = 150            # m: ignore points with worse GPS accuracy
GAP_MIN = 30 * 60        # s: a silence this long is either a stop (you didn't move) or a gap (no data)
GAP_STAY_RADIUS = 800    # m: silent, and the next point is this close → you stayed put
                         #    (in "significant changes" mode iOS only reports after ~500 m of moving)
MERGE_RADIUS = 250       # m: back-to-back stops (< 20 min apart) closer than this are one stop
OPEN_STAY_MAX = 18 * 3600  # s: the last stop is assumed to go on until now, for at most this long
PLACE_RADIUS = 150       # m: stops closer than this are the same place
MAX_LOOKUPS = 25         # OpenStreetMap lookups per run (1 per second, their rule)
HOME_MIN_NIGHT = 6 * 3600   # s of night-time (00-06) needed to call a place Home
WORK_MIN = 6 * 3600         # s of weekday 09-17 needed to call a place Work
# how you moved — see classify_legs()
CELL_ACC = 500           # m: a fix this rough means GPS was lost (underground, inside a train)
ROUGH_NEAR = 400         # m: a rough fix this close to where you were still counts as there
PRESSURE_STEP = 0.06     # kPa within 3 min ≈ 5 m up/down: stairs into a station (only used in vehicles)
LEG_MIN_SEC, LEG_MIN_M = 180, 300   # shorter legs are folded into their neighbour
FIX_MIN_SEC = 20         # s: leftovers of your corrections shorter than this are dropped
# ------------------------------

MODES = {"walk": "🚶 walk", "bike": "🚲 bike", "bus": "🚌 bus/tram", "metro": "🚇 metro",
         "train": "🚆 train", "car": "🚗 car", "flight": "✈️ flight"}


def find_store():
    """<data>/store/rec/<user>/<device>; picks the only user/device when not set."""
    rec = DATA / "store" / "rec"
    def pick(parent, wanted, what):
        if wanted:
            return parent / wanted
        found = sorted(p.name for p in parent.glob("*") if p.is_dir()) if parent.is_dir() else []
        if len(found) > 1:
            raise RuntimeError(f"several OwnTracks {what}s in {parent} ({', '.join(found)}): set TRACES_{what.upper()}")
        return parent / (found[0] if found else "_none_")
    u = pick(rec, USER, "user")
    return pick(u, DEVICE, "device")


def store():
    """Looked up on every use, so a phone that publishes for the first time is found without a restart."""
    return find_store()


STATE = DATA / "places-state.json"
MANUAL = DATA / "my-places.json"
TRIPS = DATA / "my-trips.json"   # your corrections: [{"start":…, "end":…, "mode":"metro"}]
STOPS = DATA / "my-stops.json"   # your stop corrections: [{"action":"add"|"remove", "start":…, "end":…}]
OUT_PLACES = DATA / "places.json"
OUT = DATA / "summaries"
UA = "traces/1.0 (self-hosted OwnTracks summary, low volume; https://github.com/nestoririondo/traces)"


def hav(a, b):
    r, t = 6371000, math.pi / 180
    dla, dlo = (b["lat"] - a["lat"]) * t, (b["lon"] - a["lon"]) * t
    x = math.sin(dla / 2) ** 2 + math.cos(a["lat"] * t) * math.cos(b["lat"] * t) * math.sin(dlo / 2) ** 2
    return 2 * r * math.asin(math.sqrt(x))


def local(ts):
    return datetime.fromtimestamp(ts, TZ)


def day_start(key):
    d = date.fromisoformat(key)
    return int(datetime(d.year, d.month, d.day, tzinfo=TZ).timestamp())


def next_midnight(ts):
    d = local(ts).date() + timedelta(days=1)
    return int(datetime(d.year, d.month, d.day, tzinfo=TZ).timestamp())


def dur(sec):
    m = round(sec / 60)
    if m < 60:
        return f"{m} min"
    h, r = divmod(m, 60)
    return f"{h} h {r:02d}" if r else f"{h} h"


def hours(sec):
    return f"{sec / 3600:.1f} h"


def safe(name):
    """A name that is also a valid Obsidian file name / link."""
    return re.sub(r'[\\/:*?"<>|#^\[\]]', "-", name).strip() or "Unnamed"


def write_if_changed(path, text):
    """Only touch files whose content changed, so MEGA doesn't re-sync everything."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    path.write_text(text, encoding="utf-8")
    return True


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# ---------- 1. read points ----------
_REC_CACHE = {}   # path -> ((mtime_ns, size), [parsed tuples])
_PTS_CACHE = {"sig": None, "val": None}


def _parse_rec(f):
    st = f.stat()
    key = (st.st_mtime_ns, st.st_size)
    hit = _REC_CACHE.get(str(f))
    if hit and hit[0] == key:
        return hit[1]
    out = []
    with f.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            parts = line.rstrip("\n").split("\t", 2)
            if len(parts) < 3:
                continue
            try:
                j = json.loads(parts[2])
            except ValueError:
                continue
            if j.get("_type") not in ("location", "transition") or "lat" not in j or "tst" not in j:
                continue
            out.append((int(j["tst"]), float(j["lat"]), float(j["lon"]), j.get("acc") or 0, j.get("p"),
                        frozenset(j.get("motionactivities") or ()) - {"stationary", "unknown"}))
    _REC_CACHE[str(f)] = (key, out)
    return out


def good_points(raw):
    """The points exact enough for the map. In a long silence, the rough fixes that still fit where you
    were (or where you turned up) are added there: they tell when you really left and arrived."""
    good = [{"tst": r["tst"], "lat": r["lat"], "lon": r["lon"]} for r in raw if r["acc"] <= MAX_ACC]
    raw_t, extra = [r["tst"] for r in raw], []
    for a, b in zip(good, good[1:]):
        if b["tst"] - a["tst"] < GAP_MIN or hav(a, b) < GAP_STAY_RADIUS:
            continue
        rough = raw[bisect.bisect_right(raw_t, a["tst"]):bisect.bisect_left(raw_t, b["tst"])]
        fits = lambda r, x: hav(r, x) <= max(r["acc"], ROUGH_NEAR) and hav(r, x) < hav(a, b) / 2
        i, j = 0, len(rough)
        while i < j and fits(rough[i], a):
            i += 1
        while j > i and fits(rough[j - 1], b):
            j -= 1
        if i:
            extra.append({"tst": rough[i - 1]["tst"], "lat": a["lat"], "lon": a["lon"]})
        if j < len(rough):
            extra.append({"tst": rough[j]["tst"], "lat": b["lat"], "lon": b["lon"]})
    return sorted(good + extra, key=lambda x: x["tst"]) if extra else good


def load_points():
    files = sorted(store().glob("*.rec"))
    sig = tuple((str(f), f.stat().st_mtime_ns, f.stat().st_size) for f in files)
    if _PTS_CACHE["sig"] == sig and _PTS_CACHE["val"] is not None:
        return _PTS_CACHE["val"]
    live = {s[0] for s in sig}
    for k in list(_REC_CACHE):
        if k not in live:
            del _REC_CACHE[k]
    raw = {}
    for f in files:
        for tst, lat, lon, acc, p_val, ma in _parse_rec(f):
            x = raw.get(tst)
            if x is None:
                raw[tst] = {"tst": tst, "lat": lat, "lon": lon, "acc": acc, "p": p_val, "ma": set(ma)}
                continue
            if acc < x["acc"]:
                x.update(lat=lat, lon=lon, acc=acc)
            x["p"] = x["p"] if x["p"] is not None else p_val
            if ma:
                x["ma"] |= ma
    raw = sorted(raw.values(), key=lambda r: r["tst"])
    good = good_points(raw)
    _PTS_CACHE["sig"], _PTS_CACHE["val"] = sig, (good, raw)
    return good, raw  # good points for the map; raw (incl. rough fixes) for how you moved


# ---------- 2. stops, trips and gaps on the whole timeline ----------
def find_stays(p):
    raw, i = [], 0
    while i < len(p):  # clusters of points that stay within STAY_RADIUS for STAY_MIN
        j = i + 1
        while j < len(p) and hav(p[i], p[j]) < STAY_RADIUS:
            j += 1
        if p[j - 1]["tst"] - p[i]["tst"] >= STAY_MIN:
            g = p[i:j]
            raw.append({"lat": sum(q["lat"] for q in g) / len(g), "lon": sum(q["lon"] for q in g) / len(g),
                        "start": p[i]["tst"], "end": p[j - 1]["tst"]})
            i = j
        else:
            i += 1
    def settled(x, y):  # y is a few minutes from x and in the same spot: x is not a point on the way
        return y is not None and hav(x, y) < STAY_RADIUS and 180 <= abs(y["tst"] - x["tst"]) <= GAP_MIN

    for k, (a, b) in enumerate(zip(p, p[1:])):  # long silences without moving
        if b["tst"] - a["tst"] >= GAP_MIN and hav(a, b) < GAP_STAY_RADIUS:
            # the phone often goes quiet on the way in (last point a few hundred metres early) and
            # wakes up where you were: then the stop is where it woke up, not where it went quiet
            at = b if settled(b, p[k + 2] if k + 2 < len(p) else None) and \
                not settled(a, p[k - 1] if k else None) else a
            raw.append({"lat": at["lat"], "lon": at["lon"], "start": a["tst"], "end": b["tst"]})
    raw.sort(key=lambda s: s["start"])
    stays = []
    for s in raw:
        L = stays[-1] if stays else None
        if L and hav(L, s) < MERGE_RADIUS and s["start"] - L["end"] < 20 * 60:
            if s["end"] > L["end"]:
                wl, ws = max(1, L["end"] - L["start"]), max(1, s["end"] - s["start"])
                L["lat"] = (L["lat"] * wl + s["lat"] * ws) / (wl + ws)
                L["lon"] = (L["lon"] * wl + s["lon"] * ws) / (wl + ws)
                L["end"] = s["end"]
        else:
            if L and s["start"] < L["end"]:  # overlaps a different spot: start where that one ends
                s["start"] = L["end"]
            if s["end"] > s["start"]:
                stays.append(s)
    return stays


def stop_at(p, start, end):
    """Where you were from start to end: the middle of the points then, or the nearest one."""
    g = [x for x in p if start <= x["tst"] <= end]
    if not g:
        mid = (start + end) / 2
        g = [min(p, key=lambda x: abs(x["tst"] - mid))]
    return {"lat": sum(x["lat"] for x in g) / len(g), "lon": sum(x["lon"] for x in g) / len(g)}


def apply_stop_edits(stays, edits):
    """Your stop corrections (my-stops.json): "remove" drops the stop(s) mostly inside start..end,
    "add" makes start..end a stop at lat/lon and cuts the stops it overlaps, "move" (a trip you
    added) only cuts them."""
    for e in sorted(edits, key=lambda e: e["start"]):
        s0, e0 = e["start"], e["end"]
        if e.get("action") == "remove":
            stays = [s for s in stays if min(s["end"], e0) - max(s["start"], s0) < min(s["end"] - s["start"], e0 - s0) / 2]
            continue
        out = []
        for s in stays:
            if s["end"] <= s0 or s["start"] >= e0:
                out.append(s)
                continue
            for a, b in ((s["start"], s0), (e0, s["end"])):  # the parts outside the new stop
                if b - a >= STAY_MIN:
                    out.append(dict(s, start=a, end=b))
        if e.get("action") == "add":
            out.append({"lat": e["lat"], "lon": e["lon"], "start": s0, "end": e0, "edited": True})
        stays = sorted(out, key=lambda s: s["start"])
    merged = []  # a stop you stretched (e.g. up to a trip you added) is still one stop
    for s in stays:
        L = merged[-1] if merged else None
        if L and s["start"] - L["end"] <= 60 and hav(L, s) < MERGE_RADIUS:
            L["end"] = max(L["end"], s["end"])
            L["edited"] = L.get("edited") or s.get("edited")
        else:
            merged.append(dict(s))
    return merged


def stretch_edits(edits, start, end, p, a=None, b=None):
    """For a trip you added: the stop before it lasts until you left and the one after it starts when
    you arrived (as "add" corrections), over a time the phone recorded nothing. a / b = where you left
    from / arrived, if that is not the stop next to it: then that is a stop of its own, from the last
    thing recorded before you left (until the first thing after you arrived)."""
    stays = apply_stop_edits(find_stays(p), edits)
    tst = [x["tst"] for x in p]
    out = []
    before = [s for s in stays if s["end"] <= start]
    after = [s for s in stays if s["start"] >= end]
    i = bisect.bisect_left(tst, start) - 1   # last point before you left
    j = bisect.bisect_right(tst, end)        # first point after you arrived
    # a place you chose: until/from what the phone recorded; else the stop next to it, as far as it reaches
    t0 = max(([] if a or not before else [before[-1]["end"]]) + ([tst[i]] if i >= 0 else []), default=start)
    t1 = min(([] if b or not after else [after[0]["start"]]) + ([tst[j]] if j < len(tst) else []), default=end)
    quiet0 = before and (i < 0 or tst[i] <= before[-1]["end"])
    quiet1 = after and (j >= len(tst) or tst[j] >= after[0]["start"])
    at0 = a or (before[-1] if quiet0 else None)
    at1 = b or (after[0] if quiet1 else None)
    if at0 and start - t0 >= 60:
        out.append({"action": "add", "start": t0, "end": start, "lat": round(at0["lat"], 6), "lon": round(at0["lon"], 6)})
    if at1 and t1 - end >= 60:
        out.append({"action": "add", "start": end, "end": t1, "lat": round(at1["lat"], 6), "lon": round(at1["lon"], 6)})
    return out


def set_stop_edit(edits, start, end, action, p=None, at=None):
    """The stop corrections after one more. "reset" forgets the corrections overlapping start..end.
    at = {"lat":…, "lon":…} where you were (a stop you placed on the map), else from the points."""
    out = [e for e in edits if e["end"] <= start or e["start"] >= end]
    if action == "add":
        out.append({"action": "add", "start": start, "end": end, **{k: round(v, 6) for k, v in (at or stop_at(p, start, end)).items()}})
    elif action in ("remove", "move"):
        out.append({"action": action, "start": start, "end": end})
    return sorted(out, key=lambda e: e["start"])


def delete_trip(edits, fixes, start, end, p):
    """Deleting the trip start..end → (stop corrections, trip corrections). A trip you added is undone
    (also the stops it stretched or made); one the phone recorded becomes part of the stop before it."""
    fixes = set_fix(fixes, start, end, "")
    hit = lambda e: min(e["end"], end) - max(e["start"], start) > 0
    mine = [e for e in edits if e.get("action") == "move" and hit(e)]
    gone = {(e["start"], e["end"]) for e in mine}
    edits = [e for e in edits if e not in mine and tuple(e.get("trip", ())) not in gone]
    if mine or not any(start < x["tst"] < end for x in p):
        return edits, fixes
    stays = apply_stop_edits(find_stays(p), edits)
    before = [s for s in stays if s["end"] <= start + 60]
    after = [s for s in stays if s["start"] >= end - 60]
    at = before[-1] if before else after[0] if after else stop_at(p, start, end)
    return set_stop_edit(edits, start, end, "add", at={"lat": at["lat"], "lon": at["lon"]}), fixes


def hop_class(a, b, rw, ra):
    """(walk / bike / vehicle / None, evidence?) for the step a→b. rw = all messages (also rough
    ones) in (a, b], ra = the message at a. iOS motion activity is the best hint; speed alone
    can't tell a bike from a bus. None = can't tell (very short step), takes its neighbour's mode."""
    dt = b["tst"] - a["tst"]
    kmh = hav(a, b) / dt * 3.6 if dt > 0 else 0
    acts = set().union(*(r["ma"] for r in rw + ra))
    if "automotive" in acts:
        return "vehicle", True
    if "cycling" not in acts and any(r["acc"] >= CELL_ACC for r in rw) and kmh >= (9 if acts else 7):
        return "vehicle", True
    if "cycling" in acts:
        return "bike", True
    if acts & {"walking", "running"} and kmh < 9:
        return "walk", True
    if dt < 120:  # speed over a few seconds is mostly GPS noise
        return None, False
    if kmh >= 28:
        return "vehicle", False
    return ("walk" if kmh < 7 else "bike"), False


def rail_signs(raw, raw_t, start, end):
    """(times GPS was lost, stairs): rough cell fixes during a ride, quick pressure steps around it (stairs into a
    station). Both also happen in hills and valleys, so they only count where there is a metro."""
    rw = raw[bisect.bisect_left(raw_t, start - 300):bisect.bisect_right(raw_t, end + 300)]
    ps = [r for r in rw if r["p"] is not None]
    return sum(r["acc"] >= CELL_ACC for r in rw if start <= r["tst"] <= end), \
        any(abs(b["p"] - a["p"]) >= PRESSURE_STEP and 0 < b["tst"] - a["tst"] <= 180 for a, b in zip(ps, ps[1:]))


def real_hop(a, b):
    """False for a GPS jump: faster than 250 km/h, or 360 when it lasts (a high-speed train)."""
    dt = b["tst"] - a["tst"]
    return dt > 0 and hav(a, b) / dt < (100 if dt >= 120 else 70)


def run_dist(run, t0, t1, flying=False):
    """Metres travelled between t0 and t1, also when they fall between two points."""
    d = 0
    for a, b in zip(run, run[1:]):
        dt, o, m = b["tst"] - a["tst"], min(b["tst"], t1) - max(a["tst"], t0), hav(a, b)
        if o > 0 and (flying or real_hop(a, b)):
            d += m * o / dt
    return d


def apply_exact(legs, run, fixes):
    """Corrections made with the A/B handles: the mode of exactly start..end, so a leg is cut there."""
    for f in fixes:
        if not f.get("exact"):
            continue
        out = []
        for g in legs:
            a, b = max(g["start"], f["start"]), min(g["end"], f["end"])
            if a >= b:
                out.append(g)
                continue
            # a leftover of a few seconds (stops move a little as points arrive) belongs to the correction
            a = g["start"] if a - g["start"] < FIX_MIN_SEC else a
            b = g["end"] if g["end"] - b < FIX_MIN_SEC else b
            for s, e, fixed in ((g["start"], a, False), (a, b, True), (b, g["end"], False)):
                if e > s:
                    p = dict(g, start=s, end=e, dist=run_dist(run, s, e, (f["mode"] if fixed else g["mode"]) == "flight"))
                    if fixed:
                        p["mode"], p["fixed"], p["conf"], p["alts"] = f["mode"], True, 1, [f["mode"]]
                    out.append(p)
        legs = out
    return legs


def set_fix(fixes, start, end, mode):
    """The corrections after setting start..end to mode ("" = automatic again). Older corrections
    keep the parts outside start..end, so changing half of a leg leaves the other half alone."""
    out = []
    for f in fixes:
        if f["end"] <= start or f["start"] >= end:
            out.append(f)
            continue
        for s, e in ((f["start"], start), (end, f["end"])):
            if e - s >= FIX_MIN_SEC:
                out.append({"start": s, "end": e, "mode": f["mode"], "exact": True})
    if mode:
        out.append({"start": start, "end": end, "mode": mode, "exact": True})
    return sorted(out, key=lambda f: f["start"])


def classify_legs(run, raw, raw_t, fixes, known=()):
    """Split one trip into legs (e.g. 🚲 1 km → 🚇 4 km → 🚶 0.3 km). Each leg gets how
    sure that is (conf), the likeliest modes (alts) and whether to ask you (ask). known = modes.learned()."""
    legs = []
    air = {k: conf for s, e, conf in modes.find_flights(run) for k in range(s, e)}
    for n, (a, b) in enumerate(zip(run, run[1:])):
        d = hav(a, b)
        if n in air:
            legs.append({"mode": "flight", "start": a["tst"], "end": b["tst"], "dist": d, "ev": True, "conf": air[n]})
            continue
        if not real_hop(a, b):
            d = 0
        i = bisect.bisect_left(raw_t, a["tst"])
        rw = raw[bisect.bisect_right(raw_t, a["tst"]):bisect.bisect_right(raw_t, b["tst"])]
        ra = [raw[i]] if i < len(raw) and raw_t[i] == a["tst"] else []
        c, ev = hop_class(a, b, rw, ra)
        legs.append({"mode": c, "start": a["tst"], "end": b["tst"], "dist": d, "ev": ev})
    for near in (range(1, len(legs)), range(len(legs) - 2, -1, -1)):  # steps we can't tell: as the step before (or after)
        for k in near:
            nb = legs[k - 1 if near.step > 0 else k + 1]["mode"]
            if legs[k]["mode"] is None and nb != "flight":
                legs[k]["mode"] = nb
    for g in legs:
        g["mode"] = g["mode"] or "walk"

    def join():
        out = []
        for g in legs:
            if out and out[-1]["mode"] == g["mode"]:
                out[-1]["end"], out[-1]["dist"] = g["end"], out[-1]["dist"] + g["dist"]
                out[-1]["ev"] = out[-1]["ev"] or g["ev"]
            else:
                out.append(g)
        return out

    legs = join()
    # a short "bike" leg next to a train/bus, with no cycling signal, is the walk to the station
    for k, g in enumerate(legs):
        near = [legs[j] for j in (k - 1, k + 1) if 0 <= j < len(legs)]
        if g["mode"] == "bike" and not g["ev"] and any(h["mode"] == "vehicle" for h in near):
            if g["dist"] / max(1, g["end"] - g["start"]) * 3.6 >= 20:  # the ride itself, slowed down in town
                g["mode"] = "vehicle"
            elif g["dist"] < 1500:
                g["mode"] = "walk"
    legs = join()

    while len(legs) > 1:  # fold tiny legs into the bigger neighbour
        ground = lambda i: 0 <= i < len(legs) and legs[i]["mode"] != "flight"
        small = [i for i, g in enumerate(legs) if (g["end"] - g["start"] < LEG_MIN_SEC or g["dist"] < LEG_MIN_M)
                 and ground(i) and (ground(i - 1) or ground(i + 1))]
        if not small:
            break
        i = min(small, key=lambda i: legs[i]["dist"])
        nb = [j for j in (i - 1, i + 1) if ground(j)]
        j = max(nb, key=lambda j: legs[j]["dist"])
        legs[i]["mode"] = legs[j]["mode"]
        legs = join()
    legs = split_at_waits(legs, run)
    for g in legs:
        guess_mode(g, run, raw, raw_t, known)
    # your corrections win. Older ones (no "exact") cover a leg if they overlap at least half of it
    for g in legs:
        for f in fixes:
            if not f.get("exact") and min(g["end"], f["end"]) - max(g["start"], f["start"]) >= (g["end"] - g["start"]) / 2:
                g["mode"], g["fixed"], g["conf"], g["alts"] = f["mode"], True, 1, [f["mode"]]
    legs = apply_exact(legs, run, fixes)
    out = []
    for g in legs:
        if out and out[-1]["mode"] == g["mode"]:
            out[-1]["end"], out[-1]["dist"] = g["end"], out[-1]["dist"] + g["dist"]
            out[-1]["fixed"] = out[-1].get("fixed") or g.get("fixed")
            out[-1]["conf"] = min(out[-1]["conf"], g["conf"])
        else:
            out.append(g)
    for g in out:
        g.pop("ev", None)
        g["ask"] = not g.get("fixed") and g["conf"] < modes.UNSURE and g["dist"] >= modes.ASK_MIN_M
    return out


def split_at_waits(legs, run):
    """A ride with a wait at a bus station in it is two rides (e.g. 🚗 to the station → 🚌). Only at
    stations: next to an ordinary stop it could just as well be a traffic jam."""
    out = []
    for g in legs:
        pts = [x for x in run if g["start"] <= x["tst"] <= g["end"]]
        for i, j in modes.waits(pts) if g["mode"] == "vehicle" else ():
            t = pts[i]["tst"]
            before, after = run_dist(run, g["start"], t), run_dist(run, t, g["end"])
            if modes.at_bus_station(pts[i:j + 1]) and min(before, after) >= modes.ASK_MIN_M:
                out.append(dict(g, end=t, dist=before))
                g = dict(g, start=t, dist=after)
        out.append(g)
    return out


def waited_for_bus(raw, raw_t, start):
    """0 = no wait seen, 1 = at a bus stop, 2 = at a bus station, just before or as the ride starts."""
    pts = raw[bisect.bisect_left(raw_t, start - 6 * 3600):bisect.bisect_right(raw_t, start + modes.WAIT_MAX)]
    for i, j in modes.waits(pts):
        if pts[i]["tst"] <= start + 60 and pts[j]["tst"] >= start - 120:
            return 2 if modes.at_bus_station(pts[i:j + 1]) else 1
    return 0


def guess_mode(g, run, raw, raw_t, known):
    """Sets mode, conf and alts of one leg ("vehicle" becomes car, bus, metro or train)."""
    if g["mode"] == "flight":
        g["alts"] = ["flight", "train"]
        return
    pts = [x for x in run if g["start"] <= x["tst"] <= g["end"]]
    a, b, sec = pts[0], pts[-1], g["end"] - g["start"]
    lost, stairs = rail_signs(raw, raw_t, g["start"], g["end"])
    if g["mode"] == "vehicle":
        # your earlier answer for this trip says more than a wait
        waited = 0 if modes.like_before(a, b, known) else waited_for_bus(raw, raw_t, g["start"])
        top = max((hav(x, y) / (y["tst"] - x["tst"]) for x, y in zip(pts, pts[1:])
                   if y["tst"] - x["tst"] >= 120 and real_hop(x, y)), default=0)
        g["mode"], g["conf"], g["alts"] = modes.rank(modes.vehicle(a, b, g["dist"], sec, top, lost, stairs, known, waited))
        if waited and g["mode"] == "bus":
            g["conf"] = min(g["conf"], modes.UNSURE - 0.01)  # a good hint, not a proof: still ask
        return
    # on foot or by bike: sure with motion activity, else only as good as a guess from speed
    w = {"walk": {"walk": 9, "bike": 1}, "bike": {"bike": 9, "car": 1}}[g["mode"]] if g["ev"] else \
        {"walk": {"walk": 8, "bike": 1, "bus": 1}, "bike": {"bike": 5, "bus": 2, "car": 2, "walk": 1}}[g["mode"]]
    unclear = g["mode"] == "bike" and lost and modes.same_metro(a, b)  # a bike does not lose GPS, a metro does
    if unclear:
        w["metro"] = 7
    if unclear or not g["ev"]:
        modes.remember(w, a, b, known)
    g["mode"], g["conf"], g["alts"] = modes.rank(w)


def main_mode(legs):
    g = max(legs, key=lambda g: g["dist"], default=None)
    return g["mode"] if g and g["dist"] >= 150 else None


def timeline(p, stays, now, raw, fixes):
    """Everything from the first point to now as stay / move / gap segments."""
    tsts = [x["tst"] for x in p]
    raw_t = [r["tst"] for r in raw]
    known = modes.learned(fixes, raw)
    segs = []

    def between(t0, a, t1, b):
        lo, hi = bisect.bisect_right(tsts, t0), bisect.bisect_left(tsts, t1)
        chain = [{"tst": t0, "lat": a["lat"], "lon": a["lon"]}] + p[lo:hi] + \
                [{"tst": t1, "lat": b["lat"], "lon": b["lon"]}]
        run = [chain[0]]

        def flush():
            if len(run) > 1 and run[-1]["tst"] > run[0]["tst"]:
                legs = classify_legs(run, raw, raw_t, fixes, known)
                segs.append({"type": "move", "start": run[0]["tst"], "end": run[-1]["tst"],
                             "dist": sum(g["dist"] for g in legs), "legs": legs, "mode": main_mode(legs)})

        air = {k for s, e, _ in modes.find_flights(chain) for k in range(s, e)}
        for n, (x, y) in enumerate(zip(chain, chain[1:])):
            # a silence is a gap, unless it was a flight or you said how you moved then (a trip you added)
            if y["tst"] - x["tst"] >= GAP_MIN and n not in air and not any(
                    min(f["end"], y["tst"]) - max(f["start"], x["tst"]) >= (y["tst"] - x["tst"]) / 2 for f in fixes):
                flush()
                segs.append({"type": "gap", "start": x["tst"], "end": y["tst"], "dist": hav(x, y),
                             "ask": hav(x, y) >= modes.ASK_MIN_M,
                             "alts": modes.rank(modes.silence(x, y, y["tst"] - x["tst"], known))[2]})
                run[:] = [y]
            else:
                run.append(y)
        flush()

    cur, pos = p[0]["tst"], p[0]
    for s in stays:
        if s["start"] > cur:
            between(cur, pos, s["start"], s)
        segs.append({"type": "stay", "start": s["start"], "end": s["end"], "stay": s})
        cur, pos = s["end"], s
    if p[-1]["tst"] > cur:
        between(cur, pos, p[-1]["tst"], p[-1])
    # the phone is quiet while you don't move: the last stop probably still goes on
    last = segs[-1] if segs else None
    if last and last["type"] == "stay" and last["end"] >= p[-1]["tst"] and now > last["end"]:
        last["stay"]["end"] = last["end"] = min(now, last["end"] + OPEN_STAY_MAX)
        last["ongoing"] = True
    elif now - p[-1]["tst"] >= STAY_MIN:
        s = {"lat": p[-1]["lat"], "lon": p[-1]["lon"], "start": p[-1]["tst"],
             "end": min(now, p[-1]["tst"] + OPEN_STAY_MAX)}
        stays.append(s)
        segs.append({"type": "stay", "start": s["start"], "end": s["end"], "stay": s, "ongoing": True})
    return segs


def overlap(start, end, h1, h2, weekdays_only=False):
    """Seconds of [start,end] that fall between local hours h1-h2 on each day."""
    total, d = 0, local(start).date()
    while d <= local(end).date():
        if not (weekdays_only and d.weekday() >= 5):
            w1 = datetime(d.year, d.month, d.day, h1, tzinfo=TZ).timestamp()
            w2 = datetime(d.year, d.month, d.day, h2, tzinfo=TZ).timestamp()
            total += max(0, min(end, w2) - max(start, w1))
        d += timedelta(days=1)
    return total


def split_days(segs, p):
    """Cut the timeline at local midnight. A stop over midnight shows up on both days."""
    days = {}
    for g in segs:
        t = g["start"]
        while t < g["end"]:
            e = min(g["end"], next_midnight(t))
            part = dict(g, start=t, end=e, full=(g["start"], g["end"]))
            if "legs" in g:  # a trip over midnight: keep the legs (or parts of them) of this day
                part["legs"] = [dict(L, start=max(L["start"], t), end=min(L["end"], e), full=(L["start"], L["end"]),
                                     dist=L["dist"] * (min(L["end"], e) - max(L["start"], t)) / max(1, L["end"] - L["start"]))
                                for L in g["legs"] if L["end"] > t and L["start"] < e]
                part["dist"] = sum(L["dist"] for L in part["legs"])
                part["mode"] = main_mode(part["legs"])
            elif "dist" in g:
                part["dist"] = g["dist"] * (e - t) / (g["end"] - g["start"])
            days.setdefault(local(t).date().isoformat(), {"segs": [], "pts": []})["segs"].append(part)
            t = e
    for x in p:
        k = local(x["tst"]).date().isoformat()
        if k in days:
            days[k]["pts"].append(x)
    for D in days.values():
        D["dist"] = sum(g["dist"] for g in D["segs"] if g["type"] == "move")
        D["moving"] = sum(g["end"] - g["start"] for g in D["segs"] if g["type"] == "move")
        D["gap"] = sum(g["end"] - g["start"] for g in D["segs"] if g["type"] == "gap")
    return days


# ---------- 3. places ----------
def osm_lookup(lat, lon):
    q = urllib.parse.urlencode({"format": "jsonv2", "lat": f"{lat:.6f}", "lon": f"{lon:.6f}",
                                "zoom": 18, "addressdetails": 1})
    req = urllib.request.Request("https://nominatim.openstreetmap.org/reverse?" + q,
                                 headers={"User-Agent": UA, "Accept-Language": LANG})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def osm_name(r):
    a = r.get("address", {})
    area = a.get("suburb") or a.get("neighbourhood") or a.get("city_district") or a.get("town") \
        or a.get("village") or a.get("city") or ""
    road = a.get("road") or a.get("pedestrian") or a.get("footway") or a.get("path") or ""
    if r.get("name"):
        name = r["name"]
    elif road:
        name = f"{road} {a.get('house_number', '')}".strip()
    else:
        name = area or "Unknown place"
    street = f"{road} {a.get('house_number', '')}".strip() or area
    return name, area, r.get("display_name", ""), street, r.get("category", "")


def build_places(stays, lookup):
    state = load_json(STATE, {"places": []})
    places = state["places"]
    for pl in places:
        pl.update(total=0, night=0, work=0, visits=0, days=[], first=None, last=None)
        pl["source"] = None  # recomputed below (a stored "unnamed" must not block the OSM lookup)
    next_id = max([pl["id"] for pl in places], default=0) + 1

    for s in sorted(stays, key=lambda s: s["start"]):
        key = local(s["start"]).date().isoformat()
        best, bd = None, PLACE_RADIUS
        for pl in places:
            d = hav(pl, s)
            if d < bd:
                best, bd = pl, d
        if best is None:
            best = {"id": next_id, "lat": s["lat"], "lon": s["lon"], "osm": None, "source": None,
                    "total": 0, "night": 0, "work": 0, "visits": 0, "days": [], "first": None, "last": None}
            places.append(best)
            next_id += 1
        sec = s["end"] - s["start"]
        w = best["total"] + sec
        if w > 0:  # nudge the centre towards where you actually are
            best["lat"] = (best["lat"] * best["total"] + s["lat"] * sec) / w
            best["lon"] = (best["lon"] * best["total"] + s["lon"] * sec) / w
        best["total"] += sec
        best["visits"] += 1
        best["night"] += overlap(s["start"], s["end"], 0, 6)
        best["work"] += overlap(s["start"], s["end"], 9, 17, weekdays_only=True)
        if key not in best["days"]:
            best["days"].append(key)
        best["first"] = best["first"] or key
        best["last"] = key
        s["place"] = best

    # your own names win
    manual = load_json(MANUAL, [])
    for m in manual:
        for pl in places:
            if hav(pl, m) < m.get("r", PLACE_RADIUS):
                pl["name"], pl["source"] = m["name"], "manual"

    # places you gave the same name are one place — that's how you merge two spots
    groups, alias = {}, {}
    for pl in places:
        if pl.get("source") == "manual" and pl["visits"]:
            groups.setdefault(pl["name"], []).append(pl)
    for group in groups.values():
        main = max(group, key=lambda pl: pl["total"])
        for pl in group:
            if pl is main:
                continue
            for k in ("total", "night", "work", "visits"):
                main[k] += pl[k]
                pl[k] = 0
            main["days"] = sorted(set(main["days"]) | set(pl["days"]))
            main["first"] = min(x for x in (main["first"], pl["first"]) if x)
            main["last"] = max(x for x in (main["last"], pl["last"]) if x)
            pl["days"], alias[pl["id"]] = [], main
    for s in stays:
        if s.get("place") and s["place"]["id"] in alias:
            s["place"] = alias[s["place"]["id"]]

    # Home and Work from your habits (unless you named one yourself, e.g. "🏠 Home")
    named = lambda word: any(word in m["name"].lower() for m in manual)
    free = [pl for pl in places if pl.get("source") != "manual"]
    home = max(free, key=lambda pl: pl["night"], default=None)
    if home and home["night"] >= HOME_MIN_NIGHT and not named("home"):
        home["name"], home["source"] = "Home", "home"
    rest = [pl for pl in free if pl is not home]
    work = max(rest, key=lambda pl: pl["work"], default=None)
    if work and work["work"] >= WORK_MIN and len(work["days"]) >= 2 and not named("work"):
        work["name"], work["source"] = "Work", "work"

    # OpenStreetMap for the rest (longest-visited first)
    lookups = 0
    for pl in sorted(places, key=lambda pl: -pl["total"]):
        if pl["source"] is None and pl.get("osm") is None and lookup and lookups < MAX_LOOKUPS and pl["visits"]:
            try:
                n, area, full, street, cat = osm_name(osm_lookup(pl["lat"], pl["lon"]))
                pl["osm"] = {"name": n, "area": area, "address": full, "street": street, "category": cat}
                print(f"  looked up place {pl['id']}: {n}")
            except Exception as e:  # offline, rate-limited… try again next run
                print(f"  lookup failed for place {pl['id']}: {e}")
            lookups += 1
            time.sleep(1.1)
        if pl["source"] is None:
            osm = pl.get("osm") or {}
            # OSM returns the nearest named thing (a café in your office building…).
            # Nobody spends 3+ hours per visit in a café or shop, so then use the street.
            long_stays = pl["visits"] and pl["total"] / pl["visits"] >= 3 * 3600
            if long_stays and osm.get("category") in ("amenity", "shop", "tourism", "leisure") and osm.get("street"):
                pl["name"] = osm["street"]
            else:
                pl["name"] = osm.get("name") or f"Place {pl['id']}"
            pl["source"] = "osm" if pl.get("osm") else "unnamed"

    # two different places with the same name get their area added
    seen = {}
    for pl in places:
        seen.setdefault(pl["name"], []).append(pl)
    for name, group in seen.items():
        if len(group) > 1:
            for pl in group:
                if pl["source"] in ("osm", "unnamed"):
                    area = (pl.get("osm") or {}).get("area")
                    pl["name"] = f"{name} ({area})" if area else f"{name} #{pl['id']}"

    STATE.parent.mkdir(parents=True, exist_ok=True)
    write_if_changed(STATE, json.dumps({"places": [
        {k: pl.get(k) for k in ("id", "lat", "lon", "osm", "name", "source")} for pl in places]}, indent=1))
    return places, manual


# ---------- the analysis, used by the notes and by the web page ----------
def compute(lookup=False, now=None):
    now = int(now or time.time())
    pts, raw = load_points()
    if not pts:
        return None
    stays = apply_stop_edits(find_stays(pts), load_json(STOPS, []))
    segs = timeline(pts, stays, now, raw, load_json(TRIPS, []))
    places, manual = build_places(stays, lookup)
    days = split_days(segs, pts)
    return {"pts": pts, "days": days, "places": places, "manual": manual, "now": now}


def regions_json(R):
    """Your named places (and Home/Work) as OwnTracks regions, to import on the phone.
    The phone then reports exact enter/leave times for them."""
    wps, seen = [], set()
    for pl in sorted(R["places"], key=lambda pl: -pl["total"]):
        if pl["source"] in ("manual", "home", "work") and pl["visits"] and pl["name"] not in seen:
            seen.add(pl["name"])
            wps.append({"_type": "waypoint", "desc": pl["name"], "lat": round(pl["lat"], 6), "lon": round(pl["lon"], 6),
                        "rad": PLACE_RADIUS, "tst": 1700000000 + pl["id"]})  # stable id: re-importing updates
    return {"_type": "waypoints", "waypoints": wps}


def month_json(R, mk):
    """What the web page gets for one month (YYYY-MM)."""
    days, used = {}, set()
    for k in sorted(R["days"]):
        if not k.startswith(mk):
            continue
        D = R["days"][k]
        segs = []
        for g in D["segs"]:
            o = {"type": g["type"], "start": g["start"], "end": g["end"]}
            if g["type"] == "stay":
                s = g["stay"]
                o.update(place=s["place"]["id"], lat=round(s["lat"], 6), lon=round(s["lon"], 6))
                if g.get("ongoing"):
                    o["ongoing"] = True
                if s.get("edited"):
                    o["edited"] = True
                used.add(s["place"]["id"])
            else:
                o["dist"] = round(g["dist"])
                if g.get("ask"):  # a silence: how did you get there?
                    o["ask"] = {"start": g["full"][0], "end": g["full"][1], "modes": g["alts"]}
                if g.get("mode"):
                    o["mode"] = g["mode"]
                if g.get("legs"):
                    o["legs"] = [{"mode": L["mode"], "start": L["start"], "end": L["end"], "dist": round(L["dist"]),
                                  "conf": round(L["conf"], 2),
                                  **({"ask": {"start": L["full"][0], "end": L["full"][1], "modes": L["alts"]}} if L["ask"] else {}),
                                  **({"fixed": True} if L.get("fixed") else {})} for L in g["legs"]]
            segs.append(o)
        days[k] = {"ds": day_start(k), "dist": round(D["dist"]), "moving": D["moving"], "gap": D["gap"],
                   "segs": segs, "pts": [[x["tst"], round(x["lat"], 6), round(x["lon"], 6)] for x in D["pts"]]}
    places = {pl["id"]: {"name": pl["name"], "kind": pl["source"], "lat": round(pl["lat"], 6),
                         "lon": round(pl["lon"], 6), "visits": pl["visits"]}
              for pl in R["places"] if pl["id"] in used}
    months = sorted({k[:7] for k in R["days"]})
    return {"month": mk, "months": months, "days": days, "places": places, "now": R["now"]}


# ---------- 4. notes ----------
def link(pl):
    return f"[[{safe(pl['name'])}]]"


def daily_note(key, D):
    d = date.fromisoformat(key)
    stops = [g["stay"]["place"] for g in D["segs"] if g["type"] == "stay"]
    uniq = list(dict.fromkeys(link(pl) for pl in stops))
    lines = ["---", f"date: {key}", "type: location-day", f"distance_km: {D['dist'] / 1000:.1f}",
             f"moving_min: {round(D['moving'] / 60)}", f"stops: {len(stops)}",
             "places: [" + ", ".join(f'"{u}"' for u in uniq) + "]", "---", "",
             f"# {d.strftime('%A, %-d %B %Y')}", "",
             f"**{D['dist'] / 1000:.1f} km** travelled · **{dur(D['moving'])}** on the move · "
             f"**{len(stops)}** stops", "", "| Time | Where | How long |", "|---|---|---|"]
    for g in D["segs"]:
        t = f"{local(g['start']):%H:%M}–{local(g['end']):%H:%M}"
        if g["type"] == "stay":
            lines.append(f"| {t} | {link(g['stay']['place'])} | {dur(g['end'] - g['start'])} |")
        elif g["type"] == "gap":
            lines.append(f"| {t} | ⋯ no data ({g['dist'] / 1000:.1f} km apart) | {dur(g['end'] - g['start'])} |")
        elif g["dist"] >= 150:
            legs = [L for L in g.get("legs", []) if L["dist"] >= 150]
            how = " + ".join(f"{MODES[L['mode']]}{'?' if L['ask'] else ''} {L['dist'] / 1000:.1f} km" for L in legs) if len(legs) > 1 \
                else MODES.get(g.get("mode"), "") + ("?" if any(L["ask"] for L in legs) else "")
            lines.append(f"| {t} | → {g['dist'] / 1000:.1f} km{' · ' + how if how else ''} | {dur(g['end'] - g['start'])} |")
    lines += ["", f"[Open this day on the map]({VIEWER_URL}/?day={key})" if VIEWER_URL else "", ""]
    return "\n".join(lines)


def weekly_note(week, keys, days, home):
    first = date.fromisoformat(keys[0])
    mon = first - timedelta(days=first.weekday())
    dist = sum(days[k]["dist"] for k in keys)
    moving = sum(days[k]["moving"] for k in keys)
    by_place, by_mode = {}, {}
    for k in keys:
        for g in days[k]["segs"]:
            if g["type"] == "stay":
                pl = g["stay"]["place"]
                e = by_place.setdefault(pl["id"], {"pl": pl, "sec": 0, "days": set()})
                e["sec"] += g["end"] - g["start"]
                e["days"].add(date.fromisoformat(k).strftime("%a"))
            elif g["type"] == "move":
                for L in g.get("legs", []):
                    by_mode[MODES[L["mode"]]] = by_mode.get(MODES[L["mode"]], 0) + L["dist"]
    top = sorted(by_place.values(), key=lambda e: -e["sec"])
    order = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    lines = ["---", f"week: {week}", "type: location-week", f"from: {mon}", f"to: {mon + timedelta(days=6)}",
             f"distance_km: {dist / 1000:.0f}", f"days_tracked: {len(keys)}", "---", "",
             f"# Week {week.split('-W')[1]} · {mon:%-d %b} – {mon + timedelta(days=6):%-d %b %Y}", "",
             f"- Tracked on {len(keys)} day(s): {dist / 1000:.0f} km travelled, {dur(moving)} on the move."]
    if by_mode:
        lines.append("- By way of moving (estimated from speed): " +
                     ", ".join(f"{m.split(' ', 1)[1]} {v / 1000:.0f} km" for m, v in sorted(by_mode.items(), key=lambda x: -x[1])) + ".")
    work = next((e for e in top if e["pl"].get("source") == "work"), None)
    if work:
        lines.append(f"- At Work on {len(work['days'])} day(s): {', '.join(d for d in order if d in work['days'])}.")
    new = [e["pl"] for e in top if e["pl"]["first"] and keys[0] <= e["pl"]["first"] <= keys[-1]
           and e["pl"].get("source") not in ("home",)]
    if new and len(new) < len(top):
        lines.append("- New places this week: " + ", ".join(link(p) for p in new[:6]) + ".")
    if home:
        far = max(top, key=lambda e: hav(e["pl"], home), default=None)
        if far and hav(far["pl"], home) > 2000:
            lines.append(f"- Farthest from home: {link(far['pl'])} ({hav(far['pl'], home) / 1000:.0f} km).")
    lines += ["", "| Place | Time | Days |", "|---|---|---|"]
    for e in top[:10]:
        lines.append(f"| {link(e['pl'])} | {hours(e['sec'])} | {', '.join(d for d in order if d in e['days'])} |")
    lines.append("")
    return "\n".join(lines)


def place_note(pl):
    osm = pl.get("osm") or {}
    lines = ["---", "type: place", f"lat: {pl['lat']:.5f}", f"lon: {pl['lon']:.5f}",
             f"named_by: {pl['source']}", f"first_seen: {pl['first']}"]
    if osm.get("address"):
        lines.append(f'address: "{osm["address"]}"')
    lines += ["---", "", f"# {pl['name']}", "",
              "Days you were here show up under **Backlinks**.", "", "## Notes", ""]
    return "\n".join(lines)


def places_json(R):
    """All-time places summary for the Places view: visit counts, total time, last visit day."""
    by = {}
    for k, D in sorted(R["days"].items()):
        for g in D["segs"]:
            if g["type"] != "stay":
                continue
            pl = g["stay"]["place"]
            pid = pl["id"]
            e = by.setdefault(pid, {"id": pid, "name": pl["name"], "kind": pl["source"],
                                    "lat": round(pl["lat"], 6), "lon": round(pl["lon"], 6),
                                    "visits": pl.get("visits", 0), "sec": 0, "days": 0,
                                    "first": pl.get("first") or k, "last": k, "_d": set()})
            e["sec"] += max(0, g["end"] - g["start"])
            e["_d"].add(k)
            if k > e["last"]:
                e["last"] = k
    out = []
    for e in by.values():
        e["days"] = len(e.pop("_d"))
        out.append(e)
    out.sort(key=lambda x: (-x["sec"], -x["visits"]))
    return {"places": out}


def write_outputs(R):
    places, manual, days = R["places"], R["manual"], R["days"]
    viewer = [{"name": pl["name"], "lat": round(pl["lat"], 6), "lon": round(pl["lon"], 6), "r": PLACE_RADIUS,
               "kind": pl["source"], "visits": pl["visits"]} for pl in places if pl["visits"]]
    viewer += [{"name": m["name"], "lat": m["lat"], "lon": m["lon"], "r": m.get("r", PLACE_RADIUS), "kind": "manual"}
               for m in manual if not any(v["name"] == m["name"] and hav(v, m) < m.get("r", PLACE_RADIUS) for v in viewer)]
    changed = write_if_changed(OUT_PLACES, json.dumps(viewer, ensure_ascii=False, indent=1))

    for k, D in days.items():
        changed += write_if_changed(OUT / "daily" / f"{k}.md", daily_note(k, D))
    weeks = {}
    for k in sorted(days):
        y, w, _ = date.fromisoformat(k).isocalendar()
        weeks.setdefault(f"{y}-W{w:02d}", []).append(k)
    home = next((pl for pl in places if pl.get("source") == "home" or "home" in pl["name"].lower()), None)
    for wk, keys in weeks.items():
        changed += write_if_changed(OUT / "weekly" / f"{wk}.md", weekly_note(wk, keys, days, home))
    keep = set()
    for pl in places:
        if pl["visits"]:
            keep.add(f"{safe(pl['name'])}.md")
            changed += write_if_changed(OUT / "places" / f"{safe(pl['name'])}.md", place_note(pl))
    for f in (OUT / "places").glob("*.md"):  # renamed places: remove the old note
        if f.name not in keep:
            f.unlink()
            changed += 1
    return changed


def run(lookup=True):
    R = compute(lookup=lookup and LOOKUP)
    if R is None:
        print(f"no points yet in {store()}")
        return None
    changed = write_outputs(R)
    places = R["places"]
    named = sum(1 for pl in places if pl["source"] != "unnamed" and pl["visits"])
    print(f"{datetime.now(TZ):%F %T} {len(R['pts'])} points, {len(R['days'])} days, "
          f"{named}/{sum(1 for pl in places if pl['visits'])} places named, {changed} files updated", flush=True)
    return R


if __name__ == "__main__":
    run(lookup="--no-lookup" not in sys.argv)

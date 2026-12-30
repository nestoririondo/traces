#!/usr/bin/env python3
"""
traces_modes.py — which way of moving fits a trip, and how sure that is.

Every possible mode starts with a weight, multiplied by what the evidence says (speed, length,
lost GPS, stations at both ends, your corrections of the same trip). The confidence is the
winner's share of the total. Everything needed is in brain/geo/: no trip is sent to anyone.
"""
import bisect, csv, math
from functools import lru_cache
from pathlib import Path

GEO = Path(__file__).resolve().parent / "geo"
UNSURE = 0.6             # below this confidence you are asked
ASK_MIN_M = 1000         # m: shorter trips are never asked about
FAST = 250 / 3.6         # m/s: faster than this is a plane or a high-speed train
JET = 350 / 3.6          # m/s: faster than any train
FLIGHT_MIN_M = 80_000    # m between take-off and landing
AIRPORT_NEAR = 10_000    # m from an airport's centre
STATION_NEAR = 500       # m from a railway station
BUS_NEAR = 100           # m from a bus stop or station
WAIT_MIN, WAIT_MAX = 5 * 60, 45 * 60   # s standing there that count as waiting for a bus
SAME_TRIP = 600          # m: trips whose ends are this close to each other are the same trip


def hav(a, b):
    t = math.pi / 180
    x = math.sin((b["lat"] - a["lat"]) * t / 2) ** 2 + \
        math.cos(a["lat"] * t) * math.cos(b["lat"] * t) * math.sin((b["lon"] - a["lon"]) * t / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(x))


# ---------- the lists in brain/geo ----------
def _rows(name):
    with (GEO / name).open(encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


@lru_cache(maxsize=None)
def _grid(name):
    """Points of a list by 0.2° cell, so a lookup only checks what is around."""
    cells = {}
    for r in _rows(name):
        lat, lon = float(r[-2]), float(r[-1])
        cells.setdefault((math.floor(lat * 5), math.floor(lon * 5)), []).append({"lat": lat, "lon": lon})
    return cells


def _near(name, x):
    """Distance to the nearest point of a list (inf = none in the cells around)."""
    cells, i, j = _grid(name), math.floor(x["lat"] * 5), math.floor(x["lon"] * 5)
    return min((hav(x, q) for a in (-1, 0, 1) for b in (-1, 0, 1) for q in cells.get((i + a, j + b), ())), default=math.inf)


def at_airport(x):
    return _near("airports.csv", x) <= AIRPORT_NEAR


@lru_cache(maxsize=None)
def _metros():
    return [({"lat": float(lat), "lon": float(lon)}, float(km) * 1000) for _, lat, lon, km in _rows("metro.csv")]


def same_metro(a, b):
    """Both ends inside the network of the same city."""
    return any(hav(c, a) <= r and hav(c, b) <= r for c, r in _metros())


# ---------- flights ----------
def find_flights(run):
    """[(first index, last index, confidence)] of the flights in a chain of points."""
    def speed(i):
        dt = run[i + 1]["tst"] - run[i]["tst"]
        return hav(run[i], run[i + 1]) / dt if dt > 0 else 0

    def flying(i):
        a, b = run[i], run[i + 1]
        dt, d = b["tst"] - a["tst"], hav(a, b)
        if dt < 20:  # speed over a few seconds is GPS noise
            return False
        return (d >= 5000 and d / dt >= FAST) or \
            (dt >= 1800 and d >= 150_000 and d / dt >= 120 / 3.6 and at_airport(a) and at_airport(b))

    out, i, n = [], 0, len(run) - 1
    while i < n:
        if not flying(i):
            i += 1
            continue
        j = i + 1
        while j < n and flying(j):
            j += 1
        s, e = i, j
        while s > (out[-1][1] if out else 0) and not at_airport(run[s]) and speed(s - 1) >= 130 / 3.6:  # climb
            s -= 1
        while e < n and not at_airport(run[e]) and speed(e) >= 130 / 3.6:  # descent
            e += 1
        if hav(run[s], run[e]) >= FLIGHT_MIN_M:
            ends = at_airport(run[s]) + at_airport(run[e])
            top = max(speed(k) for k in range(s, e))
            silent = any(run[k + 1]["tst"] - run[k]["tst"] >= 1800 for k in range(s, e))
            conf = (0.95 if top >= JET or silent else 0.7) if ends == 2 else \
                (0.75 if ends else 0.55) if top >= JET else 0
            if conf:
                out.append((s, e, conf))
        i = max(j, e)
    return out


# ---------- your corrections of the same trip ----------
def learned(fixes, pts):
    """[(from, to, mode)] of your corrections, to recognise the same trip another day."""
    good = [x for x in pts if x.get("acc", 0) <= 500]
    ts = [x["tst"] for x in good]

    def at(t):
        i = bisect.bisect_left(ts, t)
        x = min(good[max(0, i - 1):i + 1], key=lambda x: abs(x["tst"] - t), default=None)
        return x if x and abs(x["tst"] - t) <= 900 else None

    ends = [(at(f["start"]), at(f["end"]), f["mode"]) for f in fixes]
    return [(a, b, m) for a, b, m in ends if a and b and hav(a, b) >= 300]


def like_before(a, b, known):
    """{mode: how often} you corrected a trip between the same two spots, either way round."""
    n = {}
    if hav(a, b) <= SAME_TRIP:  # a round trip: its ends say nothing about the way
        return n
    for p, q, m in known:
        if (hav(a, p) <= SAME_TRIP and hav(b, q) <= SAME_TRIP) or (hav(a, q) <= SAME_TRIP and hav(b, p) <= SAME_TRIP):
            n[m] = n.get(m, 0) + 1
    return n


def remember(w, a, b, known):
    """Raises the weights of the modes you chose for the same trip before."""
    for m, n in like_before(a, b, known).items():
        w[m] = max(w.get(m, 0), 1) * (1 + 7 * n)


# ---------- waiting for a bus ----------
def waits(pts):
    """[(first index, last index)] where you stood still at a bus stop or station about as long as people
    wait. The last hop may already include the departure: the phone reports late when you stand still."""
    slow = lambda x, y: y["tst"] > x["tst"] and hav(x, y) / (y["tst"] - x["tst"]) < 3 / 3.6
    out, i = [], 0
    while i < len(pts) - 1:
        j = i
        while j < len(pts) - 1 and slow(pts[j], pts[j + 1]):
            j += 1
        if j > i and WAIT_MIN <= pts[j]["tst"] - pts[i]["tst"] <= WAIT_MAX and \
                any(min(_near("bus_stations.csv", x), _near("bus_stops.csv", x)) <= BUS_NEAR for x in pts[i:j + 1]):
            out.append((i, j))
        i = max(j, i + 1)
    return out


def at_bus_station(pts):
    return any(_near("bus_stations.csv", x) <= BUS_NEAR for x in pts)


# ---------- car, bus, metro or train ----------
def rank(w):
    """Weights → (best mode, confidence, the likeliest modes)."""
    total = sum(w.values())
    order = sorted((m for m in w if w[m] > 0), key=lambda m: -w[m])
    return order[0], w[order[0]] / total, order[:3]


def vehicle(a, b, dist, sec, top=0, lost_gps=0, stairs=False, known=(), waited=0):
    """How likely each vehicle is for a trip a→b. top = fastest stretch in m/s,
    lost_gps = how many times it was lost, waited = 1 after a wait at a bus stop, 2 at a bus station."""
    city = same_metro(a, b)
    w = {"car": 1, "bus": 2, "metro": 3, "train": 1} if city else {"car": 3, "bus": 2, "metro": 0, "train": 1}
    sa, sb = _near("stations.csv", a), _near("stations.csv", b)
    if sa < math.inf or sb < math.inf:  # the list covers this area
        near = (sa <= STATION_NEAR) + (sb <= STATION_NEAR)
        w["train"] *= (0.2, 0.6, 3)[near]
    if lost_gps:  # once also happens on a road, several times is a tunnel
        w["metro"] *= 1.5 if lost_gps == 1 else 5
        w["train"] *= 1.5
    if stairs:
        w["metro"] *= 1.5
    kmh = dist / sec * 3.6 if sec > 0 else 0
    if kmh > 60:
        w["metro"] *= 0.2
    if dist > 40_000:
        w["metro"] *= 0.1
    if top * 3.6 > 140:
        w.update(metro=0, bus=w["bus"] * 0.05, car=w["car"] * 0.3)
        w["train"] *= 5
    if top * 3.6 > 200:
        w.update(bus=0, car=0)
    w["bus"] *= (1, 2, 4)[waited]  # no wait says nothing: the phone misses short ones
    remember(w, a, b, known)
    return w


def silence(a, b, sec, known=()):
    """What could explain a silence in which you moved from a to b."""
    d = hav(a, b)
    w = vehicle(a, b, d, sec, known=known)
    if d < 6000:
        w["walk"] = w.get("walk", 0) + 2
        w["bike"] = w.get("bike", 0) + 1
    if d >= 150_000:
        w["flight"] = 5
    return w

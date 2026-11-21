#!/usr/bin/env python3
"""
make_demo.py: writes a week of made-up OwnTracks data for "Alex", who lives in Lisbon,
so you can try Traces without a phone. Nothing here is a real person's data.

    python3 demo/make_demo.py            → writes demo/data (the last 8 days, ending now)
    python3 demo/make_demo.py --fetch    → (maintainers) refresh demo/routes.json from OSM routing

The street routes come from demo/routes.json (fetched once from routing.openstreetmap.de),
so making the demo needs no network. Every run shifts the week so that it ends today.
"""
import json, math, random, sys, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROUTES = HERE / "routes.json"
OUT = HERE / "data"
TZ = ZoneInfo("Europe/Lisbon")
USER, DEVICE = "alex", "phone"

P = {  # the places of the week (lat, lon)
    "home": (38.71715, -9.16470), "office": (38.73420, -9.14600), "lunch": (38.73990, -9.14180),
    "cafe": (38.71640, -9.14940), "gym": (38.71395, -9.15955), "market": (38.70700, -9.14590),
    "lxf": (38.70300, -9.17880), "belem": (38.69760, -9.20630), "friend": (38.71180, -9.13020),
    "beach": (38.69810, -9.42050),
    # stations
    "m_rato": (38.72020, -9.15430), "m_marques": (38.72530, -9.15000), "m_picoas": (38.73100, -9.14670),
    "m_saldanha": (38.73510, -9.14530), "m_restauradores": (38.71490, -9.14150),
    "m_baixa": (38.71060, -9.13950), "m_cais": (38.70620, -9.14420),
    "t_cascais": (38.70090, -9.41850),
}
# routed legs: name → (profile, [waypoints])
LEGS = {
    "home-office/bike": ("bike", ["home", "office"]),
    "office-home/bike": ("bike", ["office", "home"]),
    "home-rato/foot": ("foot", ["home", "m_rato"]),
    "rato-home/foot": ("foot", ["m_rato", "home"]),
    "saldanha-office/foot": ("foot", ["m_saldanha", "office"]),
    "office-saldanha/foot": ("foot", ["office", "m_saldanha"]),
    "office-lunch/foot": ("foot", ["office", "lunch"]),
    "lunch-office/foot": ("foot", ["lunch", "office"]),
    "baixa-cafe/foot": ("foot", ["m_baixa", "cafe"]),
    "cafe-home/foot": ("foot", ["cafe", "home"]),
    "home-cafe/foot": ("foot", ["home", "cafe"]),
    "home-gym/foot": ("foot", ["home", "gym"]),
    "gym-home/foot": ("foot", ["gym", "home"]),
    "cais-market/foot": ("foot", ["m_cais", "market"]),
    "market-home/foot": ("foot", ["market", "home"]),
    "cafe-lxf/bike": ("bike", ["cafe", "lxf"]),
    "lxf-belem/bike": ("bike", ["lxf", "belem"]),
    "belem-home/bike": ("bike", ["belem", "home"]),
    "home-friend/car": ("car", ["home", "friend"]),          # bus 28-ish
    "friend-home/car": ("car", ["friend", "home"]),          # taxi
    "home-cais/foot": ("foot", ["home", "m_cais"]),
    "cais-cascais/car": ("foot", ["m_cais", (38.6990, -9.2290), (38.6962, -9.2650), (38.6925, -9.2960),
                                 (38.6795, -9.3300), (38.6880, -9.3650), (38.7035, -9.3960), "t_cascais"]),
                                # the coastal rail line, traced along the seafront
    "cascais-beach/foot": ("foot", ["t_cascais", "beach"]),
    "beach-cascais/foot": ("foot", ["beach", "t_cascais"]),
    "cais-home/foot": ("foot", ["m_cais", "home"]),
}
METRO = {  # station by station (the yellow and blue lines)
    "rato-saldanha": ["m_rato", "m_marques", "m_picoas", "m_saldanha"],
    "saldanha-rato": ["m_saldanha", "m_picoas", "m_marques", "m_rato"],
    "saldanha-baixa": ["m_saldanha", "m_picoas", "m_marques", "m_restauradores", "m_baixa"],
    "saldanha-cais": ["m_saldanha", "m_picoas", "m_marques", "m_restauradores", "m_baixa", "m_cais"],
}


def ll(x):
    return P[x] if isinstance(x, str) else x


def fetch():
    srv = {"foot": "routed-foot", "bike": "routed-bike", "car": "routed-car"}
    out = {}
    for name, (prof, wps) in LEGS.items():
        coords = ";".join(f"{ll(w)[1]},{ll(w)[0]}" for w in wps)
        url = (f"https://routing.openstreetmap.de/{srv[prof]}/route/v1/driving/{coords}"
               "?overview=full&geometries=geojson")
        req = urllib.request.Request(url, headers={"User-Agent": "traces-demo (github.com/nestoririondo/traces)"})
        j = json.load(urllib.request.urlopen(req, timeout=30))
        out[name] = [[round(lat, 6), round(lon, 6)] for lon, lat in j["routes"][0]["geometry"]["coordinates"]]
        print(f"{name}: {len(out[name])} points")
    ROUTES.write_text(json.dumps(out, separators=(",", ":")) + "\n")


def hav(a, b):
    r, t = 6371000, math.pi / 180
    x = (math.sin((b[0] - a[0]) * t / 2) ** 2
         + math.cos(a[0] * t) * math.cos(b[0] * t) * math.sin((b[1] - a[1]) * t / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(x))


def along(line, d):
    """The point d metres along a polyline."""
    for a, b in zip(line, line[1:]):
        s = hav(a, b)
        if d <= s and s > 0:
            f = d / s
            return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
        d -= s
    return tuple(line[-1])


class Day:
    def __init__(self, out, t, pressure):
        self.out, self.t, self.p, self.at = out, t, pressure, None

    def emit(self, lat, lon, acc, acts, vel=0):
        self.out.append({"_type": "location", "tid": "AX", "tst": int(self.t), "lat": round(lat, 6),
                         "lon": round(lon, 6), "acc": acc, "vel": vel, "p": round(self.p, 3),
                         "batt": random.randint(35, 95), "conn": "m", "motionactivities": acts})

    def stay(self, place, until):
        """Significant-changes mode: a point on arrival, then one every hour or two."""
        lat, lon = ll(place)
        self.at = place
        self.emit(lat, lon, random.randint(5, 15), ["stationary"])
        while True:
            self.t += random.randint(55, 130) * 60
            if self.t >= until:
                break
            j = lambda: random.uniform(-0.00012, 0.00012)
            self.emit(lat + j(), lon + j(), random.randint(10, 40), ["stationary"])
        self.t = until

    def move(self, leg, kmh, acts, step=45):
        line = ROUTE[leg]
        total = sum(hav(a, b) for a, b in zip(line, line[1:]))
        d = 0
        while d < total:
            d += kmh / 3.6 * step * random.uniform(0.8, 1.2)
            self.t += step
            lat, lon = along(line, min(d, total))
            self.emit(lat, lon, random.randint(4, 14), acts, round(kmh * random.uniform(0.8, 1.15)))

    def metro(self, line):
        """Underground: stairs down (pressure step), rough cell fixes only, stairs up."""
        self.t += 90
        self.p += 0.08
        self.emit(*ll(line[0]), random.randint(20, 40), ["walking"])
        for a, b in zip(line, line[1:]):
            self.t += random.randint(110, 150)
            lat, lon = ll(b)
            self.emit(lat + random.uniform(-.002, .002), lon + random.uniform(-.002, .002), 1200, ["automotive"])
        self.t += 60
        self.p -= 0.08
        self.emit(*ll(line[-1]), random.randint(8, 20), ["walking"])

    def wait(self, minutes):
        self.t += minutes * 60


def at(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=TZ).timestamp()


WALK, BIKE, CAR = ["walking"], ["cycling"], ["automotive"]


def weekday_bike(D, d):
    D.stay("home", at(d, "08:40")); D.move("home-office/bike", 14, BIKE)
    D.stay("office", at(d, "12:45")); D.move("office-lunch/foot", 4.5, WALK)
    D.stay("lunch", at(d, "13:35")); D.move("lunch-office/foot", 4.5, WALK)
    D.stay("office", at(d, "18:10")); D.move("office-home/bike", 15, BIKE)


def weekday_metro(D, d, evening):
    D.stay("home", at(d, "08:25")); D.move("home-rato/foot", 5, WALK); D.metro(METRO["rato-saldanha"])
    D.move("saldanha-office/foot", 5, WALK)
    D.stay("office", at(d, "12:50")); D.move("office-lunch/foot", 4.5, WALK)
    D.stay("lunch", at(d, "13:40")); D.move("lunch-office/foot", 4.5, WALK)
    D.stay("office", at(d, "18:30")); D.move("office-saldanha/foot", 5, WALK)
    if evening == "cafe":
        D.metro(METRO["saldanha-baixa"]); D.move("baixa-cafe/foot", 4.5, WALK)
        D.stay("cafe", at(d, "21:15")); D.move("cafe-home/foot", 4.5, WALK)
    elif evening == "market":
        D.metro(METRO["saldanha-cais"]); D.move("cais-market/foot", 4.5, WALK)
        D.stay("market", at(d, "22:00")); D.move("market-home/foot", 4.8, WALK)
    else:
        D.metro(METRO["saldanha-rato"]); D.move("rato-home/foot", 5, WALK)


FIXES = []  # trips Alex corrected on the map


def taxi(D):
    start = D.t
    D.move("friend-home/car", 32, CAR, 30)
    FIXES.append({"start": int(start), "end": int(D.t), "mode": "car"})  # a taxi, not the bus


PLAN = [  # one entry per day, oldest first; the last one is today
    lambda D, d: weekday_bike(D, d),
    lambda D, d: (D.stay("home", at(d, "06:50")), D.move("home-gym/foot", 5, WALK),
                  D.stay("gym", at(d, "07:50")), D.move("gym-home/foot", 5, WALK),
                  weekday_metro(D, d, "cafe")),
    lambda D, d: (weekday_bike(D, d), D.stay("home", at(d, "19:40")), D.move("home-friend/car", 17, CAR, 30),
                  D.stay("friend", at(d, "23:30")), taxi(D)),
    lambda D, d: weekday_metro(D, d, "home"),
    lambda D, d: weekday_metro(D, d, "market"),
    lambda D, d: (D.stay("home", at(d, "10:30")), D.move("home-cafe/foot", 4.5, WALK),
                  D.stay("cafe", at(d, "11:40")), D.move("cafe-lxf/bike", 13, BIKE),
                  D.stay("lxf", at(d, "14:20")), D.move("lxf-belem/bike", 14, BIKE),
                  D.stay("belem", at(d, "16:10")), D.move("belem-home/bike", 14, BIKE)),
    lambda D, d: (D.stay("home", at(d, "09:50")), D.move("home-cais/foot", 4.8, WALK), D.wait(6),
                  D.move("cais-cascais/car", 68, CAR, 60), D.move("cascais-beach/foot", 4, WALK),
                  D.stay("beach", at(d, "16:30")), D.move("beach-cascais/foot", 4, WALK), D.wait(8),
                  D.move("cais-cascais/car" + "<", 68, CAR, 60), D.move("cais-home/foot", 4.6, WALK)),
    lambda D, d: (D.stay("home", at(d, "07:15")), D.move("home-gym/foot", 5, WALK),
                  D.stay("gym", at(d, "08:20")), D.move("gym-home/foot", 5, WALK),
                  D.stay("home", at(d, "08:55")), D.move("home-office/bike", 14, BIKE),
                  D.stay("office", at(d, "23:59"))),
]

NAMES = [  # what Alex typed on the map; Home and Work are found by Traces itself
    {"name": "💪 Gym", "lat": P["gym"][0], "lon": P["gym"][1], "r": 150},
    {"name": "Sofia", "lat": P["friend"][0], "lon": P["friend"][1], "r": 150},
    {"name": "🌊 Praia da Rainha", "lat": P["beach"][0], "lon": P["beach"][1], "r": 150},
    {"name": "LX Factory", "lat": P["lxf"][0], "lon": P["lxf"][1], "r": 150},
]


def make():
    global ROUTE
    random.seed(7)
    ROUTE = json.loads(ROUTES.read_text())
    for k in [k for k in ROUTE]:  # the way back on the train is the same line, reversed
        ROUTE[k + "<"] = ROUTE[k][::-1]
    now = datetime.now(TZ)
    first = (now - timedelta(days=len(PLAN) - 1)).date()
    pts, p = [], 100.4
    D = Day(pts, at(first, "00:00"), p)
    D.at = "home"
    for i, plan in enumerate(PLAN):
        d = first + timedelta(days=i)
        plan(D, d)
    pts = [x for x in pts if x["tst"] <= now.timestamp()]
    rec = OUT / "store" / "rec" / USER / DEVICE
    for f in [*rec.glob("*.rec"), OUT / "places-state.json"]:  # start fresh
        f.unlink(missing_ok=True)
    rec.mkdir(parents=True, exist_ok=True)
    files = {}
    for x in pts:
        iso = datetime.fromtimestamp(x["tst"], timezone.utc)
        files.setdefault(iso.strftime("%Y-%m"), []).append(
            f"{iso:%Y-%m-%dT%H:%M:%SZ}\t*                 \t{json.dumps(x, separators=(',', ':'))}\n")
    for m, lines in files.items():
        (rec / f"{m}.rec").write_text("".join(lines))
    (OUT / "my-places.json").write_text(json.dumps(NAMES, ensure_ascii=False, indent=1))
    (OUT / "my-trips.json").write_text(json.dumps(FIXES, indent=1))
    (OUT / "config").mkdir(exist_ok=True)
    print(f"{len(pts)} points for {len(PLAN)} days written to {rec}")


if __name__ == "__main__":
    fetch() if "--fetch" in sys.argv else make()

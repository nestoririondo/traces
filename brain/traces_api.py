#!/usr/bin/env python3
"""
traces_api.py — small service that runs next to the Traces page.

  GET  /month?m=2026-11  → stops, trips, gaps and points of that month, worked out by
                           traces_brain.py (the page only draws this, it doesn't analyse)
  POST /names  {"lat":…, "lon":…, "name":"Work"}  → saves your name for that place
               in my-places.json (empty name = back to the automatic name),
               rewrites the notes and returns the new places.json
  GET  /names  → your own names (my-places.json)
  GET  /regions.otrw  → your named places as OwnTracks regions (open it on the phone)
  POST /stops  {"start":…, "end":…, "action":"add"|"remove"|"move"|"reset", "lat":…, "lon":…}
               → makes start..end a stop (at lat/lon, or where the points are), removes the stop
               there, makes room for a trip ("stretch":true also stretches the stops around it
               over a time without data; "a" / "b" {"lat","lon"}: where you left from / arrived, a stop
               there if it is not the stop next to it), deletes the trip there ("delete-trip"), or forgets your corrections there (my-stops.json)
  POST /trips  {"start":…, "end":…, "mode":"metro"}  → sets how you moved between start
               and end: a whole leg, or part of one, which cuts it there
               (saved in my-trips.json; empty mode = back to the automatic guess)

It also runs traces_brain.py every 30 minutes (notes + OpenStreetMap names), so no cron job
is needed. Only reachable inside Docker's network, through the viewer at /brain/….
"""
import json, math, os, re, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, str(Path(__file__).parent))
import traces_brain as brain  # noqa: E402

MANUAL = brain.MANUAL
PLACES = brain.OUT_PLACES
EVERY = int(os.environ.get("TRACES_EVERY", 1800))
lock = threading.Lock()
cache = {"sig": None, "R": None, "json": {}}


def hav(a, b):
    return brain.hav(a, b)


def signature(include_minute=True):
    """Changes when new points arrive, edits change, or (for live views) a minute passes."""
    files = [(f.name, f.stat().st_mtime_ns, f.stat().st_size) for f in sorted(brain.store().glob("*.rec"))]
    m = tuple(f.stat().st_mtime_ns if f.exists() else 0 for f in (MANUAL, brain.TRIPS, brain.STOPS))
    s = brain.STATE.stat().st_mtime_ns if brain.STATE.exists() else 0
    return (tuple(files), m, s, int(time.time() // 60) if include_minute else 0)


def analysis(live=True):
    with lock:
        sig = signature(include_minute=live)
        if cache["R"] is not None and not live and cache["sig"] is not None and cache["sig"][:3] == sig[:3]:
            return cache["R"], cache["sig"]
        if cache["sig"] != sig:
            cache["R"], cache["sig"] = brain.compute(lookup=False), signature(include_minute=True)
            cache["json"].clear()
        return cache["R"], cache["sig"]


def run_brain(lookup=True):
    with lock:
        R = brain.run(lookup=lookup)
        cache["R"], cache["sig"] = R, signature(include_minute=True)
        cache["json"].clear()


def every_30_min():
    while True:
        try:
            run_brain()
        except Exception as e:
            print("brain run failed:", e, flush=True)
        time.sleep(EVERY)


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body):
        b = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path.rstrip("/")
        if path == "/names":
            return self.send(200, MANUAL.read_text(encoding="utf-8") if MANUAL.exists() else "[]")
        if path == "/regions.otrw":
            R, _ = analysis(live=False)
            b = json.dumps(brain.regions_json(R) if R else {"_type": "waypoints", "waypoints": []},
                           ensure_ascii=False, indent=1).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="traces-regions.otrw"')
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        if path == "/places":
            try:
                R, sig = analysis(live=False)
                ck = ("places", sig)
                body = cache["json"].get(ck)
                if body is None:
                    body = json.dumps(brain.places_json(R) if R else {"places": []}, ensure_ascii=False, separators=(",", ":"))
                    cache["json"][ck] = body
                return self.send(200, body)
            except Exception as e:
                print("places failed:", repr(e), flush=True)
                return self.send(500, json.dumps({"error": str(e)}))
        if path == "/month":
            mk = (parse_qs(u.query).get("m") or [""])[0]
            if not re.fullmatch(r"\d{4}-\d{2}", mk):
                return self.send(400, '{"error":"use ?m=YYYY-MM"}')
            try:
                is_cur = mk >= brain.local(time.time()).strftime("%Y-%m")
                R, sig = analysis(live=is_cur)
                if R is None:
                    return self.send(200, json.dumps({"month": mk, "months": [], "days": {}, "places": {}}))
                ck = ("month", mk, sig)
                body = cache["json"].get(ck)
                if body is None:
                    body = json.dumps(brain.month_json(R, mk), ensure_ascii=False, separators=(",", ":"))
                    cache["json"][ck] = body
                return self.send(200, body)
            except Exception as e:
                print("month failed:", repr(e), flush=True)
                return self.send(500, json.dumps({"error": str(e)}))
        self.send(404, '{"error":"not found"}')

    def read_json(self):
        n = int(self.headers.get("Content-Length", 0))
        if n > 32768:
            raise ValueError("request too big")
        return json.loads(self.rfile.read(n))

    def post_batch(self):
        try:
            ops = self.read_json().get("ops")
            if not isinstance(ops, list) or not ops:
                raise ValueError("expected non-empty ops list")
            parsed = []
            for op in ops:
                kind = op.get("kind")
                start, end = int(op["start"]), int(op["end"])
                if end <= start:
                    raise ValueError("need start < end")
                if kind == "trip":
                    mode = str(op.get("mode") or "")
                    if mode and mode not in brain.MODES:
                        raise ValueError("invalid mode")
                    parsed.append(("trip", start, end, mode))
                elif kind == "stop":
                    action = str(op.get("action") or "")
                    if action not in ("add", "remove", "move", "reset", "delete-trip"):
                        raise ValueError("invalid stop action")
                    if action == "add" and end - start < 60:
                        raise ValueError("a stop needs at least a minute")
                    at = None
                    if op.get("lat") is not None:
                        at = {"lat": float(op["lat"]), "lon": float(op["lon"])}
                        if not (-90 <= at["lat"] <= 90 and -180 <= at["lon"] <= 180):
                            raise ValueError("coordinates out of range")
                    ends = [{"lat": float(op[k]["lat"]), "lon": float(op[k]["lon"])} if op.get(k) else None for k in ("a", "b")]
                    parsed.append(("stop", start, end, action, at, bool(op.get("stretch")), ends[0], ends[1]))
                else:
                    raise ValueError("unknown op kind")
        except Exception as e:
            return self.send(400, json.dumps({"error": f"bad request: {e}"}))
        try:
            with lock:
                S, T = brain.STOPS, brain.TRIPS
                stops = json.loads(S.read_text(encoding="utf-8")) if S.exists() else []
                trips = json.loads(T.read_text(encoding="utf-8")) if T.exists() else []
                need_pts = any(o[0] == "stop" and (o[3] in ("move", "delete-trip") or (o[3] == "add" and not o[4])) for o in parsed)
                p = brain.load_points()[0] if need_pts else None
                touched_s = touched_t = False
                for o in parsed:
                    if o[0] == "trip":
                        trips = brain.set_fix(trips, o[1], o[2], o[3])
                        touched_t = True
                    else:
                        _, start, end, action, at, stretch, a, b = o
                        if action == "delete-trip":
                            stops, trips = brain.delete_trip(stops, trips, start, end, p)
                            touched_s = touched_t = True
                        else:
                            stops = brain.set_stop_edit(stops, start, end, action, p, at)
                            touched_s = True
                        if action == "move" and stretch:
                            for e in brain.stretch_edits(stops, start, end, p, a, b):
                                stops = brain.set_stop_edit(stops, e["start"], e["end"], "add", at={"lat": e["lat"], "lon": e["lon"]})
                                stops = [dict(x, trip=[start, end]) if (x["start"], x["end"]) == (e["start"], e["end"]) else x for x in stops]
                if touched_t:
                    tmp = T.with_suffix(".tmp")
                    tmp.write_text(json.dumps(trips, indent=1), encoding="utf-8")
                    tmp.replace(T)
                if touched_s:
                    tmp = S.with_suffix(".tmp")
                    tmp.write_text(json.dumps(stops, indent=1), encoding="utf-8")
                    tmp.replace(S)
        except Exception as e:
            print("batch failed:", repr(e), flush=True)
            return self.send(500, json.dumps({"error": str(e)}))
        print(f"batch {len(parsed)} ops saved", flush=True)
        threading.Thread(target=lambda: run_brain(lookup=False), daemon=True).start()
        return self.send(200, '{"ok":true}')

    def post_trip(self):
        try:
            d = self.read_json()
            start, end, mode = int(d["start"]), int(d["end"]), str(d.get("mode") or "")
            if end <= start or (mode and mode not in brain.MODES):
                raise ValueError("need start < end and mode in " + ", ".join(brain.MODES))
        except Exception as e:
            return self.send(400, json.dumps({"error": f"bad request: {e}"}))
        with lock:
            T = brain.TRIPS
            items = json.loads(T.read_text(encoding="utf-8")) if T.exists() else []
            items = brain.set_fix(items, start, end, mode)
            tmp = T.with_suffix(".tmp")
            tmp.write_text(json.dumps(items, indent=1), encoding="utf-8")
            tmp.replace(T)
        print(f"trip {start}-{end} → {mode or '(automatic)'}", flush=True)
        threading.Thread(target=lambda: run_brain(lookup=False), daemon=True).start()  # notes, in the background
        return self.send(200, '{"ok":true}')

    def post_stop(self):
        try:
            d = self.read_json()
            start, end, action = int(d["start"]), int(d["end"]), str(d.get("action") or "")
            if end <= start or action not in ("add", "remove", "move", "reset", "delete-trip"):
                raise ValueError("need start < end and action add, remove, move, reset or delete-trip")
            if action == "add" and end - start < 60:
                raise ValueError("a stop needs at least a minute")
            at = None
            if d.get("lat") is not None:
                at = {"lat": float(d["lat"]), "lon": float(d["lon"])}
                if not (-90 <= at["lat"] <= 90 and -180 <= at["lon"] <= 180):
                    raise ValueError("coordinates out of range")
        except Exception as e:
            return self.send(400, json.dumps({"error": f"bad request: {e}"}))
        try:
            ends = [{"lat": float(d[k]["lat"]), "lon": float(d[k]["lon"])} if d.get(k) else None for k in ("a", "b")]
            self.save_stop(start, end, action, at, bool(d.get("stretch")), *ends)
        except Exception as e:
            print("stop failed:", repr(e), flush=True)
            return self.send(500, json.dumps({"error": str(e)}))
        print(f"stop {start}-{end} → {action}", flush=True)
        threading.Thread(target=lambda: run_brain(lookup=False), daemon=True).start()
        return self.send(200, '{"ok":true}')

    def save_stop(self, start, end, action, at, stretch=False, a=None, b=None):
        with lock:
            S = brain.STOPS
            items = json.loads(S.read_text(encoding="utf-8")) if S.exists() else []
            p = brain.load_points()[0] if action in ("move", "delete-trip") or (action == "add" and not at) else None
            if action == "delete-trip":
                T = brain.TRIPS
                fixes = json.loads(T.read_text(encoding="utf-8")) if T.exists() else []
                items, fixes = brain.delete_trip(items, fixes, start, end, p)
                tmp = T.with_suffix(".tmp")
                tmp.write_text(json.dumps(fixes, indent=1), encoding="utf-8")
                tmp.replace(T)
            else:
                items = brain.set_stop_edit(items, start, end, action, p, at)
            if action == "move" and stretch:  # a trip you added over a time without data: stretch the stops around it
                for e in brain.stretch_edits(items, start, end, p, a, b):
                    items = brain.set_stop_edit(items, e["start"], e["end"], "add", at={"lat": e["lat"], "lon": e["lon"]})
                    items = [dict(x, trip=[start, end]) if (x["start"], x["end"]) == (e["start"], e["end"]) else x for x in items]
            tmp = S.with_suffix(".tmp")
            tmp.write_text(json.dumps(items, indent=1), encoding="utf-8")
            tmp.replace(S)

    def do_POST(self):
        if self.path.rstrip("/") == "/batch":
            return self.post_batch()
        if self.path.rstrip("/") == "/trips":
            return self.post_trip()
        if self.path.rstrip("/") == "/stops":
            return self.post_stop()
        if self.path.rstrip("/") != "/names":
            return self.send(404, '{"error":"not found"}')
        try:
            d = self.read_json()
            lat, lon = float(d["lat"]), float(d["lon"])
            name = " ".join(str(d.get("name", "")).split())[:60]
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError("coordinates out of range")
        except Exception as e:
            return self.send(400, json.dumps({"error": f"bad request: {e}"}))
        try:
            with lock:
                items = json.loads(MANUAL.read_text(encoding="utf-8")) if MANUAL.exists() else []
                here = {"lat": lat, "lon": lon}
                items = [m for m in items if hav(m, here) >= m.get("r", 150)]  # drop old name for this spot
                if name:
                    items.append({"name": name, "lat": round(lat, 6), "lon": round(lon, 6), "r": 150})
                tmp = MANUAL.with_suffix(".tmp")
                tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
                tmp.replace(MANUAL)  # atomic: never a half-written file
            print(f"named {lat:.5f},{lon:.5f} → {name or '(automatic)'}", flush=True)
            run_brain(lookup=False)  # fast; the 30-minute run does the OpenStreetMap lookups
            return self.send(200, PLACES.read_text(encoding="utf-8") if PLACES.exists() else "[]")
        except Exception as e:
            return self.send(500, json.dumps({"error": str(e)}))

    def log_message(self, fmt, *args):  # keep the log to the useful lines
        pass


if __name__ == "__main__":
    threading.Thread(target=every_30_min, daemon=True).start()
    port = int(os.environ.get("TRACES_PORT", 8090))
    print(f"traces api on :{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()

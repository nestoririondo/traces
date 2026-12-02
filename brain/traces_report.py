#!/usr/bin/env python3
"""
traces_report.py — how good are the automatic guesses of how you moved? Compares them with your
corrections (my-trips.json). Reads only, writes nothing:   python3 brain/traces_report.py

The guess is what the CURRENT algorithm says without any corrections, so run it again after changing
classify_legs(). You mostly correct mistakes, so the result is NOT the overall accuracy: trips you
left alone may be right, or just not looked at. The report keeps the two apart.
"""
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import traces_brain as b  # noqa: E402


def overlap(x, y):
    return max(0, min(x["end"], y["end"]) - max(x["start"], y["start"]))


def build(pts, raw, fixes, now):
    """One row per correction: what the algorithm says without it, and what the phone recorded."""
    stays = b.apply_stop_edits(b.find_stays(pts), b.load_json(b.STOPS, []))
    segs = b.timeline(pts, stays, now, raw, [])
    legs = [L for g in segs if g["type"] == "move" for L in g["legs"]]
    rows, seen = [], []
    for f in sorted(fixes, key=lambda f: f["start"]):
        guess, dist = Counter(), 0.0
        for L in legs:
            o = overlap(L, f)
            if o:
                guess[L["mode"]] += o
                dist += L["dist"] * o / (L["end"] - L["start"])
        sec = sum(guess.values())
        rs = [r for r in raw if f["start"] <= r["tst"] <= f["end"]]
        acts = Counter(a for r in rs for a in r["ma"])
        rows.append({"f": f, "guess": guess, "sec": sec, "kmh": dist / sec * 3.6 if sec else 0,
                     "dist": dist, "n": len(rs), "acts": acts,
                     "top": guess.most_common(1)[0][0] if guess else None})
        seen.append(f)
    # moving time no correction touches (a union: corrections could overlap)
    total = Counter()
    left = Counter()
    nleft = Counter()
    for L in legs:
        sec = L["end"] - L["start"]
        covered, last = 0, L["start"]
        for f in seen:
            s, e = max(f["start"], last), min(f["end"], L["end"])
            if e > s:
                covered, last = covered + e - s, e
        total[L["mode"]] += sec
        left[L["mode"]] += sec - covered
        nleft[L["mode"]] += covered < sec / 2
    return rows, total, left, nleft


def main():
    pts, raw = b.load_points()
    fixes = b.load_json(b.TRIPS, [])
    if not pts or not fixes:
        return print("Nothing to compare yet: correct some trips on the map first.")
    rows, total, left, nleft = build(pts, raw, fixes, int(time.time()))
    print("EACH CORRECTION")
    print(f"{'when':<17}{'min':>4}{'km':>6}{'km/h':>6}{'pts':>5}  {'guess':<7}{'you':<7}{'':<7}phone's motion sensor")
    for r in rows:
        f = r["f"]
        ok = "" if not r["top"] else "ok" if r["top"] == f["mode"] else "WRONG"
        print(f"{b.local(f['start']):%a %d %b %H:%M}".ljust(17)
              + f"{(f['end'] - f['start']) / 60:>4.0f}{r['dist'] / 1000:>6.1f}{r['kmh']:>6.1f}{r['n']:>5}  "
              + f"{r['top'] or '(none)':<7}{f['mode']:<7}{ok:<7}"
              + (", ".join(f"{a} {n}" for a, n in r["acts"].most_common()) or "-"))
    used = [r for r in rows if r["top"]]
    right = sum(r["top"] == r["f"]["mode"] for r in used)
    print(f"\nGuess right on {right} of {len(used)} corrected parts"
          + (f" ({len(rows) - len(used)} fall where no movement is detected now)" if len(used) < len(rows) else ""))

    print("\nCONFUSION in minutes (row = what you said, column = guess)")
    M = list(b.MODES)
    conf = defaultdict(Counter)
    for r in used:
        conf[r["f"]["mode"]].update(r["guess"])
    print("        " + "".join(f"{m:>7}" for m in M))
    for t in M:
        if conf[t]:
            print(f"{t:<8}" + "".join(f"{conf[t][m] / 60:>7.0f}" if conf[t][m] else "      ." for m in M))

    T, U = sum(total.values()), sum(left.values())
    good = sum(conf[m][m] for m in M)
    print(f"\nMOVING TIME  {T / 3600:.1f} h, {U / 3600:.1f} h ({U / max(1, T):.0%}) not corrected and not confirmed")
    print("  not checked, by guess: " + ", ".join(f"{m} {s / 60:.0f} min ({nleft[m]} legs)" for m, s in left.most_common() if s))
    print(f"  so overall accuracy is somewhere between {good / max(1, T):.0%} (all of those wrong) "
          f"and {(good + U) / max(1, T):.0%} (all of them right)")


if __name__ == "__main__":
    main()

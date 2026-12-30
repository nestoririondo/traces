import os, sys, unittest
from pathlib import Path
os.environ["TRACES_TZ"] = "Europe/Berlin"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "brain"))
import traces_brain as brain  # noqa: E402
import traces_modes as modes  # noqa: E402

T0 = 1_800_000_000
BER, MXP, BIO = (52.3621, 13.5131), (45.6392, 8.7226), (43.3041, -2.9067)
VITORIA, MIRANDA = (42.8467, -2.6727), (42.6865, -2.9469)


def pt(t, at, acc=10, ma=(), p=None):
    return {"tst": T0 + t, "lat": at[0], "lon": at[1], "acc": acc, "p": p, "ma": set(ma)}


def path(a, b, t0, t1, step=300, **kw):
    n = max(1, (t1 - t0) // step)
    return [pt(t0 + (t1 - t0) * i // n, (a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n), **kw)
            for i in range(n + 1)]


def legs(raw, fixes=()):
    return brain.classify_legs(raw, raw, [r["tst"] for r in raw], list(fixes))


def segments(raw, fixes=()):
    good = brain.good_points(raw)
    stays = brain.find_stays(good)
    return brain.timeline(good, stays, raw[-1]["tst"], raw, list(fixes))


class GroundModes(unittest.TestCase):
    def test_no_metro_where_no_metro_exists(self):
        raw = path(VITORIA, MIRANDA, 0, 1200, ma=["automotive"])
        raw[2]["acc"] = 1000
        g, = legs(raw)
        self.assertNotIn("metro", [g["mode"]] + g["alts"])

    def test_lost_gps_inside_a_metro_city_is_metro_without_asking(self):
        raw = path((52.4869, 13.4246), (52.5486, 13.3905), 0, 1500, ma=["automotive"])
        for r in raw[1:-1]:
            r["acc"] = 1200
        g, = legs(raw)
        self.assertEqual(g["mode"], "metro")
        self.assertFalse(g["ask"])

    def test_car_or_bus_on_a_road_asks(self):
        g, = legs(path((43.10, -2.30), (43.10, -2.05), 0, 1200, ma=["automotive"]))
        self.assertEqual(g["mode"], "car")
        self.assertIn("bus", g["alts"])
        self.assertTrue(g["ask"])

    def test_same_trip_as_one_you_corrected_is_not_asked_again(self):
        first = path(VITORIA, MIRANDA, 0, 1200, ma=["automotive"])
        back = path(MIRANDA, VITORIA, 90000, 91200, ma=["automotive"])
        fix = {"start": T0, "end": T0 + 1200, "mode": "bus", "exact": True}
        raw = first + back
        g, = brain.classify_legs(back, raw, [r["tst"] for r in raw], [fix], modes.learned([fix], raw))
        self.assertEqual((g["mode"], g["ask"]), ("bus", False))

    def test_your_correction_wins_and_is_never_asked(self):
        raw = path((43.10, -2.30), (43.10, -2.05), 0, 1200, ma=["automotive"])
        g, = legs(raw, [{"start": T0, "end": T0 + 1200, "mode": "train", "exact": True}])
        self.assertEqual((g["mode"], g["fixed"], g["ask"]), ("train", True, False))

    def test_slow_walk_with_a_rough_fix_stays_a_walk(self):
        raw = [pt(0, (42.6865, -2.9469)), pt(900, (42.6945, -2.9377), acc=1000),
               pt(1200, (42.6892, -2.9410), ma=["walking"])]
        g, = brain.classify_legs([raw[0], raw[2]], raw, [r["tst"] for r in raw], [])
        self.assertEqual(g["mode"], "walk")

    def test_round_trip_is_not_mistaken_for_an_earlier_short_walk(self):
        far, near = VITORIA, (42.6892, -2.9410)
        home = MIRANDA
        there = path(home, far, 90000, 91800, ma=["automotive"])
        trip = there + path(far, home, 91860, 93600, ma=["automotive"])
        raw = path(home, near, 0, 900, ma=["walking"]) + trip
        fix = {"start": T0, "end": T0 + 900, "mode": "walk", "exact": True}
        g, = brain.classify_legs(trip, raw, [r["tst"] for r in raw], [], modes.learned([fix], raw))
        self.assertEqual(g["mode"], "car")

    def test_metro_in_a_city_with_one_rough_fix_asks_with_several_it_does_not(self):
        for rough, ask in ((1, True), (3, False)):
            raw = path((52.4869, 13.4246), (52.5486, 13.3905), 0, 1500, ma=["automotive"])
            for r in raw[1:1 + rough]:
                r["acc"] = 1200
            g, = legs(raw)
            self.assertEqual((g["mode"], g["ask"]), ("metro", ask))

    def test_metro_is_found_although_you_walked_at_one_end(self):
        raw = path((52.4869, 13.4246), (52.5486, 13.3905), 0, 1500)
        for r in raw[1:4]:
            r["acc"] = 1200
        raw[-1]["ma"] = {"walking"}
        self.assertEqual(max(legs(raw), key=lambda g: g["dist"])["mode"], "metro")

    def test_cycling_with_lost_gps_in_a_metro_city_is_a_bike_but_asks(self):
        raw = path((52.4869, 13.4246), (52.5486, 13.3905), 0, 1500, ma=["cycling"])
        raw[2]["acc"] = 1200
        g, = legs(raw)
        self.assertEqual((g["mode"], g["ask"]), ("bike", True))
        self.assertIn("metro", g["alts"])

    def test_an_earlier_bike_ride_does_not_overrule_walking_now(self):
        a, b = (52.4880, 13.4360), (52.4869, 13.4246)
        old, now = path(a, b, 0, 300, ma=["cycling"]), path(a, b, 90000, 90900, ma=["walking"])
        raw, fix = old + now, {"start": T0, "end": T0 + 300, "mode": "bike", "exact": True}
        g, = brain.classify_legs(now, raw, [r["tst"] for r in raw], [], modes.learned([fix, fix], raw))
        self.assertEqual((g["mode"], g["ask"]), ("walk", False))

    def test_short_unsure_hops_are_not_asked(self):
        g, = legs(path((43.10, -2.300), (43.10, -2.291), 0, 240, step=120, ma=["automotive"]))
        self.assertFalse(g["ask"])

    def test_no_trip_is_reported_as_vehicle(self):
        for g in legs(path((43.10, -2.30), (43.10, -2.05), 0, 1200, ma=["automotive"])):
            self.assertIn(g["mode"], brain.MODES)


class WaitingForTheBus(unittest.TestCase):
    STATION, OUT, IN = (43.3172, -1.9768), (43.27, -2.35), (43.20, -2.02)

    def ride(self, wait_at, wait):
        """Along a road, then standing at wait_at, then away on another road."""
        t = 1200 + wait
        return path(self.IN, wait_at, 0, 1200, ma=["automotive"]) + [pt(1200 + wait // 2, wait_at)] + \
            path(wait_at, self.OUT, t, t + 1800, ma=["automotive"])

    def test_waiting_at_a_bus_station_splits_the_ride_and_favours_bus_but_asks(self):
        a, b = legs(self.ride(self.STATION, 900))
        self.assertEqual((a["mode"], b["mode"], b["ask"]), ("car", "bus", True))
        self.assertIn("car", b["alts"])

    def test_waiting_somewhere_else_changes_nothing(self):
        self.assertNotIn("bus", [g["mode"] for g in legs(self.ride((43.25, -1.93), 900))])

    def test_a_short_stop_at_the_station_changes_nothing(self):
        self.assertNotIn("bus", [g["mode"] for g in legs(self.ride(self.STATION, 120))])

    def test_hours_next_to_a_bus_stop_are_not_a_wait(self):
        raw = path(self.STATION, self.STATION, 0, 4 * 3600) + path(self.STATION, self.OUT, 14500, 16300, ma=["automotive"])
        ride = [r for r in raw if r["tst"] >= T0 + 14500]
        g, = brain.classify_legs(ride, raw, [r["tst"] for r in raw], [])
        self.assertEqual(g["mode"], "car")

    def test_a_wait_just_before_the_ride_counts(self):
        raw = path(self.STATION, self.STATION, 0, 900) + path(self.STATION, self.OUT, 960, 2760, ma=["automotive"])
        ride = [r for r in raw if r["tst"] >= T0 + 960]
        g, = brain.classify_legs(ride, raw, [r["tst"] for r in raw], [])
        self.assertEqual((g["mode"], g["ask"]), ("bus", True))

    def test_your_earlier_answer_beats_the_wait(self):
        raw = self.ride(self.STATION, 900)
        t = T0 + 2100
        earlier = [(raw[-1], next(r for r in raw if r["tst"] >= t), "train")] * 2
        g = brain.classify_legs(raw, raw, [r["tst"] for r in raw], [], earlier)[-1]
        self.assertEqual((g["mode"], g["ask"]), ("train", False))


class Flights(unittest.TestCase):
    def test_tracked_flight_keeps_its_distance_and_is_certain(self):
        raw = [pt(0, BER)] + path(BER, MXP, 60, 5000, ma=["automotive"]) + [pt(5300, MXP)]
        g = max(legs(raw), key=lambda g: g["dist"])
        self.assertEqual((g["mode"], g["ask"]), ("flight", False))
        self.assertGreater(g["dist"], 800_000)

    def test_silent_flight_between_airports_is_not_a_gap(self):
        raw = path(MXP, MXP, 0, 1200) + path(BIO, BIO, 6600, 7800)
        kinds = [(s["type"], s.get("mode")) for s in segments(raw)]
        self.assertIn(("move", "flight"), kinds)
        self.assertNotIn("gap", [k for k, _ in kinds])

    def test_long_wait_before_a_silent_flight_is_a_stop_at_the_airport(self):
        # good fixes until you wait, a rough one before take-off and one after landing
        raw = path(BIO, BIO, 0, 900) + [pt(6900, (43.3004, -2.8973), acc=1030),
                                        pt(15800, (52.3763, 13.5580), acc=7587)] + path(BER, BER, 16700, 18000)
        f, = [s for s in segments(raw) if s.get("mode") == "flight"]
        self.assertEqual((f["start"], f["end"]), (T0 + 6900, T0 + 15800))

    def test_gps_jump_there_and_back_is_not_a_flight(self):
        raw = path(VITORIA, VITORIA, 0, 600) + [pt(900, (44.2, -2.67))] + path(VITORIA, VITORIA, 1200, 1800)
        self.assertNotIn("flight", [g["mode"] for g in legs(raw)])

    def test_fast_without_airports_is_a_train_not_a_flight(self):
        g = max(legs(path((48.6, 3.0), (47.3, 4.2), 0, 2100, ma=["automotive"])), key=lambda g: g["dist"])
        self.assertEqual(g["mode"], "train")
        self.assertGreater(g["dist"], 150_000)

    def test_corrected_flight_times_win(self):
        raw = path(BER, BER, 0, 600) + path(BER, MXP, 660, 5600, ma=["automotive"]) + [pt(5900, MXP), pt(6500, MXP)]
        fix = {"start": T0 + 420, "end": T0 + 5800, "mode": "flight", "exact": True}
        f, = [g for g in legs(raw, [fix]) if g["mode"] == "flight"]
        self.assertEqual((f["start"], f["end"], f["ask"]), (T0 + 420, T0 + 5800, False))


class Gaps(unittest.TestCase):
    def test_unexplained_silence_asks_how_you_moved(self):
        raw = path(VITORIA, VITORIA, 0, 900) + path(MIRANDA, MIRANDA, 4500, 5400)
        gap, = [s for s in segments(raw) if s["type"] == "gap"]
        self.assertTrue(gap["ask"])
        self.assertIn("car", gap["alts"])
        self.assertNotIn("metro", gap["alts"])

    def test_answering_a_gap_turns_it_into_that_trip(self):
        raw = path(VITORIA, VITORIA, 0, 900) + path(MIRANDA, MIRANDA, 4500, 5400)
        segs = segments(raw, [{"start": T0 + 900, "end": T0 + 4500, "mode": "car", "exact": True}])
        self.assertNotIn("gap", [s["type"] for s in segs])
        self.assertIn("car", [s.get("mode") for s in segs])


if __name__ == "__main__":
    unittest.main()

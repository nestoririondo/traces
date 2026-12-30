#!/usr/bin/env python3
"""Rebuilds airports.csv and stations.csv in this folder from public lists (only needed to refresh them).

  python3 build_geo.py <OurAirports airports.csv> <Trainline stations.csv> <OpenStreetMap bus.csv>

Airports: https://ourairports.com/data/ (public domain).
Stations: https://github.com/trainline-eu/stations (ODbL 1.0), Europe only.
Bus stops: © OpenStreetMap contributors (ODbL 1.0), only the areas in BUS_AREAS. Get bus.csv from
https://overpass-api.de/api/interpreter with the query that `python3 build_geo.py` prints; add your own area there.
metro.csv is kept by hand: city, centre and how far (km) its metro / S-Bahn network reaches.
"""
import csv, sys
from pathlib import Path

HERE = Path(__file__).parent
RAIL_IDS = ("uic", "db_id", "renfe_id", "cercanias_id", "trenitalia_id", "obb_id", "cff_id", "atoc_id", "entur_id")

BUS_AREAS = ("52.33,13.08,52.68,13.77", "42.88,-3.25,43.47,-1.70")  # south,west,north,east


def bus_query():
    parts = "".join(f"nwr[amenity=bus_station]({a});node[highway=bus_stop]({a});" for a in BUS_AREAS)
    return f'[out:csv(::type,::lat,::lon,"amenity","highway";false;",")][timeout:120];({parts});out center;'


def write(name, rows):
    with (HERE / name).open("w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(sorted(set(rows)))
    print(name, len(set(rows)))


def main(airports, stations, bus):
    with open(airports, encoding="utf-8", newline="") as f:
        write("airports.csv", [(r["iata_code"], f"{float(r['latitude_deg']):.4f}", f"{float(r['longitude_deg']):.4f}")
                               for r in csv.DictReader(f)
                               if r["iata_code"] and r["scheduled_service"] == "yes" and r["type"].endswith("_airport")])
    with open(stations, encoding="utf-8", newline="") as f:
        write("stations.csv", [(f"{float(r['latitude']):.4f}", f"{float(r['longitude']):.4f}")
                               for r in csv.DictReader(f, delimiter=";")
                               if r["latitude"] and r["longitude"] and r["is_city"] != "t"
                               and any(r.get(k) for k in RAIL_IDS)])

    with open(bus, encoding="utf-8", newline="") as f:
        rows = [r for r in csv.reader(f) if len(r) == 5 and r[1]]
    at = lambda r: (f"{float(r[1]):.4f}", f"{float(r[2]):.4f}")
    write("bus_stations.csv", [at(r) for r in rows if r[3] == "bus_station"])
    write("bus_stops.csv", [at(r) for r in rows if r[4] == "bus_stop"])


if __name__ == "__main__":
    if len(sys.argv) == 4:
        main(*sys.argv[1:])
    else:
        print(__doc__, bus_query(), sep="\n")

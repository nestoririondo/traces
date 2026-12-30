# Traces

**Your own private map of where you've been.** Your phone sends its location to a small server you
run yourself; Traces turns the raw points into the story of your day: where you stopped, how you got
there, and the places that matter to you.

![A day trip by train from Lisbon to the beach at Cascais, dark theme](docs/screenshots/day-dark.jpg)

<sub>All screenshots show the built-in demo: a made-up week of "Alex" in Lisbon. No real person's data.</sub>

- 📍 **Stops and places.** Finds where you stayed, groups repeat visits into places, and names them:
  Home and Work from your habits, everything else from OpenStreetMap. Rename anything with a click.
- 🚲 **How you moved.** Splits every trip into legs: walk, bike, bus/tram, metro, train, car. Got one
  wrong? Correct it on the map and Traces remembers.
- 🗓️ **Day, week, month and places views** with a popover calendar, daily distance & 24h activity strips, a
  month heatmap, a searchable all-time places directory, and a draggable playback timeline.
- 🌗 **Light and dark**, five map styles, and a phone layout you can install as an app.
- 📝 **Markdown notes**: one per day, week and place, with `[[links]]`, ready for Obsidian.
- 🔒 **Private.** Runs in Docker on your own machine (a Raspberry Pi is enough). Nothing leaves it, except
  the coordinates of a stop sent once to OpenStreetMap to find its name, and you can turn that off.

<table>
<tr>
<td width="50%"><img src="docs/screenshots/day-light.jpg" alt="A Saturday by bike, light theme"><br><sub><b>Day</b>: a Saturday by bike, connected stops and legs</sub></td>
<td width="50%"><img src="docs/screenshots/playback-dark.jpg" alt="Playing back a day"><br><sub><b>Playback</b>: replay the day with the draggable timeline scrubber</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/week-dark.jpg" alt="Week view"><br><sub><b>Week</b>: daily distance chart, 24h strips, and trips by mode</sub></td>
<td><img src="docs/screenshots/month-light.jpg" alt="Month heatmap"><br><sub><b>Month</b>: mode share, activity calendar, and heatmap</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/places-light.jpg" alt="Places directory"><br><sub><b>Places</b>: searchable all-time directory with visit counts and time spent</sub></td>
<td><img src="docs/screenshots/themes-menu.jpg" alt="Theme and map style menu"><br><sub><b>Themes</b>: auto, light or dark, and five map styles</sub></td>
</tr>
</table>

<p align="center">
<img src="docs/screenshots/phone-dark.jpg" width="260" alt="Phone layout, dark">
&nbsp;&nbsp;
<img src="docs/screenshots/phone-light.jpg" width="260" alt="Phone layout, light">
</p>

---

## Try it in one minute (no phone needed)

You only need [Docker](https://docs.docker.com/get-docker/).

```sh
git clone https://github.com/nestoririondo/traces.git
cd traces
./demo/run.sh
```

Open **http://127.0.0.1:8085**: it's Alex's week in Lisbon, ending today. Click around, rename a
place, correct a trip, press play. Run `./demo/run.sh` again to reset it; `./demo/run.sh stop` when done.

The demo uses its own folder (`demo/data`) and port, so it never touches your real data.

---

## Set it up for yourself

### 1. Start the server

On the machine that will keep your history (a home server, a Raspberry Pi, a small VPS…):

```sh
git clone https://github.com/nestoririondo/traces.git
cd traces
./setup.sh
```

`setup.sh` creates `.env` (picking up your time zone), and starts everything. Open
http://127.0.0.1:8084: it says *No points yet* until your phone sends something.

### 2. Give it an address your phone can reach

Your phone has to reach the server from anywhere, not only at home. Pick one:

<details open>
<summary><b>Tailscale</b>: easiest, nothing is opened to the internet (recommended)</summary>

1. Install [Tailscale](https://tailscale.com/download) on the server and on your phone, and log in to
   both with the same account.
2. On the server:
   ```sh
   sudo tailscale serve --bg --https=443 http://127.0.0.1:8084
   ```
3. Your address is `https://<machine name>.<your tailnet>.ts.net` (shown by `tailscale serve status`).
</details>

<details>
<summary><b>Your own domain</b>: with a reverse proxy (Caddy, nginx, Traefik…)</summary>

Point your proxy at `127.0.0.1:8084`, with HTTPS. **Turn on the password first** (see
[Password](#password) below): without it, anyone who finds the address can see where you've been.
</details>

<details>
<summary><b>Home network only</b>: for trying it out</summary>

Set `TRACES_BIND=0.0.0.0` in `.env`, run `./setup.sh` again, and use `http://<server ip>:8084`.
The phone only sends points while it's on your Wi-Fi.
</details>

### 3. Connect your phone

Install **OwnTracks** ([iOS](https://apps.apple.com/app/owntracks/id692424691) ·
[Android](https://play.google.com/store/apps/details?id=org.owntracks.android)) and open its settings:

| Setting | Value |
|---|---|
| Mode | **HTTP** |
| URL | your address + `/pub`, e.g. `https://myserver.tail1234.ts.net/pub` |
| User ID / Device ID | anything, e.g. `me` and `phone` |
| Authentication | only if you set a password: the same user and password |

Tap the **publish** arrow. The point shows up on the map within seconds. 🎉

Leave OwnTracks in **Significant changes** mode: it's light on the battery and it's what Traces is tuned
for. **Move** mode gives more detailed routes at the cost of battery.

### 4. Optional extras

- **Exact arrivals and departures.** In the places list, tap *⤓ OwnTracks regions* and open the file with
  OwnTracks on your phone. Your named places become regions, and the phone reports exactly when you
  enter and leave them.
- **Notes in Obsidian.** Daily, weekly and place notes are written to `data/summaries/`. Sync or copy that
  folder into your vault (Syncthing, rsync, a cron job…). Set `TRACES_URL` in `.env` to your address and
  each daily note links back to that day on the map.

---

## Password

The map and `/pub` have no password by default, which is fine behind Tailscale or on a home network.
Anything reachable from the internet needs one:

1. Make a password hash:
   ```sh
   docker run --rm caddy:2-alpine caddy hash-password --plaintext 'your-password'
   ```
2. Put the user and the hash in `.env`, with every `$` in the hash doubled to `$$`:
   ```sh
   TRACES_AUTH_USER=me
   TRACES_AUTH_HASH=$$2a$$14$$…
   ```
3. In `Caddyfile`, remove the `#` in front of the three `basic_auth` lines.
4. Run `./setup.sh` again, and enter the same user and password in OwnTracks.

## Settings

Everything is in `.env`. Run `./setup.sh` again after a change.

| Name | Default | What it does |
|---|---|---|
| `TRACES_TZ` | your system's | Your time zone; decides where a day starts and ends |
| `TRACES_BIND` / `TRACES_PORT` | `127.0.0.1` / `8084` | Where the map listens |
| `TRACES_URL` | – | Your full address; used for "open on the map" links in the notes |
| `TRACES_USER` / `TRACES_DEVICE` | – | Which OwnTracks user/device to show; only needed if there is more than one |
| `TRACES_LOOKUP` | `1` | `0` = never ask OpenStreetMap for place names |
| `TRACES_LANG` | `en` | Language of those names, e.g. `pt,en` |
| `TRACES_UID` / `TRACES_GID` | yours | Owner of the files written in `data/` |

Fine-tuning (how long a stop must last, how near points must be, when a place counts as Home or Work…)
is at the top of `brain/traces_brain.py`, each value explained.

## Your data

Everything personal lives in `data/`, which git ignores. **Back up `data/`** and you can rebuild
everything else from this repo.

| Path | What |
|---|---|
| `data/store/` | Every point, as stored by the OwnTracks Recorder |
| `data/my-places.json` | Names you gave places |
| `data/my-stops.json` | Your manual stop additions, removals, and time edits |
| `data/my-trips.json` | Your corrections of how you moved |
| `data/places-state.json` | Names found on OpenStreetMap (each place is looked up only once) |
| `data/summaries/` | The Markdown notes: `daily/`, `weekly/`, `places/` |

The lists in `brain/geo/` ship with the app, so guessing how you moved sends nothing to anyone. Airports come from
[OurAirports](https://ourairports.com/data/) (public domain), stations from
[Trainline](https://github.com/trainline-eu/stations) (ODbL 1.0, Europe only), and bus stops from
© OpenStreetMap contributors (ODbL 1.0, only the areas set in `brain/geo/build_geo.py`; add yours there).

To update Traces: `git pull && ./setup.sh`.

## How it works

```
phone (OwnTracks) ──POST /pub──▶ viewer (Caddy, :8084) ──▶ recorder ──▶ data/store/
                                       │
browser ──── map page ◀────────────────┤
                       /brain/month ──▶ brain (Python) ──reads──▶ data/store/
                                                      ──writes─▶ data/places.json, data/summaries/
```

| Part | What it does |
|---|---|
| **recorder** | The official [OwnTracks Recorder](https://github.com/owntracks/recorder); stores what the phone sends |
| **brain** (`brain/`) | Plain Python, standard library only. Finds stops on the continuous stream of points (a night at home that crosses midnight is one stop), tells gaps in the data from staying put, splits trips into legs and guesses the mode (walk, bike, bus, metro, train, car, flight) from iOS motion activity, speed, lost GPS, airports, railway stations, which cities have a metro, and your earlier corrections. When it is not sure, the map asks you with one tap. Reruns every 30 minutes and whenever you rename or correct something |
| **viewer** (`viewer/`) | One HTML file, no build step: [MapLibre GL](https://maplibre.org) with [OpenFreeMap](https://openfreemap.org) tiles, served by Caddy |

Run the brain by hand: `python3 brain/traces_brain.py [--no-lookup]` (it reads `TRACES_DATA`, default
`./data`).

The demo data is made by `demo/make_demo.py` from street routes saved in `demo/routes.json`.

## License

[MIT](LICENSE). Map data © OpenStreetMap contributors.

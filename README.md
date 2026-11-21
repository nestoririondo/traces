# Traces

A private, self-hosted map of where you've been, fed by the [OwnTracks](https://owntracks.org) app on your phone.

- **Recorder**: the official OwnTracks Recorder stores every point your phone sends.
- **Brain**: a small Python service that turns those points into **stops**, **trips** (walk, bike, bus/tram,
  metro, train, car) and **places**. It names places by itself: Home and Work from your habits, everything else
  from OpenStreetMap. You can rename any place and correct any trip from the map.
- **Map**: a web page (also installable as a phone app) with a day, week and month view, a calendar, and a
  timeline you can play back.
- **Notes**: daily, weekly and per-place Markdown notes with `[[links]]`, ready for Obsidian or any notes app.

Everything runs in Docker on your own machine; a Raspberry Pi 3 is enough. Your location history never
leaves it, except for the coordinates of stops sent once per place to OpenStreetMap for a name (turn that
off with `TRACES_LOOKUP=0`).

## Quick start

You need Docker with the Compose plugin.

```sh
git clone https://github.com/nestoririondo/traces.git
cd traces
cp .env.example .env        # set at least TRACES_TZ
docker compose up -d
```

Open http://127.0.0.1:8084. It says *No points yet* until the phone sends something.

## Connect the phone

Install **OwnTracks** (iOS or Android) and in its settings set:

| Setting | Value |
|---|---|
| Mode | **HTTP** |
| URL | `https://<your address>/pub` (the address where the map is reachable, plus `/pub`) |
| User ID / Device ID | anything, for example `me` and `phone` |
| Authentication | on, with your user and password, if you set one up (see below) |

Tap the publish arrow: the point appears on the map within seconds. *Significant changes* mode is light on the
battery and is what the brain is tuned for; *Move* mode gives more detailed routes.

The phone has to reach the server from anywhere, not only at home. Pick one of these:

- **Tailscale (easiest, nothing open to the internet).** Install Tailscale on the server and the phone, then on
  the server: `sudo tailscale serve --bg --https=443 http://127.0.0.1:8084`. Your address is
  `https://<machine>.<tailnet>.ts.net`.
- **Your own domain + reverse proxy** (Caddy, nginx, Traefik…) pointing at `127.0.0.1:8084`. Turn on the
  password first (next section).
- **Home network only:** set `TRACES_BIND=0.0.0.0` and use `http://<server ip>:8084/pub`. Points are only
  sent while the phone is on your Wi-Fi, so this is only good for trying it out.

## Opening it to the internet

The map and `/pub` have **no password by default**, which is fine behind Tailscale or on your home network.
Anything reachable from the internet needs one:

```sh
docker run --rm caddy:2-alpine caddy hash-password --plaintext 'your-password'
```

Put the user and the printed hash in `.env`, with every `$` in the hash doubled to `$$` (Docker Compose
needs that):

```sh
TRACES_AUTH_USER=me
TRACES_AUTH_HASH=$$2a$$14$$…
```

Then remove the `#` in front of the three `basic_auth` lines in `Caddyfile` and run `docker compose up -d`.
Enter the same user and password in the OwnTracks app.

## Settings

All in `.env` (see `.env.example`):

| Name | Default | What it does |
|---|---|---|
| `TRACES_TZ` | `UTC` | Your time zone; decides where a day starts and ends |
| `TRACES_BIND` / `TRACES_PORT` | `127.0.0.1` / `8084` | Where the map listens |
| `TRACES_URL` | – | Full address of the map; used for "open on the map" links in the notes |
| `TRACES_USER` / `TRACES_DEVICE` | – | Which OwnTracks user/device to show; only needed if there is more than one |
| `TRACES_LOOKUP` | `1` | `0` = never ask OpenStreetMap for place names |
| `TRACES_UID` / `TRACES_GID` | `1000` | Owner of the files the brain writes in `data/` (`id -u`, `id -g`) |

The fine-tuning (how long a stop must last, how close points must be, when a place counts as Home or Work…)
is at the top of `brain/traces_brain.py`, each value explained.

## Your data

Everything personal lives in `data/`, which git ignores:

| Path | What |
|---|---|
| `data/store/` | Every point, as stored by the OwnTracks Recorder |
| `data/my-places.json` | Names you gave places on the map |
| `data/my-trips.json` | Your corrections of how you moved |
| `data/places-state.json` | Names found on OpenStreetMap (so each place is looked up only once) |
| `data/summaries/` | The Markdown notes: `daily/`, `weekly/`, `places/` |

Back up `data/` and you can rebuild everything else from this repo. To read the notes in Obsidian, sync or
copy `data/summaries/` into your vault (for example with Syncthing, rsync or a cron job).

### Named places as OwnTracks regions

The *⤓ OwnTracks regions* link in the places list downloads your named places as a `.otrw` file. Open it on
the phone with OwnTracks: the phone then reports exactly when you arrive at and leave each place, which makes
stops more precise.

## How it works

```
phone (OwnTracks) ──POST /pub──▶ viewer (Caddy, :8084) ──▶ recorder ──▶ data/store/
                                       │
browser ──── map page ◀────────────────┤
                       /brain/month ──▶ brain (Python) ──reads──▶ data/store/
                                                      ──writes─▶ data/places.json, data/summaries/
```

- `brain/traces_brain.py` does all the analysis: stops on the continuous stream of points (a night at home
  that crosses midnight is one stop), gaps where the phone was silent, trip legs and how you moved, places and
  their names, and the notes. Run it by hand with `python3 brain/traces_brain.py [--no-lookup]`.
- `brain/traces_api.py` serves the analysis to the page and saves your renames and corrections. It reruns the
  brain every 30 minutes (`TRACES_EVERY` seconds), so no cron job is needed.
- `viewer/index.html` is the whole page: MapLibre GL with OpenFreeMap tiles, no build step.

Only Python's standard library is used, so the brain runs in the plain `python:3.13-alpine` image.

## License

[MIT](LICENSE)

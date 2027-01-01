# Toontown: Anywhere Bots

<<<<<<< HEAD
> **Credit where it's due.** This project is a complete merge of two creations:
>
> - **[Toontown: Anywhere](https://github.com/lPuffyy/toontown-anywhere)** by **lPuffyy** — the browser client
>   (Panda3D compiled to WebAssembly) and the Dockerized whole-server stack that form this project's base.
> - **[Toontown: Classic Bots](https://github.com/DaffyDabz/toontown-classic-bots)** by **DaffyDabz** — the
>   ~420 bot toons and the bot AI process, merged in from the classic-bots side.
>
> Both projects are themselves built on **[Open Toontown](https://github.com/open-toontown/open-toontown)**,
> the open-source preservation of Disney's Toontown Online (sv1.0.47.38).
>
> **The two projects were merged completely by AI** — an AI agent (OpenHands) performed the full merge, the
> conflict resolution and the integration work described below. **Humans were used only to test that the game
> runs**: no human wrote or reviewed the merged code, line by line.
=======
**Play it in a web browser** — iPhone, iPad, Android and PC, free. Locally it is
<http://localhost:7382/>; put it behind a reverse proxy to serve it on your own domain.
>>>>>>> elsewhere/master

## What is this

<<<<<<< HEAD
A fork of [Open Toontown](https://github.com/open-toontown/open-toontown) made to run the game in a web browser.
This repository merges the two projects above into one server, on branch `master`:
=======
- **[Toontown: Anywhere](https://github.com/lPuffyy/toontown-anywhere)** — the base. The whole server in one Docker image and a
  client that runs in a browser (Panda3D compiled to WASM).
- **[toontown-classic-bots](https://github.com/DaffyDabz/toontown-classic-bots)** — the bot toons and the bot AI processes,
  merged in so the streets have life in them.
>>>>>>> elsewhere/master

- **[Toontown: Anywhere](https://github.com/lPuffyy/toontown-anywhere)** (lPuffyy) — **the base**. The whole server in one
  Docker image (Astron, UberDOG, districts, WebSocket bridge, sign-in service, nginx) and a client that runs in a
  browser (Panda3D → WASM via pygbag).
- **[Toontown: Classic Bots](https://github.com/DaffyDabz/toontown-classic-bots)** (DaffyDabz) — the bot side. Its
  `toontown/bots/` package (the ~420-toon pool and the bot AI process) was merged in whole, so the streets have life
  in them: the bots walk, socialize, battle, level up and play like real players.

<<<<<<< HEAD
## What exactly changed in the merge

Everything below is on `master`.

**Merged in from classic-bots (DaffyDabz):**

- The complete `toontown/bots/` package: the bot pool (~480-entry registry in `databases/bots.json`, 480 bot toons
  with their own Astron accounts and avatars in `databases/astrondb/`), their walk maps and activity code, and the
  `BotAIStart` process that runs them like real players.
- `docker/run.sh` now starts the bot AI after the districts are up (its own channel range, 404000000), and the
  Astron database was moved onto the `/ot/data` volume so toons and accounts survive container rebuilds; the
  database is seeded from `databases/` on first start.
- `etc/Configrc.prc` gained the bot-pool keys (pool size, registry path).
- `web/build_code_zip.py` ships the merged tree to the browser client, including the bots' code and their walk-map
  data, so the client bundle matches the server.

**Integrated by AI after the merge (the real conflict was the friend/presence protocol):**

- **Friend/presence protocol port** — the one genuine merge conflict. Classic-bots' bots
  talked to `TTFriendsManager` (doId 4666), which the anywhere base had replaced with `ToonPresence` (doId 4730,
  whose `avatarOnline`/`avatarOffline` take a district name plus friend lists instead of an account id).
  `BotAIRepository.py` and `BotToon.py` were ported to the new protocol, and the last piece of classic-bots code
  left inside a base file (a treat-phrase hook in `DistributedToonAI.py`) was removed — everything outside
  `toontown/bots/` is stock toontown-anywhere.
- **Moderator panel fix** — the `/mod` panel read the baked-in seed database instead of the live one,
  so accounts and toons created after first start never showed up; it now reads `/ot/data`. Also fixed an
  "in battle" tag that was true for every toon (a uint32 `battleId` defaults to 0).
- **Docs and data hygiene** — README/docker-README refreshed for this
  fork, `gameconfig.json` reduced to an empty file (its keys had no consumers), and the carried-over test accounts
  dropped from the seed `accounts.json` so a fresh deploy starts clean (new accounts are created on first login).
- **Kept in step with the base** — this fork tracks [Toontown: Anywhere](https://github.com/lPuffyy/toontown-anywhere)
  and pulls its updates in: the latest sync brings the upstream web-client stability work (WebGL context restore on
  tab return, modifier-key release on blur, touch-pointer guards after a WASM fault, vorbis/music out-of-memory
  handling, lower startup memory for iPhone 7 and legacy iOS, and releasing decoded textures that are never drawn).

The base projects' own features carry over untouched: the browser client and its install flow, `otpy` (the
pure-Python replacement for the compiled `libotp`/`libtoontown`, so the game runs on a plain Linux server and in a
browser), Astron compatibility, the server-side friend manager, cross-district friends, invasions, the Districts
page, fishing and quest fixes, and the removal of the Disney classic characters. Parts of the estate, house and
catalog code are adapted from [Toontown Infinite](https://github.com/TT-Infinite-Archive/source) (AGPL-3.0, see
[NOTICE.md](NOTICE.md)).
=======
- **A Docker image of the whole server**: Astron, the UberDOG, three districts, a bot AI process per district, a WebSocket bridge,
  a sign-in service and nginx.
- **[`otpy`](otpy)**: a pure-Python replacement for the compiled `libotp` and `libtoontown`, so the game runs on a plain Linux
  server and in a browser.
- Astron compatibility, a server-side friend manager, cross-district friends, invasions, the Districts page, fishing and quest fixes.
- The Disney classic characters are removed.
- Parts of the estate, house and catalog code are adapted from [Toontown Infinite](https://github.com/TT-Infinite-Archive/source) (AGPL-3.0, see [NOTICE.md](NOTICE.md)).
>>>>>>> elsewhere/master

**Based on Toontown Infinite** — <https://github.com/TT-Infinite-Archive/source>

## Run the server

You need [Docker](https://docs.docker.com/get-docker/) and a copy of the game's **resources**: the art, sound and DNA files, about
**890 MB**. They are Disney's, so they are not in this repository and are not baked into the image — you mount them. The
[open-toontown/resources](https://github.com/open-toontown/resources) repository has them. The folder you mount must have `phase_3`,
`phase_4` and the rest directly inside it.

```
docker run -d --name toontown-anywhere-bots --restart unless-stopped -p 7380:80 \
  -v /srv/ot/resources:/ot/src/resources:ro \
  -v /srv/ot/databases:/ot/src/astron/databases \
  -v /srv/ot/data:/ot/data \
  toontown-anywhere-bots:latest
```

Or with Compose: put the three folders next to [`docker-compose.yml`](docker-compose.yml) at the repo root and run
`docker compose up -d --build` from there.

Wait about two and a half minutes. The server is ready when `data/logs/ai1.log`, `ai2.log` and `ai3.log` each end with `Done.`,
and `data/logs/bots-toon_valley.log` (plus `bots-giggle_grove.log` and `bots-silly_meadow.log`) shows the bots logging in. Only
port 80 inside the container is published; do not publish Astron's own ports.

To build the image yourself: `docker build -f docker/Dockerfile -t toontown-anywhere-bots .`

### Serving it on your own domain

The client works out its own address from the page it was loaded from, so a reverse proxy only has to forward everything —
the `/ws` WebSocket upgrade included, which nginx inside the container already serves. There is no host to configure:

```nginx
location / {
    proxy_pass http://127.0.0.1:7382;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header Upgrade $http_upgrade;      # the game needs the WebSocket upgrade
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 3600s;                    # a long-idle toon should not be dropped
}
```

More (mounts, staff accounts, sign-in, the bots, what is inside the image): [docker/README.md](docker/README.md).

## The moderator panel: `/mod`

Sign in with an account marked `admin` in `data/users.json`. Nine tabs:

| Tab | What it does |
|---|---|
| **Online** | Who is playing, in which district, and how many. The per-district counts here are what the bots are measured against. |
| **Bots** | The bot population — see below. |
| **Reports** | Player bug reports. |
| **Names** | Typed toon names waiting for approval, and the blocked-word list. |
| **Chat** | Message everyone, or send one player a notification. |
| **Accounts** | Accounts, access levels and bans. |
| **Events** | Push notifications. Players subscribe to the kinds they want, so a message only reaches those who picked it; saved messages can be re-sent. |
| **Bans & activity** | The ban list and what accounts have been doing. |
| **Server** | Rebuild the client packs, run a full server update, and see when it last ran. |

### The Bots tab

Each district runs its **own bot process**, and the panel drives all three through `/ot/data/bots-districts.json`. The bot
processes re-read that file when it changes, so an edit applies without a restart.

| Setting | What it does |
|---|---|
| a district's **number** | That district's requested population (1–600) |
| a district's **box** | Whether it spawns at all |
| **World cap** | The total across every district (1–2000), divided between the districts that count |
| **Bot spawning** | `Always` — split by what is requested · `Auto` — split by who is online · `Idle` — as Auto, but stops when nobody is on · `Off` — no bot spawns |

> **Recommended: a world cap of 600, and no district above 300.** The panel accepts more — 600 per district, 2000 for the
> world — but past that the odd things start: three single-threaded bot processes compete for the CPU, a district takes
> tens of seconds to fill at 15 logins a second, and toons crowd the streets. 600 across three districts is the default
> because it is where the streets look busy without the server or the client noticing.

`Auto` and `Idle` read the panel's own `online-<district>.json` files to find out who is where, because a bot process only sees
its own district. **An unoccupied district spawns nothing under either** — which is the point: one player in one district gets
that district's full request while the other two stay empty.

To see what a district is actually doing, read `data/run/<district>/bots-status.json`. It carries `spawnMode`, `worldCap`,
`capShare`, `occupied`, `fillQuota` and `assigned`, so "why is this district at N" is answerable from the file rather than from
the code. `data/mod/online-all.json` gives every district's count in one place.

## Play

The browser client, and the scripts that build its download packs from your resources, are in this repository's [`web/`](web)
folder. Run `python3 web/build_code_zip.py` after changing the game code or a `.dc` file, so the client's pack matches the server.

## License and credits

Open Toontown is the work of its contributors. The two projects merged here — **Toontown: Anywhere** by **lPuffyy**
and **Toontown: Classic Bots** by **DaffyDabz** — are both BSD 3-Clause; this fork adds the merge and integration
work on top. See [LICENSE](LICENSE). Panda3D files in `docker/overlay` keep their own license
(`docker/overlay/LICENSE-Panda3D.txt`).

## AI disclosure

<<<<<<< HEAD
The complete merge of the two base projects, and the integration work described above, was done by AI: an OpenHands
agent performed it under the direction of the project owner, who tested that the game runs. Commits that include
AI-written changes carry a `Co-Authored-By` line.
=======
Parts of this fork's code, tooling and documentation were written with the help of an AI agent working under the direction of the
project owner, who reviews and tests the changes before they go live. Commits that include AI-written changes carry a
`Co-authored-by` line naming the agent; older commits do not.
>>>>>>> elsewhere/master

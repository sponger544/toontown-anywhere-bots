# AGENTS.md

Notes for any agent working in this repository.

## What this is

**Toontown: Anywhere Bots** — a fork of Open Toontown (Disney's Toontown Online, sv1.0.47.38) that merges two projects:

- **[lPuffyy/toontown-anywhere](https://github.com/lPuffyy/toontown-anywhere)** — the base. Whole server in one Docker image,
  plus a browser client (Panda3D → WASM via pygbag).
- **[DaffyDabz/toontown-classic-bots](https://github.com/DaffyDabz/toontown-classic-bots)** — the ~420 bot toons and the bot AI
  process, merged in. The anywhere base is the parent; bots are the merged-in side. The merge and all integration work
  were done by AI; humans only tested that the game runs.

One repo, one history, branch `master`. Remote: `git.lbundo.com/AI/toontown-anywhere-bots`.
No deploy directory exists yet; when one is created, use `/opt/containers/toontown-anywhere-bots`
(container `toontown-anywhere-bots`, host port **7380** — runtime root `/ot`).
Docker runs through `sg docker -c "…"` on this host.

## Layout

| Path | What it is |
|---|---|
| `toontown/`, `otp/`, `otpy/` | Game code. `otpy` is the pure-Python stand-in for the compiled `libotp`/`libtoontown`. |
| `toontown/bots/` | The bot pool (from classic-bots) + `BotAIStart`, launched by `docker/run.sh`. |
| `astron/` | Astron config + the seed database (`astron/databases`, Git LFS). The binary is built in the image. |
| `docker/` | `Dockerfile`, `run.sh`, `nginx.conf`, `auth_service.py`, `wsbridge.py`, `discord_status.py`, `overlay/`. |
| `docker-compose.yml` | Compose file at the repo root (build context `.`, Dockerfile `docker/Dockerfile`). |
| `web/` | The browser client: `ot_server.py`, `bridge_ot.py`, `make_ot_packs.py`, `build_code_zip.py`, `root/_packs/*` (Git LFS). |
| `etc/` | `Configrc.prc`, `live.prc`, `otp.dc`, `toon.dc` — the data-class files. |

## Build / run / deploy

```sh
# build + deploy from a checkout of this repo (compose file at the root):
sg docker -c "docker compose up -d --build"

# client pack, after ANY change to game code or a .dc file
python3 web/build_code_zip.py            # add --check to diff without writing
```

The build compiles Astron from source and takes several minutes; the three districts then start one after another
(~2.5 min total). `data/logs/ai1..ai3.log` each ending with `Done.` means a district is up; `bots.log` shows the bots logging in.

**`resources/` is not in the repo** — Disney's art/sound/DNA, mounted at `/ot/src/resources` (a symlink to
`/usr/lib/toontown-classic-bots/resources` on this host). `run.sh` exits with a message if `phase_3` is missing.

## The bots: one process per district, one world cap

`docker/run.sh` starts **three bot processes** (`BotAIStart`), one per district, each owning exactly one district by
`--district-id` / `--district-name`. That split exists because the bot tick is single-threaded and three districts'
pools in one process shared one budget — enabling a second district made the player's own toons slower.

**The `/mod` panel drives everything** (`/ot/data/bots-districts.json`, re-read by mtime, so an edit applies live):

| Field | Meaning |
|---|---|
| `districts.<name>.count` | That district's requested population (validated 1–600) |
| `districts.<name>.enabled` | Whether the district spawns at all |
| `cap` | The **world** total, across every district (validated 1–2000) |
| `idle` | The spawn mode — see below |

`capShare()` = `cap ÷ (districts that count)`, then `min(quota, capShare)` per district. `CAP_FLOOR` (300 = half the
*default* cap) rescues a deliberately tiny cap when fewer than 3 districts count; it must **not** fire at an ordinary
cap, or it masks the split.

**Spawn modes** (`idle` in the file; the keys were renamed so a saved config does not silently change meaning):

| Mode | Divisor | Behaviour |
|---|---|---|
| `always` | districts *requested* | Splits by what is requested; who is online is irrelevant |
| `auto` | districts **occupied ∩ requested** | An unoccupied district spawns nothing |
| `idle` | as `auto` | Plus: the whole population stops when `__playing` is off |
| `off` | — | No bot spawns |

Occupancy is **read**, not known: a bot process sees its own district's players and nothing else, so it reads
`/ot/data/mod/online-<district>.json` (written by each district AI). Those files list every toon the district holds —
**including bots**, which answer `isPlayerControlled` too — so a real player is a toon with `avId < bot-do-id-floor`.

**Three things that cost time to learn:**

- **`bot-cap` is per process.** 1650 meant 4950 allowed world-wide; the panel's `cap` is the real total.
- **The quota must be enforced every tick**, not only when the config changes. The release loop used to sit inside a
  changed-only branch, so `capShare` read 0 and nothing was logged out.
- **A district only fills bots it OWNS.** `BotToon.activate()` returns straight to `offline` when `districtId` is
  None — it will not send a None parent to the stateserver — so the fill loop offering a spare "sent" a bot that
  never appeared: **4545 fill arrivals against 21 present**, and the population sat at a tenth of its request. The
  candidate list must be `b.districtId == districtId`, not `in (None, districtId)`.

Two more that produced confident wrong answers:

- **`__assignDistrict` existed TWICE.** The quota-based one was shadowed by a per-`avId` one further down, so the
  first never ran — Python allows a duplicate method name silently. The shadowing one handles both forms (no
  argument = every unassigned bot, an avId = that bot), so the dead copy is now deleted.
- **`docker compose up --build` served a stale image** more than once (cached `COPY` layer). Confirm with
  `docker exec toontown-elsewhere md5sum /ot/src/toontown/bots/BotDirector.py` before debugging code.

**Measuring CPU here misled twice.** `/proc` jiffies over a window, divided wrongly, gave "29.5 cores of 16"
(saturated) when the truth was 2.0 (13%) — and `loadavg 3.36/16 = 21%` agreed with the operator's Proxmox reading.
Cross-check a CPU number against `loadavg` before believing it.

## Upstream

`lPuffyy/toontown-anywhere` is the base and is still active. **There is no shared git ancestor** — our merge
`2db8c7e` has no parents — so pulling upstream is a *file-level* compare, not `git merge`:

```sh
git clone --depth 60 https://github.com/lPuffyy/toontown-anywhere.git /tmp/up
diff /tmp/up/web/game/main.py web/game/main.py      # and tta-ui.js, tta-audio.js, webaudio.py
```

**Taken at `45da364`** (upstream HEAD `3e2ebd1`, PR #65): WebGL context restore + post-restore draw verification,
`pagehide` guarded with `!e.persisted`, undrawn-texture release with `allow-incomplete-render 0`, `tightMem`/`fmt16`
for low-RAM iPhones, modifier keys released on blur, and the vorbis/music OOM cleanups. Of the 19 files upstream had
moved, those four were the only ones that differed — `ops/`, `index.html`, `webui.py` and `patch_web.py` already matched.

**Two artifacts must be rebuilt after a game-code change, and both go stale silently:**

| Artifact | Rebuild | Carries |
|---|---|---|
| `web/root/_packs/_code.zip` | `python3 web/build_code_zip.py` (`--check` to diff) | the game tree the pygbag client boots from |
| `web/root/game.tar.gz`, `web/_play/game.tar.gz` | re-tar from `web/game/` (no pygbag on this host) | `assets/main.py`, `assets/webaudio.py`, `hud.py`, `webui*.py`, `xmlshim.py` |

`web/root/` and `web/_play/` hold **copies** of `tta-ui.js` / `tta-audio.js` that the page actually loads —
`patch_web.py` only writes into `build/web`, so those copies must be synced by hand. All four `tta-ui.js` copies
should share one md5.

## Gotchas that have bitten us

- **A `.dc` change alters the server hash.** Editing `etc/toon.dc` or `etc/otp.dc` changes the hash the client checks, so the
  client bundle must be rebuilt (`web/build_code_zip.py`) or the client fails to connect with a hash mismatch.
- **The seed database is LFS.** `astron/databases/**` and `web/root/_packs/*.zip` are Git LFS. A plain clone gives pointer
  files; run `git lfs pull` or the client/server seed silently breaks.
- **`GAMEDB` in `docker/auth_service.py` must point at the live volume**, not the seed tree. It is `/ot/data` (line ~254);
  pointing it at `/ot/src/astron/databases` makes `/mod` and account lookup read stale seed data and report "no toons".
- **`battleId` is a uint32 that defaults to `0`.** Truth-test it (`bool(getattr(toon,'battleId',0))`), never `>= 0`, or every
  toon counts as "in battle" (this was the `/mod` panel's 263/263 bug).
- **Astron's client protocol is little-endian**; the 2013 client's dc hash for `etc/toon.dc` + `etc/otp.dc` is `0x4041fa63`.
- **BotAI needs `etc/Configrc.prc` loaded before the generated `docker-bots.prc`**, or it dies with `KeyError: 'FriendManager'`.
- **`docker compose up --build` can serve a STALE image.** It reuses a cached `COPY` layer, so edited
  `docker/auth_service.py`, `mod.html` or `run.sh` silently stay out. Use `build --no-cache`, then confirm with
  `docker exec toontown-elsewhere md5sum /ot/auth_service.py` against the deploy checkout before debugging code.
- **The browser caches the client pack.** nginx sent an `ETag` with no `Cache-Control`, so a deploy left the client
  running the old bundle — "No districts available" and a white screen that a hard refresh fixed. `nginx.conf` now
  sends `no-cache, must-revalidate` at the server block; a 304 still costs ~2 ms.
- **Verify through the `/mod` panel, not `bots-status.json`.** The status file reports what a bot process *believes*;
  `online-<district>.json` reports what the district AI actually holds. They disagreed for several rounds — the status
  file said 200 per district while the panel showed every toon in one hood.
- **The container image has no `ps` or `pgrep`.** Find a pid by scanning `/proc/*/cmdline`.
- **Deploy-dir files can be root-owned.** Editing files under `/opt/containers/**` may need `sudo`.

## Conventions

<<<<<<< HEAD
- Keep commits small and working; a deploy directory, if one is made, is a sibling checkout, not a submodule —
  sync changed files across.
- `data/` at the deploy root holds live state (`accounts.json`, `astrondb/`, `logs/`, `backups/`) and is not in
  version control; `databases/` is the seed that gets copied onto the data volume on first start. **Keep the seed
  `accounts.json` in step with reality** — a stale seed entry made a returning player land on an empty account.
=======
- Keep commits small and working; the deploy dir is a sibling checkout, not a submodule — sync changed files across.
- **Rollback points:** `known-good-before-occupancy-split` (world cap + idle selector, verified) and
  `backup-pre-district-split` (before the per-district process split). Data snapshots live in
  `/ot/data/backups/`: `known-good-before-occupancy.tgz`, `pre-district-split.tgz`. Restore both together — a git
  rollback alone does not bring back the toons.
- Diagnostics live in `/ot/data/run/<district>/bots-status.json`: `spawnMode`, `worldCap`, `capShare`, `occupied`,
  `fillQuota`, `assigned`, plus `online-all.json` in `/ot/data/mod/` for every district at once. Read those before
  reasoning from code — "the cap isn't respected" took many rounds because the inputs were not visible. The
  exploratory probes (`fillCandidates`, `fillBudget`, `botStates`, `countsShape`, …) were removed once the cause was
  found; `arrivals`/`departures` (counted by reason) are the cheapest way to see a fill that sends but never lands.
- `docker/data/` holds live state (`accounts.json`, `astrondb/`, `logs/`, `backups/`) and is gitignored; `docker/databases/`
  is the seed that gets copied onto first start. **Keep the two `accounts.json` mappings in step** — a stale seed entry made a
  returning player land on an empty account.
>>>>>>> elsewhere/master
- Secrets come from env vars only; never commit them.
- Don't add documentation files for changes unless asked; update `README.md` / `docker/README.md` / this file instead.
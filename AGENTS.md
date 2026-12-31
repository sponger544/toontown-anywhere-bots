# AGENTS.md

Notes for any agent working in this repository.

## What this is

**Toontown: Elsewhere** — a fork of Open Toontown (Disney's Toontown Online, sv1.0.47.38) that merges two projects:

- **[lPuffyy/toontown-anywhere](https://github.com/lPuffyy/toontown-anywhere)** — the base. Whole server in one Docker image,
  plus a browser client (Panda3D → WASM via pygbag).
- **[DaffyDabz/toontown-classic-bots](https://github.com/DaffyDabz/toontown-classic-bots)** — the ~420 bot toons and the bot AI
  process, merged in. The anywhere base is the parent; bots are the merged-in side. The merge and all integration work
  were done by AI; humans only tested that the game runs.

One repo, one history, branch `master`. Remote: `git.lbundo.com/AI/toontown-classic-bots`.
No deploy directory exists yet; when one is created, use `/opt/containers/toontown-classic-bots`
(container `toontown-classic-bots`, host port **7383** — 7382 is taken by the elsewhere deploy — runtime root `/ot`).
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
- **The container image has no `ps` or `pgrep`.** Find a pid by scanning `/proc/*/cmdline`.
- **Deploy-dir files can be root-owned.** Editing files under `/opt/containers/**` may need `sudo`.

## Conventions

- Keep commits small and working; a deploy directory, if one is made, is a sibling checkout, not a submodule —
  sync changed files across.
- `data/` at the deploy root holds live state (`accounts.json`, `astrondb/`, `logs/`, `backups/`) and is not in
  version control; `databases/` is the seed that gets copied onto the data volume on first start. **Keep the seed
  `accounts.json` in step with reality** — a stale seed entry made a returning player land on an empty account.
- Secrets come from env vars only; never commit them.
- Don't add documentation files for changes unless asked; update `README.md` / `docker/README.md` / this file instead.
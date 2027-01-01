#!/bin/sh
# Open Toontown, everything in one container: Astron, UberDOG, three districts, the web bridge, the sign-in service, nginx and nightly backups.
if [ ! -d /ot/src/resources/phase_3 ]; then
  echo "The game's resources are missing: mount your resources folder (with phase_3, phase_4 and the rest) at /ot/src/resources" >&2
  exit 1
fi
mkdir -p /ot/data/phone_logs /ot/data/backups /ot/data/logs /ot/data/run /ot/data/astrondb /ot/src/astron/logs
# first start: seed the Astron database (the bot pool's registry and its toons, plus an
# empty accounts.json — new accounts are created on first login) onto the
# data volume, so toons/accounts survive container rebuilds and the bot pool has somewhere to put its toons
if [ ! -f /ot/data/astrondb/100000001.yaml ] && [ -f /ot/src/astron/databases/astrondb/100000001.yaml ]; then
  cp -r /ot/src/astron/databases/astrondb/. /ot/data/astrondb/ 2>/dev/null
  cp /ot/src/astron/databases/accounts.json /ot/data/accounts.json 2>/dev/null
  cp /ot/src/astron/databases/bots.json /ot/data/bots.json 2>/dev/null
fi
[ -f /ot/data/users.json ] || echo '{"open_registration": true, "users": {}}' > /ot/data/users.json
chmod 666 /ot/data/users.json
L=/ot/data/logs
# the services write their own log files (so they survive in the data folder); show them in `docker logs` / the Zima's Logs tab too
for f in auth bridge discord astron ud ai1 ai2 ai3 bots client; do touch $L/$f.log; done
echo "Open Toontown: starting. The three districts open one after another, about two and a half minutes."
tail -n 0 -F $L/auth.log $L/bridge.log $L/discord.log $L/astron.log $L/ud.log $L/ai1.log $L/ai2.log $L/ai3.log $L/bots.log $L/client.log 2>/dev/null &
nginx
python -u /ot/auth_service.py > $L/auth.log 2>&1 &
python -u /ot/wsbridge.py > $L/bridge.log 2>&1 &
python -u /ot/discord_status.py > $L/discord.log 2>&1 &       # edits one Discord message with the number of toons playing (needs data/discord_webhook)
# BOT STARTING-POINT FLOOR. Astron's database (dbId 4003) hands out doIds from ONE monotonic
# cursor (astrondb/info.yaml's `next`), shared by the bot pool and real players. Raise the cursor
# before the database starts so the bots' 4000 objects (2000 accounts + 2000 toons) are spent
# against the LOW end of the id space and every real player's toon starts above them. This is a
# starting point, NOT a reserved band: the pool keeps allocating from the one cursor as it fills,
# so bots and players interleave above it. What the floor buys is headroom -- players can never be
# handed an id the bots have not reached yet, so a real toon is never mistaken for a bot.
# Idempotent -- an existing higher cursor is left alone.
FLOOR=$(sed -n 's/^bot-do-id-floor[[:space:]]\+\([0-9]\+\).*$/\1/p' /ot/src/etc/Configrc.prc | head -1)
if [ -n "$FLOOR" ] && [ -f /ot/data/astrondb/info.yaml ]; then
  CUR=$(sed -n 's/^[[:space:]]*next:[[:space:]]*\([0-9]\+\).*$/\1/p' /ot/data/astrondb/info.yaml | head -1)
  CUR=${CUR:-0}
  if [ "$CUR" -lt "$FLOOR" ]; then
    echo "next: $FLOOR" > /ot/data/astrondb/info.yaml
    echo "bot doId guard: reserved the band below $FLOOR for the bot pool (cursor was $CUR)"
  fi
fi
# point Astron's database at the data volume so toons and accounts survive container rebuilds
sed 's#directory: ../databases/astrondb#directory: /ot/data/astrondb#' /ot/src/astron/config/astrond-linux.yml > /ot/src/astron/config/astrond-run.yml
cd /ot/src/astron/linux && chmod +x astrond && ./astrond --loglevel info ../config/astrond-run.yml > $L/astron.log 2>&1 &
sleep 6
cd /ot/src
COMMON="--max-channels 999999 --stateserver 4002 --messagedirector-ip 127.0.0.1:7199 --eventlogger-ip 127.0.0.1:7197"
python -u -m toontown.uberdog.UDStart --base-channel 1000000 $COMMON etc/Configrc.prc etc/live.prc > $L/ud.log 2>&1 &
UD=$!
sleep 25
python -u -m toontown.ai.AIStart --base-channel 401000000 $COMMON --district-name "Toon Valley" etc/Configrc.prc etc/live.prc > $L/ai1.log 2>&1 &
A1=$!
sleep 15
python -u -m toontown.ai.AIStart --base-channel 402000000 $COMMON --district-name "Giggle Grove" etc/Configrc.prc etc/live.prc > $L/ai2.log 2>&1 &
A2=$!
sleep 15
python -u -m toontown.ai.AIStart --base-channel 403000000 $COMMON --district-name "Silly Meadow" etc/Configrc.prc etc/live.prc > $L/ai3.log 2>&1 &
A3=$!
# the bot AI logs its pool of bot toons in through the server like players (see docker/README.md "The bots");
# it must start after the districts are up, on the bot pool's own channel range (404000000).
sleep 30
# PROGRESS: the one-time reset of the pool to its TIER_MIX bands waits for a backup to exist, so it can
# be undone. Take that backup here (the mark is written once; the nightly loop below keeps 14 days after).
if [ ! -f /ot/data/run/bots-progress-backup.ok ] && [ ! -f /ot/data/backups/pre-progress.tgz ]; then
  tar czf /ot/data/backups/pre-progress.tgz -C /ot/data astrondb -C /ot/data users.json bots.json 2>/dev/null &&
    echo "progress backup taken: /ot/data/backups/pre-progress.tgz"
fi
[ -f /ot/data/backups/pre-progress.tgz ] && touch /ot/data/run/bots-progress-backup.ok
# SPLIT: one bot process per DISTRICT. The bot tick is single-threaded, so three districts' pools in one
# process shared one budget and the district a player stood in was starved by the other two -- enabling a
# second district made his own toons slower. Each process owns one district, its own slice of the pool's
# registry keys, its own status file and its own log.
BOTS=""
i=0
for DN in "Toon Valley" "Giggle Grove" "Silly Meadow"; do
  i=$((i + 1))
  SLUG=$(echo "$DN" | tr '[:upper:]' '[:lower:]' | tr -cs 'a-z0-9' '_' | sed 's/^_//; s/_$//')
  # SPLIT: the district's do id, which its main AI runs at 400000000 + i*1000000 + 1 (Toon Valley 401000001,
  # Giggle Grove 402000001, Silly Meadow 403000001 -- the +1 is the district's own DO, the base is its AI).
  # Passing it removes the name lookup: a process's repository only learns the districts its one district view
  # reports, so matching by NAME left two of the three serving Toon Valley's id and logging 1186 toons into it.
  python -u -m toontown.bots.BotAIStart --base-channel $((404000000 + i * 1000000)) \
    --district "$DN" --district-id $((400000000 + i * 1000000 + 1)) \
    --district-name "$DN" --shard $i --shards 3 \
    $COMMON etc/Configrc.prc etc/live.prc > $L/bots-$SLUG.log 2>&1 &
  BOTS="$BOTS $!"
  sleep 10
done
# nightly backup of the toons and users, keeping 14 days
( while true; do sleep 86400; tar czf /ot/data/backups/auto-$(date +%Y%m%d-%H%M).tgz -C /ot/data astrondb -C /ot/data users.json 2>/dev/null; ls -1t /ot/data/backups/auto-*.tgz | tail -n +15 | xargs -r rm -f; done ) &
# if the UberDOG, a district or any bot AI dies, exit so Docker restarts everything
while kill -0 $UD 2>/dev/null && kill -0 $A1 2>/dev/null && kill -0 $A2 2>/dev/null && kill -0 $A3 2>/dev/null; do
  for b in $BOTS; do kill -0 $b 2>/dev/null || break 2; done
  sleep 20
done
echo "a game process died; exiting so the container restarts" >&2
exit 1

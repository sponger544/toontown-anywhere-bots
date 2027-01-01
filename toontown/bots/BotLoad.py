"""TTBOTS P10b: what the load proof found in the BOT AI process.

1. LOGIN ROBUSTNESS. A bot's toon can still be live on the State Server when a new bot AI
   process starts (left by an earlier process): the DBSS then refuses the new activation
   ("already-active") and the bot never appears. Fix, the Astron way:
     - at district-up, before the first login, STATESERVER_OBJECT_DELETE_RAM every pool toon
       (a toon that is not live ignores it: nobody holds its channel), then wait SWEEP_WAIT s;
     - a login that times out deletes the toon again and backs off (BACKOFF, doubling, jittered),
       logging the first failure of a streak only (no retry floods);
     - post-removes (BotToon.activate) still take every toon offline if this process dies.
   The district is asked for again every DISTRICT_REQUERY s until it answers.

2. MESSAGE VOLUME. A bot moving where no real player can see it does not need a 3 Hz
   position broadcast: every broadcast costs the State Server a fan-out to the main AI and the
   location channel. A zone is WATCHED when a real player is in it, in its area, in a neighbouring
   area (he can walk in through a tunnel) or the area is warm (he is loading into it). Outside
   watched zones a moving bot broadcasts at full rate and always when it stops (the RAM position
   field stays fresh), and SpeedChat / emotes are not sent at all (not RAM: nobody sees them). The moment a
   zone becomes watched every bot in it broadcasts at once, then at full rate.
   A moving bot outside every watched area sends once per FAR_BCAST s (see below).
"""
import os
import random

from direct.directnotify import DirectNotifyGlobal
from direct.distributed.MsgTypes import STATESERVER_OBJECT_DELETE_RAM
from direct.distributed.PyDatagram import PyDatagram

SWEEP_WAIT = 3.0          # s after the stale-toon sweep before the first login
BACKOFF = 10.0            # s before the first retry of a failed login (doubles, max BACKOFF_MAX)
BACKOFF_MAX = 300.0
DISTRICT_REQUERY = 5.0    # s between district queries until it is found
# VIEW-SCOPED RATE: only the areas a client can SEE or WALK TO run at full rate. Everything else in his
# district still ticks and still moves -- it just sends fewer position samples, because nobody can see it.
#
# This replaces the old district-wide "watched", which covered 34 of 36 areas and therefore throttled nothing
# (slowSkip was 0.08% of broadcasts): a toon on a street across the district cost exactly what a toon in the
# playground the player stood in did.
#
# The other districts no longer need throttling at all -- each has its own process and its own budget.
FAR_BCAST = 2.0           # s between position broadcasts of a moving bot nobody can see (BCAST is 0.3)
IDLE_AFTER = 20.0          # s a district may be empty before it idles (a player may still be loading in)

notify = DirectNotifyGlobal.directNotify.newCategory('BotLoad')


def deleteToon(air, avId):
    """Delete a (possibly stale) live toon: the State Server / DBSS drops it, the main AI gets its delete."""
    dg = PyDatagram()
    dg.addServerHeader(avId, air.ourChannel, STATESERVER_OBJECT_DELETE_RAM)
    dg.addUint32(avId)
    air.send(dg)


class LoadGuard:
    """Owned by the director: stale sweep, login backoff, the watched-zone set and traffic counters."""

    def __init__(self, director):
        self.director = director
        self.loginHold = 0.0
        self.watchedAreas = set()     # area ids
        self.playerZones = set()      # zones a real player is in (interiors, minigames, battles...)
        self.stats = {'sweep': 0, 'loginFail': 0, 'loginRetry': 0, 'bcast': 0, 'bcastSlowSkip': 0,
                      'chatSkip': 0, 'flush': 0}
        self.firstLogin = None
        self.allOnline = None
        self.startT = globalClock.getRealTime()
        self.fullRate = False

    # ---- 1. logins ----------------------------------------------------------------------------
    def sweep(self, bots):
        """District up: delete every pool toon that may still be live from an earlier process."""
        air = self.director.air
        for bot in bots:
            if bot.state == 'offline':
                deleteToon(air, bot.avId)
                self.stats['sweep'] += 1
        self.loginHold = globalClock.getRealTime() + SWEEP_WAIT
        notify.info('[TTBOTS] stale-toon sweep: %d pool toons deleted if live, logins start in %.0f s'
                    % (self.stats['sweep'], SWEEP_WAIT))

    def mayLogin(self, bot, now):
        return now >= self.loginHold and now >= getattr(bot, 'retryAt', 0.0)

    def loginFailed(self, bot, now):
        """The toon never showed up: delete whatever is live under its id and back off."""
        fails = getattr(bot, 'loginFails', 0) + 1
        bot.loginFails = fails
        delay = min(BACKOFF_MAX, BACKOFF * (2 ** (fails - 1))) * random.uniform(0.8, 1.2)
        bot.retryAt = now + delay
        deleteToon(self.director.air, bot.avId)
        self.stats['loginFail'] += 1
        if fails == 1 or (fails & (fails - 1)) == 0:
            notify.warning('[TTBOTS] login of %s timed out in zone %s (failure %d): stale toon deleted, retry in %.0f s'
                           % (bot.avId, bot.zoneId, fails, delay))

    def loginOk(self, bot):
        if getattr(bot, 'loginFails', 0):
            self.stats['loginRetry'] += 1
            notify.info('[TTBOTS] %s logged in after %d failed tries' % (bot.avId, bot.loginFails))
        bot.loginFails = 0
        bot.retryAt = 0.0
        now = globalClock.getRealTime()
        if self.firstLogin is None:
            self.firstLogin = now

    def checkAllOnline(self, online, total):
        """Status tick: log when 95% and then all of the pool are first present (rotation may log one out
        at any moment, so the 100% mark can come late or never while a place rotates)."""
        if not total or self.firstLogin is None:
            return
        now = globalClock.getRealTime()
        up = now - self.startT
        if getattr(self, 't95', None) is None and online >= 0.95 * total:
            self.t95 = up
            notify.info('[TTBOTS] %d of %d bots present, %.0f s after the process started' % (online, total, up))
        if self.allOnline is None and online >= total:
            self.allOnline = now
            notify.info('[TTBOTS] all %d bots present, %.0f s after the process started' % (total, up))

    # ---- 2. traffic -----------------------------------------------------------------------------
    def update(self, now=None):
        """Once a director second: recompute the watched areas; flush the newly watched ones."""
        d = self.director
        if now is None:
            now = globalClock.getRealTime()
        try:            # A/B switch for measurements: <run>/bots.fullrate present = every zone counts as watched
            self.fullRate = os.path.exists(os.path.join(d.runDir, 'bots.fullrate'))
        except Exception:
            self.fullRate = False
        areas = set()
        for a in d.world.areas.values():
            if a.players:
                areas.add(a.id)
                for nb in d.world.neighbours(a):
                    areas.add(nb.id)
        areas.update(d.warm.keys())
        zones = set(z for z in d.players.values() if z is not None)
        from toontown.bots.BotTravel import QUIET
        if QUIET in zones:
            # a player is loading (a teleport: we cannot know where to): every area is watched until he lands,
            # so wherever he arrives the bots' RAM positions are fresh and moving at full rate
            areas.update(d.world.areas.keys())
        newAreas = areas - self.watchedAreas
        newZones = zones - self.playerZones
        self.watchedAreas = areas
        # SLOW MOTION: "near" is the areas a client can see or walk to (his own plus their tunnel neighbours).
        # That is what watched() now asks, so a toon on a street across the district costs a fraction of what
        # one in the playground he stands in does.
        self.nearAreas = set(areas)
        self.__idleDistricts(now, zones)
        self.playerZones = zones
        if newAreas or newZones:
            for bot in d.bots.values():
                if bot.state == 'present' and (bot.zoneId in newZones or self.__areaId(bot) in newAreas):
                    bot.lastBcast = 0.0         # broadcast on its next tick, full rate from then on
                    if not bot.path:
                        bot.dirty = True
                    self.stats['flush'] += 1

    def __areaId(self, bot):
        a = self.director.world.zoneToArea.get(bot.zoneId)
        return a.id if a is not None else None

    def watched(self, bot):
        """Full rate for a bot a client can actually SEE: his own zone, and the areas he can walk to from
        there (the tunnels). Everything else in his district is `far` -- still ticked, but at FAR_BCAST.

        This replaces the district-wide reading, which made "watched" true for 34 of 36 areas and so throttled
        nothing (slowSkip was 0.08% of broadcasts): a toon on a street across the district cost exactly what a
        toon in the playground he stood in did."""
        if self.fullRate:
            return True
        z = bot.zoneId
        if z in self.playerZones:
            return True
        a = self.director.world.zoneToArea.get(z)
        if a is not None and a.id in self.nearAreas:
            return True
        return False

    def far(self, bot):
        """Ticked, but not in anyone's view: a slower position cadence. The other districts have their own
        process now, so this is about DISTANCE within the district, not about which district it is."""
        return not self.watched(bot)

    def busyDistrict(self, districtId):
        if districtId is None:
            return False
        return districtId in set(self.director.playerDistricts.values())

    def idle(self, bot):
        """True when this bot is in a district no real player is in (and has been empty for IDLE_AFTER s), so it
        can be ticked at a fraction of the rate. Nobody there sees it move, and the time saved goes to the
        district that does have a player."""
        if self.fullRate or self.playerZones:
            return False
        d = getattr(self.director, 'idleDistricts', None)
        if not d:
            return False
        did = getattr(bot, 'districtId', None)
        return did is not None and d.get(did, 0.0) > 0.0

    def __idleDistricts(self, now, playerZones):
        """{districtId: emptyFor} for the districts no real player is in. A district is idle only once it has been
        empty for IDLE_AFTER s: a player teleports in, and while he loads (QUIET zone) every district stays busy so
        his arrival finds the bots moving rather than waking them up.

        The district comes from the view the player's DistributedToon arrived on (view.parentId), NOT from his
        zone: every district holds the same zone ids, so zone 2000 is Toontown Central three times over."""
        cur = getattr(self, 'idleSince', {})
        busy = set(self.director.playerDistricts.values())
        out = {}
        order = self.director.districtOrder()
        for did in order:
            if did in busy:
                cur.pop(did, None)
                continue
            since = cur.get(did)
            if since is None:
                since = now
            else:
                out[did] = now - since
            cur[did] = since
        for did in list(cur):
            if did not in order:
                cur.pop(did, None)
        self.idleSince = cur
        self.director.idleDistricts = {d: for_ for d, for_ in out.items() if for_ >= IDLE_AFTER}

    def mayBroadcast(self, bot, now):
        """A moving bot's periodic broadcast: always where watched (a client can see or walk there) and when it
        stops, else every FAR_BCAST s -- nobody within sight is going to see it move."""
        if not bot.path or self.watched(bot):
            self.stats['bcast'] += 1
            return True
        if now - getattr(bot, 'lastBcast', 0.0) >= FAR_BCAST:
            self.stats['bcast'] += 1
            return True
        self.stats['bcastSlowSkip'] += 1
        return False

    def mayChat(self, bot):
        if self.watched(bot):
            return True
        self.stats['chatSkip'] += 1
        return False

    def line(self):
        s = self.stats
        return ('load: watched areas %d player zones %d; broadcasts sent %d, skipped (unwatched) %d, chat/emote skipped %d, '
                'flushes %d, single zone queries %d; stale sweep %d, login timeouts %d, recovered %d%s' % (
                    len(self.watchedAreas), len(self.playerZones), s['bcast'], s['bcastSlowSkip'], s['chatSkip'],
                    s['flush'], getattr(self.director.air, 'viewQueries', 0),
                    s['sweep'], s['loginFail'], s['loginRetry'],
                    ', 95%% present at %.0f s' % self.t95 if getattr(self, 't95', None) is not None else '')
                + (', all present at %.0f s' % (self.allOnline - self.startT) if self.allOnline is not None else '')
                + (' [FULL RATE switch on]' if self.fullRate else '')
                + '; top single-query zones %s' % sorted(getattr(self.director.air, 'viewQueryZones', {}).items(),
                                                         key=lambda kv: -kv[1])[:8])

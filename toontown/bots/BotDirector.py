"""The bot DIRECTOR (TTBOTS P2): one process-wide brain for the whole bot pool.

ONE central task ('bots-tick', every TICK s) drives every bot: a bot is ticked when it is due
(BotToon.tick), and once a second the director itself runs:
  - the live Enabled switch (on/off written into <run>/bots.enabled),
  - per-area targets (TTC playground 30-50, other playgrounds 15-30, each street 4-10, cap 420 (POP); counted as SEEN (POP); a street he is on fills his view to 9-13),
  - warm-up: the area a REAL player is in, or is loading into, and its neighbours fill first,
  - arrivals/departures (BotTravel): silent only where no real player is; where one is, bots
    come and go the way real toons do (teleport hole, tunnel, building door),
  - rotation: the same regulars move between their home hood's playground and streets and the
    shared places (Acorn Acres, Speedway, Golf) over time, log out and come back,
  - free bots get an activity from the registry (toontown/bots/activities),
  - the status file (<run>/bots-status.txt + .json).

Views are SHARED and refcounted (BotAIRepository.openView): one per location zone, not per bot.
Real players are counted from those views: a DistributedToon that is not one of our bots is a
client's toon (bots never count).
"""
import collections
import json
import math
import os
import random
import time
import traceback
import heapq

from direct.directnotify import DirectNotifyGlobal
from direct.distributed.ClockDelta import globalClockDelta
from direct.showbase.DirectObject import DirectObject
from direct.task.Task import Task
from panda3d.core import Point3

from otp.distributed.OtpDoGlobals import OTP_ZONE_ID_MANAGEMENT, OTP_ZONE_ID_DISTRICTS_STATS
from toontown.bots import activities
from toontown.bots.BotPool import BotPool
from toontown.bots.BotToon import BotToon
from toontown.bots.BotTravel import BotTravel, QUIET
from toontown.bots.BotWorld import World, SHARED, ELIGIBLE, AREA_TARGETS
from toontown.bots import BotVis
from toontown.bots import progress_pool
from toontown.bots import halloween
from toontown.bots import space

TICK = 0.05              # smoothness: a watched moving bot is ticked every pass, sends every ~0.1 s
# DUE BUDGET: the most one tick pass may spend servicing bots. With 1400 bots each wanting a BCAST (0.3 s)
# cadence, 20 Hz needs ~238 services a pass; at the 40 ms first measured here only ~46 fit, so the budget --
# not the cost -- became what made them crawl. A bot that is due is never skipped: the leftover goes to the
# next pass, which is why this can be generous without the loop running away.
DUE_BUDGET_MS = 200.0
SYNC_EVERY = 30.0        # P10: s between clock resync bursts
SYNC_SAMPLES = 6         # requests per burst (one a second); the smallest round trip wins
SYNC_MAX_RTT = 0.3       # a burst whose best round trip is worse (an AI stall) is not applied
PEER_WINDOW = 16         # a player's last stamps looked at (the least delayed one counts)
PEER_BEHIND = 0.08       # s: a player's clock this far behind ours gets a suggestResync
PEER_AHEAD = 0.04        # s: ... or this far ahead
PEER_EVERY = 20.0        # s between suggestions to one player (the client ignores peers within 10 s of a sync)
# (min, max) toons per area; street = the whole street (all its visgroups)
DEFAULT_TARGETS = {'ttc': (34, 50),   # sweep fix: 34 so a kid's view stays >= 30 while bots come and go
                   'playground': (17, 30),   # POP: counted as SEEN (17 so a kid's view stays >= 15)
                   'street': (4, 10),        # POP: an unwatched street runs lean; a watched one fills his view
                   'coghq': (2, 5)}                                               # P8b: a handful per HQ place
VISIBLE_KINDS = ('playground', 'street')  # POP: these count only bots a client there would see (not in shops,
                                          # Toon HQ, trolley games, a door's quiet zone); Cog HQ keeps P8b's count
WATCHED_VIEW = (9, 13)   # POP: bots in the visgroups a real player on a street has open (law: 8-14 in view)
STREET_HARD_MAX = 26     # POP: a watched street never holds more than this in all (view counting has no max)
HIDDEN_SHARE = 0.12      # POP: floor of the pool kept for bots out of sight (shops, trolley games) when rolling
FILL_SLACK = 2           # POP: toons an unwatched place may be short before the director refills it
VIEW_CREDIT = 3          # POP: toons on their way into his view counted as in it, at most (the rest must show up)
LEAN = 0.6               # POP: an unwatched area may lend bots to a watched one down to this share of its min
EXTERIOR_DOOR_TYPES = (1, 3, 5, 7, 9, 11, 13)
PLAYING_ON_AFTER = 10.0     # PROGRESSION (owner 1a): s of a real player online before the bots level up
PLAYING_OFF_AFTER = 120.0   # s of nobody before they stop starting progress activities
STYLE_RANK = {'grinder': 0, 'regular': 1, 'casual': 2}     # logins prefer grinders, then regulars
# SPLIT: the /mod panel writes /ot/data/bots-districts.json (per-district counts + an enable flag). BOTS_JSON_FILE
# overrides it for tests; 0-550 is the range the panel validates on both sides (the original game's clients capped
# at 500-600 toons, so a district may not ask for more than a client could ever show).
BOTS_JSON_FILE = os.path.join('/ot', 'data', 'bots-districts.json')
MOD_DIR = os.path.join('/ot', 'data', 'mod')        # the /mod panel: online-<district>.json says who is where
MAX_DISTRICT_BOTS = 550
WORLD_CAP_MAX = 2000     # the panel's WORLD cap ceiling (auth_service CAP_MAX); a district's own
                         # count is capped by MAX_DISTRICT_BOTS, the world cap is not
DISTRICTS = 3            # how many districts run.sh starts; the cap split floors at half the DEFAULT cap
                         # when fewer of them are on
CAP_FLOOR = 300          # half the panel's default cap (600). The floor rescues a DELIBERATELY TINY cap --
                         # 100 with one district on ran 100 toons where 300 fit -- so it is measured against
                         # what the panel offers by default, not against CAP_MAX. Against CAP_MAX/2 = 1000 it
                         # fired at every ordinary cap and masked the split: 2 districts asked for 300 each
                         # and both got their full 400.
PLACE_KINDS = ('fountain', 'gazebo', 'trolley', 'gagshop', 'hq', 'fishing', 'clothes', 'petshop', 'statue',
               'toonhall', 'bank', 'library', 'school', 'partygate', 'gametable', 'picnictable', 'golfkart',
               'racingpad', 'viewingpad', 'leaderboard', 'kartshop')


class BotDirector(DirectObject):
    notify = DirectNotifyGlobal.directNotify.newCategory('BotDirector')

    def __init__(self, air):
        DirectObject.__init__(self)
        self.air = air
        self.pool = BotPool(air)
        self.world = None
        self.bots = {}               # avId -> BotToon (every bot with a DB toon)
        self.__offDistricts = set()  # SPLIT: districts the panel switched off -- no views, no bots, no traffic
        # SPLIT: per-district views. Zone ids are the SAME in every district (a hood is 2000 everywhere),
        # so `views` must stay a merge of all of them or the three districts overwrite each other; the
        # per-bot district decides which district's view a bot actually belongs to.
        self.districtViews = {}      # district doId -> {zoneId: BotZoneView}
        self.districtMgmt = {}       # district doId -> management view
        self.districtStats = {}      # district doId -> district stats view
        self.__districtReady = False  # SPLIT: the per-pool startup work runs on the first district only
        self.districtQuotas = {}     # SPLIT: district doId -> how many bots that district runs (the panel writes it)
        self.districtsMtime = 0      # SPLIT: mtime of the panel's config, so a change is picked up live
        self.districtsCache = {}     # SPLIT: {key: quota} for the districts that are on
        self.districtsConfigured = False  # SPLIT: True once the panel's file configures districts at all
        self.views = {}              # zoneId -> BotZoneView (shared)
        self.mgmtView = None
        self.statsView = None        # PROGRESSION: the district's ToontownDistrictStats (avatar count)
        self.playing = False         # PROGRESSION (owner 1a): a real player is online -> bots may level up
        self.playingWhy = 'start'
        self.realOnline = 0
        self._paceOnSince = None
        self._paceOffSince = None
        self.lastProgress = 0.0
        self.halloween = halloween.Halloween(self)     # HALLOWEEN (owner 10-01): costumes + Halloween SpeedChat
        self.lastReset = 0.0
        self.players = {}            # real toon avId -> location zone
        self.claims = {}
        self.warm = {}               # areaId -> until (priority fill)
        self.enabled = True
        self.clockSynced = False
        self.syncStart = 0.0
        self.lastDirector = 0.0
        self.lastStatus = 0.0
        self.lastRoll = 0.0
        self.lastFit = 0.0
        self.lastResync = 0.0
        self.lastChurn = 0.0
        self.started = time.time()
        self.stats = {'in': {}, 'out': {}}
        self.errors = 0
        self.errorLog = []
        self.tickMs = []
        self.__dueQ = []          # SLOW MOTION: heap of (nextTick, avId) -- only due bots are serviced
        self.__inQ = {}           # avId -> True for a bot the heap already holds (no duplicate entries)
        self.dueServiced = 0
        self.playerDistricts = {}   # avId -> the district DO id the player is in (every district has zone 2000)
        self.idleDistricts = {}     # district doId -> how long it has had no player in it
        # SPLIT: one process per district (BotAIStart --district). Only this district's bots are served, so the
        # tick budget is this district's alone and another district cannot starve it.
        self.onlyDistrict = config.GetString('bot-district', '') or None
        # SPLIT: the district's do id, when run.sh passed one. It is authoritative -- matching by NAME alone
        # failed for two of the three processes, whose repository only reports the districts its one district
        # view happens to see, so all three logged their bots into Toon Valley's id (1186 toons in one hood).
        self.onlyDistrictId = config.GetInt('bot-district-id', 0) or None
        # the /mod panel keys its counts by NAME, so a district identified by id still needs its name to look
        # its quota up (districtQuota tries the id, then the name).
        self.onlyDistrictLabel = config.GetString('bot-district-name', '') or None
        # the panel's WORLD cap (bots-districts.json "cap"): the total across every district, which is what
        # makes "600 at most, ever" true. bot-cap above is per process and so was 3x what it claimed.
        self.worldCap = 0
        # the panel's spawn mode: always / auto / idle / off (see _readWorldCfg)
        self.spawnMode = 'auto'
        self.sent = 0
        self.runDir = config.GetString('bot-run-dir', '../run')
        self.botsJson = config.GetString('bot-districts-file', BOTS_JSON_FILE)   # SPLIT: the /mod panel's file
        self._readWorldCfg()
        self.cap = config.GetInt('bot-cap', 420)      # P8c: 300 + 60 Cog HQ regulars; POP: +60 for bots out of sight
        self.loginsPerSec = config.GetInt('bot-logins-per-sec', 5)
        self.movesPerSec = config.GetInt('bot-moves-per-sec', 3)
        self.rotateEvery = config.GetFloat('bot-rotate-every', 2.0)     # s between rotation moves (whole pool)
        self.doorDOs = {}            # (areaId, block, doorIndex) -> doId
        self.enabledMtime = None
        self.streetLog = None        # STREET LIFE sampler: [(t, avId, zoneId, msgId)] while bots-street.on exists
        from toontown.bots.BotLoad import LoadGuard      # P10b: login robustness + unwatched-zone traffic
        self.load = LoadGuard(self)

    # ---- life --------------------------------------------------------------------------------
    def start(self):
        activities.loadAll()
        self.notify.info('[TTBOTS] activities: %s' % [c.name for c in activities.REGISTRY])
        self.pool.load()
        self.world = World()
        self.accept('botai-district-up', self.__districtUp)
        self.accept('botai-district-down', self.__districtDown)
        self.accept('botview-enter', self.__viewEnter)
        self.accept('botview-exit', self.__viewExit)
        self.accept('botview-field', self.__viewField)
        try:                                                        # P10: per-bot per-round battle delivery
            from toontown.bots.BotViewAudit import BattleDelivery
            self.delivery = BattleDelivery(self.runDir)
            self.air.stampHook = self.peerStamp
        except ImportError:
            self.delivery = None
        taskMgr.doMethodLater(TICK, self.__tick, 'bots-tick')

    def __districtUp(self, districtId):
        # SPLIT: every district gets its own zone views. openView keys views by (parentId << 32) | zoneId,
        # so the views are already per-district; the director used to keep them in one dict keyed by zone
        # alone, which silently merged the three districts (and left bots in the others invisible).
        #
        # A district the panel has switched OFF opens no views at all. Each one held 2064 open views and so
        # received every object update in the world with nothing to do for it -- an empty district cost 1.9
        # cores and astrond 5.4, which is what made a single busy district feel slow ("the other districts
        # are affecting the game clock"). They are not the bot loops: those idle at 0.2 ms. It is the traffic.
        name = self.districtName(districtId)
        # The district THIS process was started for always opens its views. districtQuota is looked up by NAME,
        # and a process does not know the name of a district that has not registered yet -- so asking the panel
        # here made Toon Valley and Silly Meadow read Giggle Grove's row (whichever registered first), find it
        # switched off, and skip their OWN district: 667 bots created, none logged in.
        if not self.owns(districtId) and not self.districtQuota(districtId, name):
            self.__offDistricts.add(districtId)
            self.notify.info('[TTBOTS] director: %s is switched off -- no views, no bots' % name)
            return
        dv = self.districtViews.setdefault(districtId, {})
        self.districtMgmt[districtId] = self.air.openView(districtId, OTP_ZONE_ID_MANAGEMENT)
        self.districtStats[districtId] = self.air.openView(districtId, OTP_ZONE_ID_DISTRICTS_STATS)  # PROGRESSION
        zones = [QUIET]
        for a in self.world.areas.values():
            zones += a.zones
        if hasattr(self.air, 'openViews'):          # P10b: batched zone queries (one relay per 100 zones)
            for z, v in zip(zones, self.air.openViews(districtId, zones)):
                dv[z] = v
        else:
            for z in zones:
                dv[z] = self.air.openView(districtId, z)
        self.views = self.__mergedViews()
        self.notify.info('[TTBOTS] director: district %s, %d areas, %d shared zone views (%d districts)' % (
            districtId, len(self.world.areas), len(self.views), len(self.districtViews)))
        for spec in self.pool.specs:
            if self.pool.isReady(spec):
                self.__addBot(spec)
        # after the bots exist: a quota is only meaningful once there is something to hand out
        self.__assignDistrict()
        if self.__districtReady:
            return                        # the rest is per-pool, not per-district: do it once
        self.__districtReady = True
        self.load.sweep(list(self.bots.values()))           # P10b: toons left live by an earlier process
        for a in self.world.areas.values():                  # POP: street visgroup vis lists (a player's view)
            if a.kind == 'street':
                BotVis.loadStreet(a.id)
        self.notify.info('[TTBOTS] POP: street views from the DNA: %d visgroups' % len(BotVis._VIS))
        try:                                                  # PROGRESSION: fresh toons before anyone logs in
            progress_pool.resetOffline(self)
        except Exception:
            self.error('progress reset', traceback.format_exc())
        self.pool.onReady = self.__addBot
        self.pool.start()
        self.__rollTargets()

    def __assignDistrict(self, districtId):
        """SPLIT: which bots live in this district. Independent pools: each district gets its own quota of
        the registry, and a bot that already has a district keeps it, so a district restart does not
        migrate everyone. Without /ot/data/bots.json every district may hold the whole pool (old behaviour);
        a district that is switched off, or whose quota is used up, gets nothing."""
        name = self.districtName(districtId)
        quota = self.districtQuota(districtId, name)
        if not quota:
            self.notify.info('[TTBOTS] director: %s runs no bots (quota 0)' % name)
            return
        have = sum(1 for b in self.bots.values() if b.districtId == districtId)
        room = quota - have
        if room <= 0:
            return
        take = [b for b in self.bots.values() if b.districtId is None][:room]
        for bot in take:
            bot.districtId = districtId
            bot.districtName = name
        self.notify.info('[TTBOTS] director: %s takes %d of its %d bots (%d already there)' % (
            name, len(take), quota, have))

    def __mergedViews(self):
        """zoneId -> a live view for it, from any district. Zone ids repeat across districts, so the
        merged map is what the pre-split code (players, realPlayersNear, the audit) keeps reading."""
        merged = {}
        for dv in self.districtViews.values():
            for z, v in dv.items():
                merged.setdefault(z, v)
        return merged

    def __districtDown(self, districtId=None):
        ids = [districtId] if districtId is not None else list(self.districtViews)
        gone = False
        for did in ids:
            for v in self.districtViews.pop(did, {}).values():
                self.air.closeView(v)
            for d in (self.districtMgmt, self.districtStats):
                v = d.pop(did, None)
                if v is not None:
                    self.air.closeView(v)
            gone = True
        if gone:
            self.pool.stop()
            for bot in self.bots.values():
                bot.gone('district down')
            self.views = self.__mergedViews()
            self.players = {}
            self.mgmtView = None
            self.statsView = None

    def __addBot(self, spec):
        e = self.pool.entry(spec['key'])
        if e and e.get('avId') and e['avId'] not in self.bots:
            self.bots[e['avId']] = BotToon(self, spec, e)
            self.air.botSenders.add(self.air.botChannel(e['accountId'], e['avId']))
            self.__assignDistrict(e['avId'])     # SPLIT: a bot created after start still needs a district

    def ownDistrictId(self):
        """The do id of the district THIS process owns, or None when it serves every district (no --district).

        Matched by name or by do id against the districts the AI repository has seen. Unlike districtOrder()
        this never falls back to "all of them": a district that has not registered yet simply has no id yet,
        and assignment is retried when it does. That is the whole point -- with a fallback, each process filled
        whichever district answered first, and one district reached 1200 toons while its own had 400.

        Registration is NOT enough to find it: the repository only learns the districts its one district view
        happens to report, and two of the three processes saw just one (the log read "--district 'Giggle Grove'
        not among [(401000001, 'Toon Valley')]"). So a name that is not registered yet is resolved against the
        district ids themselves -- 401000001/402000001/403000001 are the same three districts every process
        sees -- and the name is remembered for when it does register."""
        want = getattr(self, 'onlyDistrict', None)
        ownId = getattr(self, 'onlyDistrictId', None)
        if not want and not ownId:
            return None
        if ownId:
            # authoritative. A district this process has not seen yet still resolves to its own id -- the ids
            # are fixed (401000001/402000001/403000001) and __districtUp assigns as soon as it registers.
            # Demanding it be already-known made every process fall through to the name loop and serve
            # Toon Valley, which is the 1186-toons-in-one-hood report.
            return ownId
        for d in getattr(self.air, 'districtOrder', []):
            if self.air.districts.get(d, {}).get('name', '') == want or str(d) == str(want):
                return d
        return None

    def districtOrder(self):
        """The districts THIS process serves. With --district it is only that one; without it, every district
        the AI repository has seen -- the old single-process behaviour."""
        own = self.ownDistrictId()
        if own is None:
            return list(getattr(self.air, 'districtOrder', []))
        return [own]

    def districtName(self, districtId):
        """The district's display name. A process only learns the districts its own district view reports, so
        this district's name may not be in air.districts yet -- and a bot logged in with '?' as its district
        name lands in whichever district the UD asks for, which is why the /mod panel showed every toon in
        Toon Valley. --district-name is authoritative when run.sh passed one."""
        name = self.air.districts.get(districtId, {}).get('name')
        if name and name != '?':
            return name
        if self.owns(districtId) and getattr(self, 'onlyDistrictLabel', None):
            return self.onlyDistrictLabel
        return name or '?'

    def owns(self, districtId):
        return districtId is not None and districtId in self.districtOrder()

    def __assignDistrict(self, avId=None):
        """SPLIT: give one unassigned bot (or re-check every district) a home. A bot keeps its district, so
        a district restart does not migrate everyone; independent pools mean each district has its own quota."""
        targets = [b for b in self.bots.values() if b.districtId is None] if avId is None else \
            [self.bots[avId]] if avId in self.bots and self.bots[avId].districtId is None else []
        if not targets:
            return
        if not getattr(self, '__assignShown', False) and len(self.bots) > 50:
            self.__assignShown = True
            self.notify.info('[TTBOTS] director: assigning %d unassigned bots; districts %s, quotas %s, '
                             'configured %s' % (len(targets), self.districtOrder(),
                                               {d: self.districtQuota(d, self.air.districts.get(d, {}).get('name'))
                                                for d in self.air.districtOrder},
                                               self.districtsConfigured))
        for districtId in self.districtOrder():
            if not targets:
                break
            name = self.districtName(districtId)
            quota = self.districtQuota(districtId, name)
            if not quota:
                continue
            have = sum(1 for b in self.bots.values() if b.districtId == districtId)
            room = quota - have
            if room <= 0:
                continue
            placed = 0
            for bot in targets[:room]:
                bot.districtId, bot.districtName = districtId, name
                placed += 1
            targets = targets[room:]
            self.notify.info('[TTBOTS] director: %s takes %d bots (%d of %d placed there)' % (
                name, placed, have + placed, quota))

    def __districtLimits(self, now):
        """SPLIT: apply the panel's per-district counts while the server runs. Raising a count hands unassigned
        bots to that district; lowering one releases the excess (they log out and go spare, so a district can be
        thinned without restarting the process)."""
        if now - getattr(self, 'lastLimits', 0.0) < 2.0:
            return
        self.lastLimits = now
        # The quota depends on MORE than the counts: in auto/idle it also depends on WHO is online, and the
        # divisor depends on the spawn mode. districtsCache holds only counts, so a player logging in -- or the
        # mode changing -- left the limits untouched and 1092 bots stayed up under a cap of 600. Compare the
        # EFFECTIVE quota instead, which is what the bots are actually held to.
        beforeShare = (self.districtsCache, self.worldCap, self.spawnMode,
                       tuple(sorted(self.occupiedNames())), self.ownDistrictId())
        self.districtCfg()                              # re-reads only when the file changed
        self._readWorldCfg()                            # same file: the world cap and the spawn mode
        afterShare = (self.districtsCache, self.worldCap, self.spawnMode,
                      tuple(sorted(self.occupiedNames())), self.ownDistrictId())
        if beforeShare != afterShare:
            self.__assignDistrict()
            # the per-district counters changed shape, so the area ranges must be re-fit to the new district count
            self.__rollTargets(repick=False)
        # Claim spares EVERY pass, not only when the config changed. A bot the fill loop sends activates with
        # districtId None -- the release loop clears it, and __countKey files it under None -- so nothing ever
        # gave it a district back: 1995 fill attempts, and the /mod panel showed the district holding {'None':
        # 15} while its own population stayed at 0. Assigning is idempotent, so running it every pass is cheap.
        self.__assignDistrict()
        # ENFORCE EVERY PASS, not only when the config changed. districtQuota reads 0 for a district the mode
        # has switched off, but the release used to sit inside the changed-only branch -- so the number was
        # right and nothing was logged out, which is why 1050 bots stayed up under a cap of 600 in BOTH modes.
        for districtId in list(self.districtOrder()):
            name = self.districtName(districtId)
            quota = self.districtQuota(districtId, name) or 0
            over = [b for b in self.bots.values() if b.districtId == districtId]
            over.sort(key=lambda b: b.state != 'present')       # log the idle ones out first
            for bot in over[quota:]:
                if bot.state == 'present' and bot.travel is None:
                    self.__send(bot, None, 'district full')
                bot.districtId = None
                bot.districtName = ''
            if len(over) > quota:
                self.notify.info('[TTBOTS] director: %s limited to %d bots (%d released) '
                                 '[id=%s share=%s cfgHas=%s quotaById=%s quotaByName=%s]'
                                 % (name, quota, len(over) - quota, districtId, self.capShare(),
                                    str(districtId) in self.districtsCache,
                                    self.districtQuota(districtId, ''),
                                    self.districtQuota(districtId, name)))

    def viewOf(self, zoneId):
        return self.views.get(zoneId)

    # ---- clock: the main AI's network time, asked the way a client asks (P0) ------------------
    # P10: one delta serves every bot, so it must be good. Each request carries its own context and send
    # time; a resync is a burst of SYNC_SAMPLES requests (one a second) and only the smallest round trip is
    # applied: its midpoint is the least skewed by the main AI's queue and this process's frame (a single
    # sample is skewed by half its round trip's asymmetry). Replies nobody is waiting for are ignored.
    def syncClock(self, bot):
        # the management views are per district (self.districtMgmt); self.mgmtView was never assigned a view,
        # so this always returned False and the clock never synced -- and with clockSynced False the first
        # "start moving" broadcast is gated off in BotToon.tick, so bots moved in the AI but their positions
        # never reached a client: bots walking on the spot.
        tm = None
        for view in list(self.districtMgmt.values()):
            tm = view.first('TimeManager') if view else None
            if tm is not None:
                break
        if tm is None:
            tm = self.mgmtView.first('TimeManager') if self.mgmtView else None
        if tm is None:
            return False
        self.syncCtx = (getattr(self, 'syncCtx', 0) + 1) & 0xFF
        self.syncSent = getattr(self, 'syncSent', {})
        self.syncSent[self.syncCtx] = globalClock.getRealTime()
        self.air.sendAsBot(bot.channel, tm.doId, 'TimeManager', 'requestServerTime', [self.syncCtx])
        return True

    def gotServerTime(self, bot, context, timestamp):
        end = globalClock.getRealTime()
        start = getattr(self, 'syncSent', {}).pop(context, None)
        if start is None or end - start > 5.0:
            return
        rtt = end - start
        if not self.clockSynced:
            # the first answer lets bots start broadcasting; the burst then refines it
            globalClockDelta.resynchronize((start + end) / 2.0, timestamp, rtt / 2.0)
            self.notify.info('[TTBOTS] clock synced to the main AI (round trip %.1f ms)' % (rtt * 1000))
            self.clockSynced = True
        best = getattr(self, 'syncBest', None)
        if best is None or rtt < best[0]:
            self.syncBest = (rtt, (start + end) / 2.0, timestamp)

    def __syncStep(self, now):
        """1 Hz from __direct: a burst of SYNC_SAMPLES requests every SYNC_EVERY s, then apply the best."""
        n = getattr(self, 'syncN', 0)
        if n == 0 and self.clockSynced and now - self.lastResync < SYNC_EVERY:
            return
        if n < SYNC_SAMPLES:
            anyBot = next((b for b in self.bots.values() if b.state == 'present'), None)
            if anyBot is not None and self.syncClock(anyBot):
                if n == 0:
                    self.syncBest = None
                self.syncN = n + 1
            return
        self.syncN = 0
        self.lastResync = now
        best = getattr(self, 'syncBest', None)
        if best is None:
            return
        rtt, mid, ts = best
        if rtt > SYNC_MAX_RTT:
            self.notify.info('[TTBOTS] clock resync skipped: best round trip %.1f ms' % (rtt * 1000))
            return
        old = globalClockDelta.getDelta()
        # trustNew: the best of a burst replaces the old window outright (no narrowing onto a stale one)
        globalClockDelta.resynchronize(mid, ts, rtt / 2.0, trustNew=1)
        self.clockStats = {'rtt_ms': round(rtt * 1000, 1), 'shift_ms': round((globalClockDelta.getDelta() - old) * 1000, 1)}
        self.notify.info('[TTBOTS] clock resync: best round trip %.1f ms of %d, delta moved %.1f ms' % (
            rtt * 1000, SYNC_SAMPLES, self.clockStats['shift_ms']))

    def answerResync(self, bot, args):
        """A client saw one of my timestamps too far off and suggested a resync (DistributedSmoothNode.
        suggestResync, ownrecv). Answer as a real client does (returnResync on the asker's avatar) with
        this process's server-time estimate: the asker narrows onto it, or asks the AI again."""
        if not self.clockSynced:
            return
        avId, tsA, tsB = args[0], args[1], args[2]
        dclass = self.air.dclassOf.get(avId)
        if dclass is None or avId in self.bots:
            return
        realTime = globalClock.getRealTime()
        serverTime = realTime - globalClockDelta.getDelta()
        sec = math.floor(serverTime)
        unc = min(600.0, globalClockDelta.getUncertainty() or 0.05)
        self.air.sendAsBot(bot.channel, avId, dclass.getName(), 'returnResync',
                           [bot.avId, tsB, int(sec), int((serverTime - sec) * 10000.0), unc])
        self.resyncAnswers = getattr(self, 'resyncAnswers', 0) + 1

    def peerStamp(self, view, obj, ts):
        """P10: a real player's position timestamp, seen by the bots in his zone. A client syncs its clock
        once at login, often in a loading hitch (round trips of 0.4-4 s measured), and stays that far off:
        bot toons then run 0.2-0.9 s 'in the future' on his screen. A real client that sees a peer's stamp
        off asks that peer to resync (DistributedSmoothNode.suggestResync); a bot does the same, on the
        least delayed of the player's last PEER_WINDOW stamps, and the client narrows its clock onto the
        bot's (or asks the AI again). Once per PEER_EVERY s per player."""
        if obj.doId in self.bots or obj.className != 'DistributedToon' or not self.clockSynced:
            return
        now = globalClock.getRealTime()
        off = globalClockDelta.networkToLocalTime(ts, now, bits=16) - now
        pc = self.__dict__.setdefault('peerClock', {})
        rec = pc.setdefault(obj.doId, {'offs': [], 'last': 0.0})
        rec['offs'] = (rec['offs'] + [off])[-PEER_WINDOW:]
        if len(rec['offs']) < PEER_WINDOW // 2 or now - rec['last'] < PEER_EVERY:
            return
        best = max(rec['offs'])               # transit and our frame only ever make a stamp look older
        if -PEER_BEHIND <= best <= PEER_AHEAD:
            return
        unc = globalClockDelta.getUncertainty()
        if unc is None or unc > 0.1:
            return
        bot = next((b for b in self.bots.values() if b.zoneId == view.zoneId and b.state == 'present'), None)
        if bot is None:
            return
        rec['last'] = now
        rec['offs'] = []
        serverTime = now - globalClockDelta.getDelta()
        sec = math.floor(serverTime)
        self.air.sendAsBot(bot.channel, obj.doId, obj.className, 'suggestResync',
                           [bot.avId, ts, globalClockDelta.localToNetworkTime(now, bits=16), int(sec),
                            int((serverTime - sec) * 10000.0), unc])
        self.peerSuggests = getattr(self, 'peerSuggests', 0) + 1
        self.notify.info('[TTBOTS] clock: player %s stamps run %.0f ms %s ours: suggested a resync (bot %s)' % (
            obj.doId, abs(best) * 1000, 'behind' if best < 0 else 'ahead of', bot.avId))

    # ---- bookkeeping used by bots / travel / activities --------------------------------------
    def setArea(self, bot, area):
        bot.area = area

    def count(self, direction, method):
        d = self.stats[direction]
        d[method] = d.get(method, 0) + 1

    def error(self, what, detail):
        self.errors += 1
        self.errorLog = (self.errorLog + ['%s %s: %s' % (time.strftime('%H:%M:%S'), what,
                                                           detail.strip().splitlines()[-1][:160])])[-5:]
        self.notify.warning('[TTBOTS] error in %s: %s' % (what, detail))

    def claim(self, key, bot):
        holder = self.claims.get(key)
        if holder is not None and holder is not bot and holder.state != 'offline':
            return False
        self.claims[key] = bot
        return True

    def release(self, key, bot):
        if self.claims.get(key) is bot:
            del self.claims[key]

    def watched(self, area):
        return bool(area is not None and area.players)

    def realPlayersIn(self, zoneId):
        return [a for a, z in self.players.items() if z == zoneId]

    def realPlayersNear(self, zoneId, pos, radius):
        v = self.views.get(zoneId)
        out = []
        if v is None:
            return out
        for avId in self.realPlayersIn(zoneId):
            o = v.objects.get(avId)
            if o is not None and (o.pos - pos).length() <= radius:
                out.append(o)
        return out

    def canWalkTo(self, bot, place):
        a = bot.area
        k = a.placeNode(place)
        if k is None or bot.node is None:
            return False
        a.wm
        return a._comp[k] == a._comp[bot.node]

    def spawnNode(self, area, bot=None):
        """Where a toon shows up (personal space: a node no toon stands on or walks to, space.freeNode)."""
        k = self.__spawnPick(area)
        try:
            space.STATS['arrivals'] += 1
            return space.freeNode(self, area, k, bot)
        except Exception:
            self.error('space spawn', traceback.format_exc())
            return k

    def __spawnPick(self, area):
        """Near a landmark half the time (fountain, gazebo, shops...), else anywhere on the ground."""
        if area.kind == 'street' and area.players and random.random() < 0.75:
            # P7: on the street a real player walks, toons show up where he can see them
            for avId in area.players:
                v = self.views.get(self.players.get(avId))
                o = v.objects.get(avId) if v is not None else None
                if o is not None:
                    k = area.nodeNear(o.pos[0], o.pos[1], random.uniform(40.0, 110.0))
                    if k is not None:
                        return k
        if area.kind == 'playground' and random.random() < 0.5:
            places = [p for p in area.wm.places() if p['kind'] in PLACE_KINDS and area.placeNode(p) is not None]
            if places:
                p = random.choice(places)
                k = area.nodeNear(p['pos'][0], p['pos'][1], 22.0)
                if k is not None:
                    return k
        return area.randomNode()

    def pickDoor(self, area, near=None):
        """A building door with a live exterior door object: (place, doId)."""
        found = []
        for p in area.doors:
            ex = p['extra']
            doId = self.doorDOs.get((area.id, ex['block'], ex.get('door', 0)))
            if doId is not None:
                found.append((p, doId))
        if not found:
            return None
        if near is not None:
            found.sort(key=lambda f: (f[0]['pos'][0] - near[0]) ** 2 + (f[0]['pos'][1] - near[1]) ** 2)
            found = found[:3]
        return random.choice(found)

    def arrived(self, bot):
        bot.freeSince = globalClock.getRealTime()

    # ---- views: who is where ----------------------------------------------------------------
    def __isForeignBot(self, obj, view):
        """A toon that belongs to ANOTHER district's bot process. The pool's doIds live at or above
        bot-do-id-floor (run.sh reserves that band so a player is never handed one), and this process only knows
        its OWN bots by doId -- so anything above the floor that is not in self.bots is another district's bot."""
        floor = getattr(self, 'botIdFloor', None)
        if floor is None:
            floor = self.botIdFloor = config.GetInt('bot-do-id-floor', 100010000)
        return obj.doId >= floor

    def __viewEnter(self, view, obj):
        bot = self.bots.get(obj.doId)
        if bot is not None:
            if view.zoneId == bot.zoneId and bot.state == 'activating':
                bot.onSeen(view, obj)
            return
        cls = obj.className
        if cls == 'DistributedToon':
            # SPLIT: the other districts' bots are NOT players. They live in their own process now, so this one
            # does not know them by doId -- and counting them as players made playerZones cover 212 zones of
            # 880 "toons", which put every area within reach and throttled nothing. Only a real client counts.
            if self.__isForeignBot(obj, view):
                return
            # SLOW MOTION: remember WHICH district the player is in, not just his zone. Every district holds the
            # same zone ids, so a zone alone cannot tell an idle district from a busy one.
            self.playerDistricts[obj.doId] = view.parentId
            self.__playerAt(obj.doId, view.zoneId)
        elif cls == 'DistributedDoor':
            a = self.world.zoneToArea.get(view.zoneId)
            zb = obj.get('setZoneIdAndBlock')
            if a is not None and zb and obj.get('setDoorType', (0,))[0] in EXTERIOR_DOOR_TYPES:
                self.doorDOs[(a.id, zb[1], obj.get('setDoorIndex', (0,))[0])] = obj.doId

    def __viewExit(self, view, obj, deleted=False):
        bot = self.bots.get(obj.doId)
        if bot is not None:
            if deleted and bot.state != 'offline':
                self.notify.warning('[TTBOTS] %s %s was deleted by the server' % (bot.avId, bot.name))
                bot.gone('deleted by the server')
            return
        if obj.className == 'DistributedToon' and self.players.get(obj.doId) == view.zoneId:
            self.__playerAt(obj.doId, None)

    def __playerAt(self, avId, zoneId):
        old = self.players.get(avId)
        oldArea = self.world.zoneToArea.get(old) if old is not None else None
        newArea = self.world.zoneToArea.get(zoneId) if zoneId is not None else None
        if zoneId is None:
            self.players.pop(avId, None)
            self.playerDistricts.pop(avId, None)
        else:
            self.players[avId] = zoneId
        if oldArea is not None and oldArea is not newArea:
            oldArea.players.discard(avId)
        if newArea is not None:
            if avId not in newArea.players:
                newArea.players.add(avId)
                self.notify.info('[TTBOTS] real player %s is in %s (zone %s): %d bots there' % (
                    avId, newArea.name, zoneId, self.__countIn(newArea)))
                self.__warm(newArea)
        if zoneId == QUIET and old is None:
            # loading in (a login or a teleport): warm the hood he was last in, from the DB
            try:
                self.air.dbInterface.queryObject(self.air.dbId, avId, lambda dclass, fields:
                                                 self.__lastHood(avId, fields),
                                                 dclass=self.air.dclassesByName['DistributedToon'],
                                                 fieldNames=('setLastHood',))
            except Exception:
                self.error('lastHood query', traceback.format_exc())

    def __lastHood(self, avId, fields):
        hood = (fields or {}).get('setLastHood', (0,))[0]
        a = self.world.areas.get(hood)
        if a is not None:
            self.__warm(a)

    def __warm(self, area):
        until = globalClock.getRealTime() + 180.0
        self.warm[area.id] = until
        for nb in self.world.neighbours(area):
            self.warm.setdefault(nb.id, until - 60.0)

    def __countIn(self, area):
        return sum(1 for b in self.bots.values() if self.__countArea(b) is area)

    def viewZones(self, area):
        """POP: the zones the real players in a street have open on their clients (their visgroups' DNA vis
        lists); a playground: the playground zone. Empty when nobody real is there."""
        out = set()
        for avId in area.players:
            out |= BotVis.visibleFrom(self.players.get(avId))
        return out

    def __perDistrictCounts(self):
        """{districtId: {area: n}}. A bot with no district yet (unassigned, mid hand-out) counts under None,
        which __fill treats as the spare/unassigned bucket -- it still gets filled, just without a quota."""
        counts = {}
        for b in self.bots.values():
            key = self.__countKey(b)
            if key is None:
                continue
            did, area = key
            per = counts.setdefault(did, {a: 0 for a in self.world.areas.values()})
            per[area] = per.get(area, 0) + 1
        if not counts:
            counts[None] = {a: 0 for a in self.world.areas.values()}
        return counts

    def __visibleCounts(self, counts):
        """POP (after the sweep fix's TTC-only version): a playground or street target is what a kid there
        SEES, so it counts only bots standing in the area's own zones (plus those on their way in); bots of
        that area riding a trolley game, in a shop / Toon HQ / street building, or in a door's quiet zone are
        not counted, so the director keeps the place full while they are away. A street a real player walks
        counts only the bots in the visgroups his client has open (his view), against WATCHED_VIEW.
        Also fills self.areaAll (every bot belonging to an area, seen or not) and self.hidden."""
        views = {}
        for per in counts.values():
            for a in list(per):
                if a is not None and a.kind in VISIBLE_KINDS:
                    per[a] = 0
                    if a.kind == 'street' and a.players:
                        views[a] = self.viewZones(a)
        allIn, hidden, hiddenBy = {}, 0, {}
        recalled, now, credit = getattr(self, 'recalled', {}), globalClock.getRealTime(), {}
        for b in self.bots.values():
            if b.state == 'offline':
                continue
            key = self.__countKey(b)
            if key is None:
                continue
            did, a = key
            per = counts.setdefault(did, {x: 0 for x in self.world.areas.values()})
            if b.travel is not None:
                if a is not None:
                    allIn[a] = allIn.get(a, 0) + 1
                    if a.kind in VISIBLE_KINDS and (a not in views or credit.get(a, 0) < VIEW_CREDIT):
                        per[a] = per.get(a, 0) + 1       # on its way in: it will show up there
                        if a in views:                          # POP: his view credits only a few (a tunnel
                            credit[a] = credit.get(a, 0) + 1    # arrival can come out far from him)
                continue
            if a is None:
                continue
            allIn[a] = allIn.get(a, 0) + 1
            if a.kind not in VISIBLE_KINDS:
                continue
            v = views.get(a)
            if v is not None and recalled.get(b.avId, 0) > now and b.zoneId in a.zones and b.zoneId not in v:
                if credit.get(a, 0) < VIEW_CREDIT:
                    per[a] = per.get(a, 0) + 1   # POP: on its way back into his view
                    credit[a] = credit.get(a, 0) + 1
            elif (b.zoneId in v) if v is not None else (b.zoneId in a.zones):
                per[a] = per.get(a, 0) + 1
            elif b.zoneId not in a.zones:
                hidden += 1
                k = b.activity.name if b.activity is not None else 'none'
                hiddenBy[k] = hiddenBy.get(k, 0) + 1
        self.areaAll = allIn
        self.hidden = hidden
        self.hiddenBy = hiddenBy
        self.viewed = views

    @staticmethod
    def __countArea(bot):
        if bot.state == 'offline':
            return None
        if bot.travel is not None:
            return bot.travel.dest
        return bot.area

    @staticmethod
    def __countKey(bot):
        """(districtId, area): the population counters are per district, so that the /mod panel's count for a
        district means how many toons are THERE. Keyed by area alone the three districts shared one counter
        (a hood is zone 2000 everywhere), and sum(a.max) -- ~526 for the whole world -- capped all three
        districts together: a district the panel gave 500 bots filled to ~60 and stopped, because its own
        quota was never a population limit, only an assignment."""
        area = None
        if bot.travel is not None:
            area = bot.travel.dest
        else:
            area = bot.area
        if area is None:
            return None
        return (bot.districtId, area)

    def __viewField(self, view, obj, fieldName, args, sender):
        # only the AI's and real players' broadcasts get here (bots' own echoes are dropped early)
        if fieldName == 'setSC' and obj.className == 'DistributedToon' and obj.doId not in self.bots:
            self.__heard(view.zoneId, obj, args[0])
            return
        for bot in self.bots.values():
            if bot.zoneId == view.zoneId and bot.activity is not None and bot.state == 'present':
                try:
                    bot.activity.onField(obj, fieldName, args)
                except Exception:
                    self.error('%s onField' % bot.activity.name, traceback.format_exc())

    def __heard(self, zoneId, speaker, msgId):
        near = [b for b in self.bots.values() if b.zoneId == zoneId and b.state == 'present' and b.travel is None]
        near.sort(key=lambda b: (b.pos - speaker.pos).length())
        for bot in near:
            if bot.heard(speaker, msgId):
                return
        for bot in near:
            if bot.activity is not None and not bot.activity.interruptible:
                continue
            for cls in activities.REGISTRY:
                act = cls.trigger(bot, speaker, msgId)
                if act is not None:
                    bot.startActivity(act)
                    return

    # ---- the ONE tick ---------------------------------------------------------------------
    def __tick(self, task):
        t0 = globalClock.getRealTime()
        now = t0
        # DUE QUEUE: the pass used to walk every bot in the pool and test nextTick, so it cost O(pool) whether or
        # not anything was due -- with 1419 bots essentially all of them were due every pass, one pass took
        # 781 ms (TICK is 0.05) and the AI loop ran at 1.3 Hz. Servicing from a heap of (due, avId) costs O(due),
        # and DUE_BUDGET_MS bounds the pass so it cannot overrun the interval and cascade.
        #
        # Lazy heap: an entry is popped, the bot serviced, and the bot's NEW nextTick pushed. A bot is therefore
        # never dropped -- including when its nextTick moves backwards underneath us (a recall, an arrival, a walk
        # start), which the re-seed sweep below catches. Round-robin falls out of the heap: a serviced bot's due
        # moves forward, so the next-due bot is a different one.
        q, inQ = self.__dueQ, self.__inQ
        budget = DUE_BUDGET_MS / 1000.0
        pass0 = globalClock.getRealTime()
        serviced = 0
        while q and q[0][0] <= now:
            if serviced and globalClock.getRealTime() - pass0 > budget:
                break                      # hand the rest to the next pass rather than overshoot the budget
            _, avId = heapq.heappop(q)
            inQ.pop(avId, None)
            bot = self.bots.get(avId)
            if bot is None or bot.state == 'offline':
                continue
            if bot.nextTick > now:         # re-armed by something outside tick(): keep it scheduled
                heapq.heappush(q, (bot.nextTick, avId))
                inQ[avId] = True
                continue
            try:
                # smoothness: each bot's position is computed for and stamped with ITS moment in the loop (a
                # 420-bot pass takes 10-140 ms; one loop-start stamp made late bots' samples look that much
                # older, and a client's clock-skew averaging then pulled the toon back ~1 ft at run speed)
                bot.tick(globalClock.getRealTime())
            except Exception:
                self.error('bot tick', traceback.format_exc())
            serviced += 1
            heapq.heappush(q, (bot.nextTick, avId))
            inQ[avId] = True
        # Seed anyone armed but not queued. O(n) today, but only over bots the heap does NOT hold, and the
        # condition is a dict lookup -- this runs once per new login/recall/arrival, not once per due bot.
        for bot in self.bots.values():
            if bot.state != 'offline' and bot.avId not in inQ:
                heapq.heappush(q, (bot.nextTick, bot.avId))
                inQ[bot.avId] = True
        if now - self.lastDirector >= 1.0 and self.air.districtId and self.world is not None:
            self.lastDirector = now
            try:
                self.__direct(now)
            except Exception:
                self.error('director', traceback.format_exc())
        self.tickMs = (self.tickMs + [(globalClock.getRealTime() - t0) * 1000.0])[-600:]
        self.dueServiced = serviced
        return Task.again

    def __readSwitch(self):
        path = os.path.join(self.runDir, 'bots.enabled')
        try:
            m = os.path.getmtime(path)
        except OSError:
            return
        if m == self.enabledMtime:
            return
        self.enabledMtime = m
        with open(path) as f:
            on = f.read().strip().lower() not in ('off', '0', 'false', 'no')
        if on != self.enabled:
            self.notify.info('[TTBOTS] director: Enabled switched %s' % ('ON' if on else 'OFF'))
        self.enabled = on

    def districtQuota(self, districtId, name):
        """SPLIT: how many bots this district runs, or None when the panel has not configured districts at
        all (then every district may hold the whole pool, the old behaviour). Once the file configures
        districts, one that is switched off or simply absent runs none -- that is the panel's unchecked box."""
        cfg = self.districtCfg()
        if not self.districtsConfigured:
            return self.cap              # no file at all: every district may hold the whole pool
        # Every district switched OFF empties cfg too, and "all off" must mean ZERO -- not the old
        # "unconfigured" reading of an empty map, which handed back cap and spawned 1526 bots with every
        # box unchecked. districtsConfigured is the flag that tells those two cases apart.
        v = cfg.get(str(districtId))
        if v is None:
            v = cfg.get(name)
        if v is None:
            v = cfg.get(getattr(self, 'onlyDistrictLabel', None) or '')
        v = 0 if v is None else v
        share = self.capShare()
        return v if share is None else min(v, share)

    def capShare(self):
        """What THIS district may hold: the world cap divided by the districts that count, floored at half the
        maximum when fewer than that are counting.

        bot-cap is read PER PROCESS, so 1650 meant 4950 allowed world-wide and the per-district quotas were the
        only thing limiting anything -- that is how the world reached 1184 toons and the client's heartbeat
        started timing out. The panel's "cap" is the real total.

        WHICH districts count depends on the spawn mode:
          always -- every district the panel switched ON, whoever is online
          auto   -- only the districts a real player is in (and switched on); an empty district spawns nothing
          idle   -- same divisor as auto; the difference is that the whole population stops with __playing off
        Returns None when the panel set no cap, so bot-cap governs as before."""
        cap = self.worldCap
        if not cap:
            return None
        raw = self.districtCfgRaw() or {}
        if self.spawnMode == 'always':
            counting = [k for k, v in raw.items() if v.get('enabled', True)]
        else:
            # occupancy has to be READ: this process sees its own district's players and nothing else, so "who
            # is where" comes from the files the district AIs write rather than from our own views.
            occ = self.occupiedNames()
            own = self.districtName(self.ownDistrictId())
            counting = [k for k, v in raw.items()
                        if v.get('enabled', True) and (k in occ or self.districtName(k) in occ)]
            # THE DIVISOR IS THE WORLD'S, NOT THIS DISTRICT'S: counting only what this process is in would give
            # every process the same share (all three saw Toon Valley occupied and each took 600). A district
            # that is NOT occupied spawns nothing; one that IS gets the world's share divided by how many are.
            if own not in occ:
                return 0
            n = max(1, len(counting))
            if n < DISTRICTS and cap < CAP_FLOOR:
                cap = CAP_FLOOR
            return max(1, int(cap) // n) if cap >= n else 1
        n = max(1, len(counting)) if counting else 1
        # OWNER'S RULE: with fewer districts counting than the world holds, a TINY cap would waste the pool --
        # cap 100 with one district on ran 100 toons where 300 fit. The floor lifts it to half the default cap,
        # which keeps the pool high, splits evenly, and removes the odd edge cases. It must NOT fire at an
        # ordinary cap: against half of CAP_MAX (1000) it fired at 600, so two occupied districts each took
        # their full 400 request instead of splitting 300.
        if n < DISTRICTS and cap < CAP_FLOOR:
            cap = CAP_FLOOR
        return max(1, int(cap) // n) if cap >= n else 1

    def occupiedNames(self):
        """District NAMES a real player is in, read from the /mod panel's per-district files.

        The files list every toon the district AI holds, and a bot answers isPlayerControlled too -- so a raw
        count said all three districts were occupied whenever bots were running (200/200/200 with nobody on),
        which would have split the cap three ways from a single player. Bots live at or above bot-do-id-floor
        (100010000) -- the band run.sh reserves so a player is never handed one -- so a toon BELOW the floor is
        a real client. Unreadable files mean "nobody on", the safe direction: the other reading would fill
        every district from one player."""
        try:
            import glob
            floor = config.GetInt('bot-do-id-floor', 100010000)
            out = set()
            for f in glob.glob(os.path.join(MOD_DIR, 'online-*.json')):
                if os.path.basename(f) == 'online-all.json':
                    continue
                try:
                    with open(f) as fh:
                        d = json.load(fh)
                except (OSError, ValueError):
                    continue
                name = d.get('district')
                if not name:
                    continue
                if any((t.get('avId') or 0) < floor for t in (d.get('toons') or [])):
                    out.add(name)
            return out
        except (OSError, ValueError):
            return set()

    def districtCfgRaw(self):
        """{key: {"count": int, "enabled": bool}} as the panel wrote it -- the quota map drops the disabled
        districts, and the cap split needs to know how many are on."""
        try:
            with open(self.botsJson) as f:
                d = json.load(f).get('districts')
        except (OSError, ValueError, AttributeError):
            return {}
        return d if isinstance(d, dict) else {}

    def _readWorldCfg(self):
        """The panel's world cap and idle mode, re-read with the district quotas (both live in the same file,
        and the bot AI re-reads it by mtime so a panel edit applies without a restart)."""
        try:
            m = os.path.getmtime(self.botsJson)
        except OSError:
            return
        if m == getattr(self, 'worldCfgMtime', None):
            return
        self.worldCfgMtime = m
        try:
            with open(self.botsJson) as f:
                d = json.load(f)
        except (OSError, ValueError, AttributeError):
            return
        try:
            self.worldCap = max(1, min(WORLD_CAP_MAX, int(d.get('cap', 0))))
        except (TypeError, ValueError):
            self.worldCap = 0
        mode = d.get('idle', 'auto')
        mode = {'never': 'off'}.get(mode, mode)      # the old "never" is now "off"
        self.spawnMode = mode if mode in ('always', 'auto', 'idle', 'off') else 'auto'

    def idleAll(self):
        """True when NOTHING spawns. "off" is the only unconditional yes: it is the panel's "no bot spawns".
        "idle" is "always, with __playing gating it" -- the same split as auto, but the whole population stops
        when no real player is online. "always" fills whatever the request says; "auto" leaves an empty district
        at zero through capShare rather than through here."""
        if self.spawnMode == 'off':
            return True
        if self.spawnMode == 'idle':
            return not self.playing
        return False

    def districtCfg(self):
        """the panel's per-district config, re-read when the file changes (mtime). {key: quota} for the keys
        that are on; an empty result means "no config yet"."""
        try:
            m = os.path.getmtime(self.botsJson)
        except OSError:
            return {}
        if m == self.districtsMtime and (self.districtsCache or self.districtsConfigured):
            return self.districtsCache
        self.districtsMtime = m
        try:
            with open(self.botsJson) as f:
                d = json.load(f).get('districts')
        except (OSError, ValueError, AttributeError):
            d = None
        out = {}
        self.districtsConfigured = isinstance(d, dict) and bool(d)
        if self.districtsConfigured:
            for key, entry in d.items():
                if isinstance(entry, dict):
                    if not entry.get('enabled', True):
                        continue
                    count = entry.get('count', 0)
                else:
                    count = entry
                try:
                    count = max(0, min(int(count), MAX_DISTRICT_BOTS))
                except (TypeError, ValueError):
                    continue
                out[str(key)] = count
        self.districtsCache = out
        if out != getattr(self, 'districtsLast', None):
            self.districtsLast = out
            self.notify.info('[TTBOTS] director: per-district bot limits %s' % (
                ', '.join('%s=%d' % (k, v) for k, v in sorted(out.items())) or 'none'))
        return out

    def eligible(self, bot, area):
        """May this bot stand here? (Where the director PUTS it is placeable().)"""
        rule = ELIGIBLE.get(area.kind)          # P8b: Cog HQ places have their own rule
        if rule is not None:
            return not bot.pinned and rule(bot, area)
        if bot.pinned:
            return area.id == bot.home
        if bot.crew:
            # PROGRESSION: the crew lives in Cog HQ; its home playground only to heal / restock (the Cog HQ code
            # sends it there and fetches it back), never a street
            return area.kind == 'playground' and area.id == bot.home
        # PROGRESSION: a progressing toon goes where it has got to: its tier's hood, hoods it can teleport to, TTC
        return area.id in SHARED or area.hood in bot.reach()

    def placeable(self, bot, area):
        """PROGRESSION: where the director may send a bot (fill, spare, rotate): the crew only to Cog HQ places.
        SPLIT: also, only inside the bot's own district — every district holds the same hood ids, so without
        this a bot placed for district A would be activated into district B."""
        if bot.districtId is not None and bot.districtId not in self.districtViews:
            return False                     # its district is down: nowhere to put it
        if bot.crew and area.kind != 'coghq':
            return False
        return self.eligible(bot, area)

    @staticmethod
    def anchored(bot):
        """PROGRESSION: an anchored activity (a toon waiting at a building door for help) is never pulled."""
        return bot.activity is not None and getattr(bot.activity, 'anchored', False)

    def __pace(self, now):
        """PROGRESSION (owner 1a): playing = a real player on the district: the district's avatar count minus our
        toons on the AI, or a real toon seen in a view. ON after 10 s of one, OFF after 120 s of none."""
        seen = len(self.players)
        count = None
        if self.statsView is not None:
            o = self.statsView.first('ToontownDistrictStats')
            if o is not None:
                count = (o.get('setAvatarCount') or (None,))[0]
        onAi = sum(1 for b in self.bots.values() if b.state in ('activating', 'present', 'leaving'))
        byCount = max(0, count - onAi) if count is not None else 0
        self.realOnline = max(seen, byCount)
        self.paceCounts = (count, onAi, seen)
        if self.realOnline > 0:
            self._paceOffSince = None
            if self._paceOnSince is None:
                self._paceOnSince = now
            if not self.playing and now - self._paceOnSince >= PLAYING_ON_AFTER:
                self.playing = True
                self.playingWhy = 'district count %s - bots on the AI %d = %d, real toons seen %d' % (
                    count, onAi, byCount, seen)
                self.notify.info('[TTBOTS] PLAYING ON: %s' % self.playingWhy)
        else:
            self._paceOnSince = None
            if self._paceOffSince is None:
                self._paceOffSince = now
            if self.playing and now - self._paceOffSince >= PLAYING_OFF_AFTER:
                self.playing = False
                self.playingWhy = 'nobody for %ds (district count %s, bots on the AI %d)' % (
                    PLAYING_OFF_AFTER, count, onAi)
                self.notify.info('[TTBOTS] PLAYING OFF: %s' % self.playingWhy)

    def __progressPass(self, now):
        """PROGRESSION: the one-time reset of bots that were online at district-up, the registry copy of each
        toon's tier / reach, and bots-progress.txt."""
        if now - self.lastReset >= 30.0:
            self.lastReset = now
            try:
                progress_pool.resetOffline(self)
            except Exception:
                self.error('progress reset', traceback.format_exc())
        if now - self.lastProgress >= 60.0:
            self.lastProgress = now
            try:
                progress_pool.remember(self)
            except Exception:
                self.error('progress remember', traceback.format_exc())
            progress_pool.writeProgress(self)

    def __rollTargets(self, repick=True):
        """Every 900 s: a fresh random pick per area, fitted to the pool. POP: repick=False only re-fits the
        same picks to a new out-of-sight share (no reshuffle: every moved toon is a DB write)."""
        areas = list(self.world.areas.values())
        for a in areas:
            key = 'ttc' if a.id == 2000 else a.kind
            a.min, a.max = AREA_TARGETS.get(a.id) or DEFAULT_TARGETS[key]
            if repick or getattr(a, 'pick', None) is None or not a.min <= a.pick <= a.max:
                a.pick = random.randint(a.min, a.max)
            a.target = a.pick
        # SPLIT (option A): the counters are per district now, so each district needs enough area range to hold
        # its own quota. Without this sum(a.max) ~ 526 was one district's ceiling shared three ways, and a
        # district the panel gave 500 filled to ~60. Widen the ranges by the number of districts the panel has
        # turned on. Applied to the freshly reset base values above, so it is idempotent across the 900 s re-roll.
        live = [d for d in self.districtOrder()
                if (self.districtQuota(d, self.air.districts.get(d, {}).get('name', '?')) or 0) > 0]
        share = max(1, len(live))
        if share > 1:
            for a in areas:
                a.min *= share
                a.max *= share
        # scale so the total fits the online pool (cap): all of it online, inside every range
        # The panel's world cap is the pool this district may fill, so it scales the AREA targets too --
        # otherwise the areas aim for sum(a.max) (~526) and only the quota stops the overflow, which leaves the
        # spread wrong even when the population is right.
        share = self.capShare()
        cap = min(self.cap if share is None else share, len(self.pool.specs))
        # POP: targets count bots in sight, so keep part of the pool for the ones out of it (in shops, trolley
        # games, doors' quiet zones): the share measured now, never under HIDDEN_SHARE
        self.rollHidden = getattr(self, 'hidden', 0)
        cap -= max(int(cap * HIDDEN_SHARE), self.rollHidden + 5)
        lo, hi = sum(a.min for a in areas), sum(a.max for a in areas)
        s = sum(a.target for a in areas)
        for a in areas:
            if s > cap and s > lo:
                a.target = int(round(a.min + (a.target - a.min) * (cap - lo) / float(s - lo)))
            elif s < cap and hi > s:
                a.target = int(round(a.target + (a.max - a.target) * (cap - s) / float(hi - s)))
            # the scale-up factor (cap - s) / (hi - s) is > 1 whenever cap > hi, which pushes a target past its
            # own range max (TTC 42 -> 104 with a max of 50). An area then fills to the inflated target, is
            # thinned back to its max by 'over max', and refills: that churn is what held the population at a
            # plateau. Clamp to the range so the target is a place an area can actually hold.
            a.target = max(a.min, min(a.target, a.max))
        for a in areas:
            a.baseTarget = a.target
        self.lastFit = globalClock.getRealTime()
        if repick:
            self.lastRoll = self.lastFit
        self.notify.info('[TTBOTS] targets: total %d (cap %d): %s' % (
            sum(a.target for a in areas), cap, ' '.join('%s=%d' % (a.id, a.target) for a in areas)))

    def __direct(self, now):
        self.__readSwitch()
        self.__districtLimits(now)                 # SPLIT: the panel's counts, re-read live
        self.__syncStep(now)
        self.__pace(now)                              # PROGRESSION
        self.__progressPass(now)
        self.halloween.tick(now)
        if now - getattr(self, 'lastAudit', 0.0) >= 60.0 and self.air.districtId and hasattr(self.air, 'auditViews'):     # P10 view invariants
            self.lastAudit = now
            self.air.auditViews(self)
        if now - self.lastRoll > 900.0:
            self.__rollTargets()
        for k in [k for k, u in self.warm.items() if u < now]:
            del self.warm[k]
        # SPLIT (option A): one counter set per district. Every district holds the same hood ids, so a single
        # set of counters made the three districts share one population budget -- sum(a.max) ~ 526 for the
        # whole world, which is why a district the panel gave 500 filled to ~60 and stopped.
        counts = self.__perDistrictCounts()
        online = sum(sum(c.values()) for c in counts.values())
        self.__visibleCounts(counts)                 # sweep fix: a playground counts only who stands in it
        if abs(getattr(self, 'hidden', 0) - getattr(self, 'rollHidden', 0)) > 12 and now - self.lastFit > 180.0:
            self.__rollTargets(repick=False)         # POP: the share out of sight moved: re-fit the targets to the pool
        self.load.update(now)                       # P10b: watched zones (full-rate broadcasts)
        for a in self.world.areas.values():          # P7: the street a real player is on is busy
            if a.kind == 'street':
                base = getattr(a, 'baseTarget', a.target)
                if a.players:          # POP: his view (the visgroups his client has open) gets 9-13 toons
                    a.target = getattr(a, 'viewTarget', None) or random.randint(*WATCHED_VIEW)
                    a.viewTarget = a.target
                    if self.areaAll.get(a, 0) >= STREET_HARD_MAX:
                        a.target = min(a.target, counts.get(a, 0))
                else:
                    a.viewTarget = None
                    a.target = base
        if not self.enabled or self.idleAll():
            self.__drain(now)
        else:
            self.__recall(now, counts)
            # SPLIT (option A): fill each district against its OWN counters, so the /mod panel's count for a
            # district is its population. Login/move budget is shared: each district draws from the same
            # per-tick allowance, spent in district order.
            # The unassigned group is this process's SPARE pool, not a district: bots the release loop freed
            # (districtId None) land under counts[None], and filling it with no quota used sum(a.max) -- the
            # whole world's target -- so a district that had just been switched off refilled to 400 anyway, and
            # the world blew its cap. Spares fill only up to what this district's share allows.
            self.__lastCounts = counts
            for did in sorted(counts, key=lambda d: (d is None, d)):
                self.__fill(now, counts[did], online, did if did is not None else self.ownDistrictId())
            self.__rotate(now, counts)
            self.__freeBots(now)
        self.__streetSample(now)
        space.sample(self, now)                      # personal space proof sampler (<run>/bots-gaps.on)
        if now - self.lastStatus >= 5.0:
            self.lastStatus = now
            self.__writeStatus(counts)

    def __streetSample(self, now):
        """STREET LIFE proof sampler: while <run>/bots-street.on exists, once a director second, every bot on a
        street a real player is on (zone, x, y, activity, label, walking, battle) and the street's battles, plus
        the SpeedChat lines bots said there, go to <run>/bots-street.jsonl."""
        if not os.path.exists(os.path.join(self.runDir, 'bots-street.on')):
            self.streetLog = None
            return
        if self.streetLog is None:
            self.streetLog = []
            return
        from toontown.bots.activities.battle import streetBattles
        rows = []
        for a in self.world.areas.values():
            if a.kind != 'street' or not a.players:
                continue
            bts = []
            for o in streetBattles(self, a):
                m, p = o.get('setMembers'), o.get('setPosition')
                if m and p:
                    bts.append([o.doId, round(p[0], 1), round(p[1], 1), list(m[6]), [t for t in m[6] if t not in self.bots]])
            bs = []
            for b in self.bots.values():
                if b.area is a and b.state == 'present' and b.zoneId in a.zones:
                    act = b.activity
                    bs.append([b.avId, b.zoneId, round(b.pos[0], 1), round(b.pos[1], 1), act.name if act else None,
                               getattr(act, 'label', None), bool(b.path), getattr(act, 'phase', None)])
            says = [s for s in self.streetLog if s[2] in a.zones]
            rows.append({'t': round(now, 2), 'area': a.id, 'battles': bts, 'bots': bs, 'says': says})
        self.streetLog = []
        try:
            with open(os.path.join(self.runDir, 'bots-street.jsonl'), 'a') as f:
                f.write(''.join(json.dumps(r) + '\n' for r in rows))
        except Exception:
            self.error('street sample', traceback.format_exc())

    def __priority(self, a, counts):
        # real player there first, then warm (neighbours / his loading hood), then home-hood places
        # before the shared ones (they take the hoods' leftovers), then the emptiest
        return (0 if a.players else (1 if a.id in self.warm else 2), a.id in SHARED,
                -(a.target - counts.get(a, 0)) / float(max(a.target, 1)))

    def __fill(self, now, counts, online, districtId=None):
        logins, moves = self.loginsPerSec, self.movesPerSec
        # SPLIT (option A): this district's own quota is its population ceiling. Without it a district filled
        # only to sum(a.max) shared across all districts (~526), so 500 in the panel meant ~60 in the world.
        quota = self.districtQuota(districtId, self.districtName(districtId)) \
            if districtId is not None else None
        # The panel's WORLD cap is the ceiling that matters: bot-cap is per process (1650 each, so 4950 world)
        # and only ever gated this loop, which is why the world reached 1184 toons. When the panel sets a cap
        # it REPLACES bot-cap here rather than sitting beside it.
        share = self.capShare()
        if share is not None:
            quota = share if quota is None else min(quota, share)
        if quota is not None:
            held = sum(counts.values())
            room = quota - held
            if room <= 0:
                return                               # this district is at its count: leave it alone
        # the budget counters are shared across districts within one tick
        budget = [logins, moves]
        online = sum(counts.values())                # this district's own population
        # POP: an unwatched place is refilled only once it is FILL_SLACK short (a toon stepping into a shop and out
        # again moves nobody); where a real player is (or is about to be) it is kept exact
        need = [a for a in self.world.areas.values() if counts.get(a, 0) < a.target - (
            FILL_SLACK if a.kind in VISIBLE_KINDS and not a.players and a.id not in self.warm else 0)]
        need.sort(key=lambda a: self.__priority(a, counts))
        offline = [b for b in self.bots.values() if b.state == 'offline' and self.load.mayLogin(b, now)   # P10b
                   and not progress_pool.waitingReset(self, b)            # PROGRESSION: fresh toons only
                   # A SPARE (districtId None) is this process's own toon and may fill its district: the
                   # release loop frees bots exactly this way, so requiring a match on districtId left the
                   # pool empty after a district switch -- 667 offline toons, quota 400, and nothing to send.
                   and (districtId is None or b.districtId in (None, districtId))]
        random.shuffle(offline)
        offline.sort(key=lambda b: STYLE_RANK.get(b.style, 1))          # PROGRESSION: grinders log in first
        for a in need:
            while counts.get(a, 0) < a.target and (quota is None or online < quota):
                bot = None
                if budget[0] > 0 and online < self.cap:
                    bot = next((b for b in offline if self.placeable(b, a)), None)
                    if bot is not None:
                        offline.remove(bot)
                        budget[0] -= 1
                        online += 1
                if bot is None and budget[1] > 0:
                    bot = self.__spareFrom(a, counts)
                    if bot is not None:
                        counts[bot.area] -= 1
                        budget[1] -= 1
                if bot is None:
                    break
                counts[a] = counts.get(a, 0) + 1
                self.fillAttempts = getattr(self, 'fillAttempts', 0) + 1
                self.__send(bot, a, 'fill')
        # areas over target with nobody else needing their bots: log the extra ones out
        thin = 2
        for a, n in counts.items():
            if a is None:
                continue
            if a.kind == 'street' and a.players:
                continue        # POP: his view is counted there, not the street; never thin what he watches
            while n > a.max and thin > 0:
                bot = self.__freeIn(a)
                if bot is None:
                    break
                n -= 1
                counts[a] = n
                thin -= 1
                self.__send(bot, None, 'over max')

    def __recall(self, now, counts):
        """POP: a watched street short in his view: free bots already on that street but out of his view take a
        fresh street walk that heads his way (spots near him), before more toons are pulled onto the street.
        SPLIT: `counts` is {districtId: {area: n}}; only the district a bot is in is tallied against."""
        from toontown.bots.activities.street import StreetWalk
        rec = self.__dict__.setdefault('recalled', {})
        for k in [k for k, u in rec.items() if u < now]:
            del rec[k]
        for a, v in getattr(self, 'viewed', {}).items():
            for per in counts.values():
                short = a.target - per.get(a, 0)
                if short <= 0:
                    continue
                free = [b for b in self.bots.values()
                        if b.area is a and b.state == 'present' and b.travel is None
                        and not b.pinned and b.zoneId in a.zones and b.zoneId not in v and b.avId not in rec
                        and not self.anchored(b)
                        and (b.activity is None
                             or (b.activity.name == 'streetwalk' and getattr(b.activity, 'visit', None) is None))]
                random.shuffle(free)
                for b in free[:min(short, 3)]:
                    act = StreetWalk(b)
                    act.forceNear = True
                    b.stopWalking()
                    if b.startActivity(act):
                        rec[b.avId] = now + 40.0
                        per[a] = per.get(a, 0) + 1
                        b.nextTick = min(b.nextTick, now)
                        self.count('in', 'recall')

    def __spareFrom(self, dest, counts):
        """A free bot, eligible for dest, standing in an area that is over its target (or, for a
        home-hood place, in a shared place that is above its minimum). SPLIT: only bots of the district being
        filled are candidates -- `counts` is that district's counter set, so a bot from another district would
        be read against the wrong tally."""
        free = [b for b in self.bots.values() if b.state == 'present' and b.travel is None and not b.pinned
                and b.area is not None and b.area is not dest and self.placeable(b, dest) and not self.anchored(b)
                and (b.activity is None or b.activity.interruptible)]
        cands = [b for b in free if counts.get(b.area, 0) > b.area.target]
        if not cands and dest.id not in SHARED:
            cands = [b for b in free if b.area.id in SHARED and counts.get(b.area, 0) > b.area.min]
        if not cands and dest.players:
            # P7: a place a real player is in may borrow from unwatched places above their minimum
            cands = [b for b in free if not b.area.players and counts.get(b.area, 0) > b.area.min]
        if not cands and dest.players:
            # POP: the pool is spent: unwatched places that are not his neighbours run lean for him
            cands = [b for b in free if not b.area.players and b.area.id not in self.warm
                     and b.area.kind in VISIBLE_KINDS and counts.get(b.area, 0) > int(b.area.min * LEAN)]
        return random.choice(cands) if cands else None

    def __freeIn(self, area):
        cands = [b for b in self.bots.values() if b.area is area and b.state == 'present' and b.travel is None
                 and not b.pinned and not self.anchored(b) and (b.activity is None or b.activity.interruptible)]
        return random.choice(cands) if cands else None

    def __send(self, bot, dest, why):
        tr = BotTravel(self, bot, dest, logout=dest is None, why=why)
        bot.travel = tr
        try:
            tr.begin()
        except Exception:
            bot.travel = None
            self.error('travel begin', traceback.format_exc())
        bot.nextTick = min(bot.nextTick, globalClock.getRealTime())

    def travel(self, bot, dest, why='activity', via=None):
        """Public travel API for activities (P4/P7): send a present bot to area dest the way the
        director would (via='tunnel': it stands at the tunnel into dest). The activity ends."""
        if bot.state != 'present' or bot.travel is not None:
            return False
        tr = BotTravel(self, bot, dest, logout=dest is None, why=why, via=via)
        bot.travel = tr
        try:
            tr.begin()
        except Exception:
            bot.travel = None
            self.error('travel begin', traceback.format_exc())
            return False
        bot.nextTick = min(bot.nextTick, globalClock.getRealTime())
        return True

    def botsIn(self, area):
        """Bots counted in an area (present there, or on their way in)."""
        return self.__countIn(area)

    def __rotate(self, now, counts):
        """The regulars move around: every rotateEvery s one bot walks, tunnels or teleports to
        another place it belongs (or logs out for a while, and another logs in). SPLIT: a bot rotates within
        its own district, and against that district's counters."""
        if now - getattr(self, '_lastRotate', 0.0) < self.rotateEvery:
            return
        self._lastRotate = now
        movers = [b for b in self.bots.values() if b.state == 'present' and b.travel is None and not b.pinned
                  and now - b.arrivedAt > 90.0 and b.area is not None and not self.anchored(b)
                  and (b.activity is None or b.activity.interruptible)]
        if not movers:
            return
        bot = random.choice(movers)
        src = bot.area
        per = counts.get(bot.districtId)
        if per is None:
            return
        if per.get(src, 0) - 1 < src.min:
            return
        offline = [b for b in self.bots.values() if b.state == 'offline' and self.placeable(b, src)
                   and not progress_pool.waitingReset(self, b)]
        if offline and random.random() < 0.15:
            per[src] -= 1
            self.__send(bot, None, 'rotate: log out')        # an offline regular refills it next tick
            return
        # neighbours are likelier (walk through the tunnel), anywhere it belongs otherwise
        dests = [a for a in self.world.areas.values() if a is not src and self.placeable(bot, a)
                 and per.get(a, 0) + 1 <= a.max]
        if not dests:
            return
        nbs = [a for a in dests if a.id in src.tunnels]
        dest = random.choice(nbs) if nbs and random.random() < 0.6 else random.choice(dests)
        per[src] -= 1
        per[dest] = per.get(dest, 0) + 1
        self.__send(bot, dest, 'rotate')

    def __drain(self, now):
        budget = 10
        for bot in list(self.bots.values()):
            if budget <= 0:
                break
            if bot.state == 'present' and (bot.travel is None or not bot.travel.logout):
                if bot.travel is not None:
                    continue
                self.__send(bot, None, 'switched off')
                budget -= 1

    def __freeBots(self, now):
        for bot in self.bots.values():
            if bot.state != 'present' or bot.travel is not None or bot.activity is not None:
                continue
            if now - bot.freeSince < 0.5:
                continue
            # PROGRESSION (owner 1a): nobody real online -> no progress activity starts (running ones finish)
            choices = [c for c in activities.REGISTRY if c.weight > 0 and (self.playing or not getattr(c, 'progress', False))
                       and c.runsIn(bot)]
            if not choices:
                continue
            total = sum(c.weight for c in choices)
            r = random.uniform(0, total)
            for cls in choices:
                r -= cls.weight
                if r <= 0:
                    break
            bot.startActivity(cls(bot))
            bot.nextTick = min(bot.nextTick, now)

    # ---- status ------------------------------------------------------------------------------
    def __writeStatus(self, counts):
        areas = sorted(self.world.areas.values(), key=lambda a: (a.hood not in SHARED, a.hood, a.id))
        online = sum(1 for b in self.bots.values() if b.state != 'offline')
        ticks = sorted(self.tickMs) or [0.0]
        data = {
            'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'uptime': int(time.time() - self.started),
            'enabled': self.enabled, 'playing': self.playing, 'playingWhy': self.playingWhy,
            'realOnline': self.realOnline, 'paceCounts': getattr(self, 'paceCounts', None), 'online': online, 'hidden': getattr(self, 'hidden', 0), 'bots': len(self.bots),
            'pool': len(self.pool.specs), 'poolPending': len(self.pool.pending), 'cap': self.cap,
            'players': sorted(self.players.items()), 'errors': self.errors, 'errorLog': self.errorLog,
            'arrivals': self.stats['in'], 'departures': self.stats['out'],
            'views': getattr(self.air, 'viewAudit', None), 'clock': getattr(self, 'clockStats', None),
            'resyncAnswers': getattr(self, 'resyncAnswers', 0),
            'tickMs': {'avg': round(sum(ticks) / len(ticks), 2), 'p50': round(ticks[len(ticks) // 2], 2), 'p99': round(ticks[int(len(ticks) * 0.99) - 1], 2),
                       'max': round(ticks[-1], 2)},
            'areas': [{'id': a.id, 'name': a.name, 'n': sum(per.get(a, 0) for per in counts.values()),
                       'target': a.target, 'min': a.min,
                       'max': a.max, 'players': len(a.players), 'all': getattr(self, 'areaAll', {}).get(a, 0),
                       'present': sum(1 for b in self.bots.values() if b.area is a and b.state == 'present'
                                      and b.travel is None)} for a in areas],
            # SPLIT (option A): per-district population, so the panel's count is checkable against reality
            'districts': {str(d): sum(per.values()) for d, per in counts.items()},
            'districtQuotas': {str(d): self.districtQuota(d, self.districtName(d))
                               for d in self.air.districts},
            # WHICH district this process is. The panel (online-<district>.json, written by each district AI
            # from its own doId2do) and this file disagreed for several rounds: the bots here believed they were
            # in Toon Valley while the panel showed the other two districts empty. Naming the district and its
            # population lets the two be compared directly instead of inferred.
            'ownDistrict': self.districtName(self.ownDistrictId()) if self.ownDistrictId() else None,
            'ownDistrictId': self.ownDistrictId(),
            # The world cap's inputs, so "why is this district at N" is answerable from the status file alone:
            # the mode, the cap, who is on, and what THIS district's share came out as. Without these the
            # cap-not-being-respected report could only be answered by reading code.
            'spawnMode': self.spawnMode, 'worldCap': self.worldCap,
            'capShare': self.capShare(),
            'occupied': sorted(self.occupiedNames()),
            # why the fill is or is not running: the quota it computed, and how far the areas are from target.
            # "share says 600 but nothing spawns" could only be answered by reading code until this existed.
            # what the pool is doing: "0 online with a quota of 400" needs the bot STATES to explain. If every
            # toon is 'activating' or waiting on a reset, the fill loop has nothing it may log in.
            'botStates': dict(collections.Counter(b.state for b in self.bots.values())),
            'offlineEligible': sum(1 for b in self.bots.values()
                                   if b.state == 'offline'
                                   and self.load.mayLogin(b, globalClock.getRealTime())
                                   and not progress_pool.waitingReset(self, b)),
            'fillAttempts': getattr(self, 'fillAttempts', 0),
            'assigned': sum(1 for b in self.bots.values() if b.districtId is not None),
            'spare': sum(1 for b in self.bots.values() if b.districtId is None),
            'onlineByState': dict(collections.Counter(
                b.state for b in self.bots.values() if b.state != 'offline')),
            'countsShape': {str(k): len(v) for k, v in (getattr(self, '__lastCounts', {}) or {}).items()},
            'countsTotal': sum(sum(v.values()) for v in (getattr(self, '__lastCounts', {}) or {}).values()),
            'loginHold': getattr(self.load, 'loginHold', 0.0),
            'now': globalClock.getRealTime(),
            'fillQuota': self.districtQuota(self.ownDistrictId(), self.districtName(self.ownDistrictId())),
            'fillTarget': sum(a.target for a in self.world.areas.values()),
            'fillNeed': sum(1 for a in self.world.areas.values()
                            if sum(c.get(a, 0) for c in getattr(self, '__lastCounts', {}).values())
                            < a.target),
            'enabled': self.enabled, 'idleAll': self.idleAll(), 'playing': self.playing,
            # SLOW MOTION: where the tick's time goes, so a rate that will not rise can be traced to a phase
            'prof': space.prof(),
            'dueServiced': self.dueServiced,
            'idleDistricts': sorted(self.idleDistricts),
        }
        lines = ['TTBOTS  %s  up %ds  Enabled=%s  online %d / %d bots (pool %d, %d still to create in the DB)'
                 % (data['time'], data['uptime'], 'ON' if self.enabled else 'OFF', online, len(self.bots),
                    data['pool'], data['poolPending']),
                 'real players: %s' % (', '.join('%s@%s' % p for p in data['players']) or 'none'),
                 # WHICH district this process fills, and whether the /mod panel agrees. The panel and this file
                 # disagreed for several rounds (every toon in Toon Valley while its two siblings sat empty), and
                 # neither said so in words, so say it here.
                 'DISTRICT: this process serves %s (%s), holding %d -- the panel counts what its own district AI '
                 'sees, so compare against /mod/online-all.json'
                 % (data.get('ownDistrict'), data.get('ownDistrictId'), online),
                 'PROGRESSION: playing=%s (%s); real online now %d (district count, bots on the AI, seen: %s)' % (
                     'ON' if self.playing else 'OFF', self.playingWhy, self.realOnline, getattr(self, 'paceCounts', None)),
                 'POP: bots = SEEN there (a watched street: in his view); all = every bot of the area; out of sight %d'
                 % getattr(self, 'hidden', 0) + ' %s' % sorted(getattr(self, 'hiddenBy', {}).items(), key=lambda kv: -kv[1]),
                 '%-6s %-26s %5s %7s %8s %8s %5s' % ('area', 'name', 'bots', 'target', 'range', 'players', 'all')]
        for r in data['areas']:
            flag = '' if r['min'] <= r['n'] <= r['max'] else '  <-- outside range'
            lines.append('%-6s %-26s %5d %7d %8s %8d %5d%s' % (r['id'], r['name'], r['n'], r['target'],
                                                               '%d-%d' % (r['min'], r['max']), r['players'], r['all'], flag))
        lines.append('total %d (target %d)' % (sum(r['n'] for r in data['areas']),
                                               sum(r['target'] for r in data['areas'])))
        lines.append('arrivals:   ' + (', '.join('%s %d' % kv for kv in sorted(self.stats['in'].items())) or '-'))
        lines.append('departures: ' + (', '.join('%s %d' % kv for kv in sorted(self.stats['out'].items())) or '-'))
        lines.append('tick ms: avg %.2f p99 %.2f max %.2f' % (data['tickMs']['avg'], data['tickMs']['p99'],
                                                                data['tickMs']['max']))
        lines.append('views: %s; battle delivery %s' % ((getattr(self.air, 'viewAudit', None) or {}).get('last') or '-',          # P10
                                                       getattr(getattr(self, 'delivery', None), 'totals', None)))
        lines.append('clock: %s, resync answers %d, resync suggestions to players %d' % (
            getattr(self, 'clockStats', None), getattr(self, 'resyncAnswers', 0), getattr(self, 'peerSuggests', 0)))
        # walking on the spot: a walk/run anim, but no move since the last status (5 s)
        odd = []
        for bot in self.bots.values():
            if bot.state == 'present' and bot.anim in ('walk', 'run') and bot.zoneId is not None:
                last = getattr(bot, '_statusPos', None)
                still = last is not None and (bot.pos - last).length() < 0.05
                bot._statusStill = getattr(bot, '_statusStill', 0) + 1 if still else 0
                if bot._statusStill >= 2:       # two status periods in a row (10 s), not a walk just begun
                    now = globalClock.getRealTime()
                    odd.append('%s %s z%s %s path%d travel=%s act=%s next%+.1f last%+.1f speed%.1f pos%s p0%s' % (
                        bot.avId, bot.name, bot.zoneId, bot.anim, len(bot.path),
                        bot.travel.phase if bot.travel else None, bot.activity.name if bot.activity else None,
                        bot.nextTick - now, bot.lastTick - now, bot.speed, tuple(round(c, 1) for c in bot.pos),
                        tuple(round(c, 1) for c in bot.path[0][:3]) if bot.path else None)
                        + ' diag(advance calls, dist, walkTo calls)=%s' % (getattr(bot, 'diag', None),))
            bot._statusPos = Point3(bot.pos)
        data['walkingOnTheSpot'] = odd
        from toontown.bots import BotToon as _bt
        data['posSamples'] = _bt.SAMPLES[0]
        lines.append('position samples: %d' % _bt.SAMPLES[0])
        lines.append('walking on the spot: %d%s' % (len(odd), ''.join('\n  ' + o for o in odd[:5])))
        self.load.checkAllOnline(sum(1 for b in self.bots.values() if b.state == 'present'), len(self.bots))
        data['load'] = dict(self.load.stats, watchedAreas=len(self.load.watchedAreas))        # P10b
        lines.append(self.load.line())
        lines.append('errors: %d%s' % (self.errors, ''.join('\n  ' + e for e in self.errorLog)))
        try:
            os.makedirs(self.runDir, exist_ok=True)
            for name, text in (('bots-status.txt', '\n'.join(lines) + '\n'),
                               ('bots-status.json', json.dumps(data))):
                tmp = os.path.join(self.runDir, name + '.new')
                with open(tmp, 'w') as f:
                    f.write(text)
                os.replace(tmp, os.path.join(self.runDir, name))
            # run-speed proof: every finished walk-map move since the last status, only while the switch exists
            from toontown.bots import BotToon as _bt
            if os.path.exists(os.path.join(self.runDir, 'bots-moves.on')):
                sent = getattr(self, 'movesSent', None)
                fresh = [m for m in _bt.MOVES if m[1] > sent] if sent is not None else []
                if _bt.MOVES:
                    self.movesSent = _bt.MOVES[-1][1]
                if fresh:
                    with open(os.path.join(self.runDir, 'bots-moves.jsonl'), 'a') as f:
                        f.write(''.join(json.dumps(m) + '\n' for m in fresh))
            else:
                self.movesSent = None
        except Exception:
            self.error('status file', traceback.format_exc())

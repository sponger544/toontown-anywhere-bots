import builtins

class game:
    name = 'toontown'
    process = 'client'


builtins.game = game()
from panda3d.core import (
    ConfigVariableBool,
    ConfigVariableDouble,
    ConfigVariableString,
    Filename,
    HTTPClient,
    Loader,
    loadPrcFile,
    TextNode,
    Thread,
    VBase3,
    Vec4
)

import time
_tta_start_t0 = time.perf_counter()
def _tta_start_mark(label):
    print('TTA startup timing: %s at %.1fs' % (label, time.perf_counter() - _tta_start_t0))
import sys
try:
    launcher
except:
    if __debug__:
        loadPrcFile('etc/Configrc.prc')

    from toontown.launcher.ToontownDummyLauncher import ToontownDummyLauncher
    launcher = ToontownDummyLauncher()
    builtins.launcher = launcher

launcher.setRegistry('EXIT_PAGE', 'normal')
pollingDelay = 0.5
print('ToontownStart: Polling for game2 to finish...')
while not launcher.getGame2Done():
    time.sleep(pollingDelay)

print('ToontownStart: Game2 is finished.')
print('ToontownStart: Starting the game.')
if launcher.isDummy():
    http = HTTPClient()
else:
    http = launcher.http

tempLoader = Loader()
backgroundNode = tempLoader.loadSync(Filename('phase_3/models/gui/loading-background'))
from direct.gui import DirectGuiGlobals
print('ToontownStart: setting default font')
from . import ToontownGlobals
DirectGuiGlobals.setDefaultFontFunc(ToontownGlobals.getInterfaceFont)
launcher.setPandaErrorCode(7)
from .ToonBaseGlobal import base
if base.win == None:
    print('Unable to open window; aborting.')
    sys.exit()

launcher.setPandaErrorCode(0)
launcher.setPandaWindowOpen()
ConfigVariableDouble('decompressor-step-time').setValue(0.01)
ConfigVariableDouble('extractor-step-time').setValue(0.01)
backgroundNodePath = aspect2d.attachNewNode(backgroundNode, 0)
backgroundNodePath.setPos(0.0, 0.0, 0.0)
backgroundNodePath.setScale(render2d, VBase3(1))
backgroundNodePath.find('**/fg').setBin('fixed', 20)
backgroundNodePath.find('**/bg').setBin('fixed', 10)
base.graphicsEngine.renderFrame()
DirectGuiGlobals.setDefaultRolloverSound(base.loader.loadSfx('phase_3/audio/sfx/GUI_rollover.ogg'))
DirectGuiGlobals.setDefaultClickSound(base.loader.loadSfx('phase_3/audio/sfx/GUI_create_toon_fwd.ogg'))
_tta_start_mark('before default dialog model load')
DirectGuiGlobals.setDefaultDialogGeom(loader.loadModel('phase_3/models/gui/dialog_box_gui'))
_tta_start_mark('after default dialog model load')
from . import TTLocalizer
from otp.otpbase import OTPGlobals
OTPGlobals.setDefaultProductPrefix(TTLocalizer.ProductPrefix)
if base.musicManagerIsValid:
    music = base.musicManager.getSound('phase_3/audio/bgm/tt_theme.ogg')
    if music:
        music.setLoop(1)
        music.setVolume(0.9)
        music.play()

    print('ToontownStart: Loading default gui sounds')
    _tta_start_mark('before default rollover sound load')
    DirectGuiGlobals.setDefaultRolloverSound(base.loader.loadSfx('phase_3/audio/sfx/GUI_rollover.ogg'))
    _tta_start_mark('after default rollover sound load')
    _tta_start_mark('before default click sound load')
    DirectGuiGlobals.setDefaultClickSound(base.loader.loadSfx('phase_3/audio/sfx/GUI_create_toon_fwd.ogg'))
    _tta_start_mark('after default click sound load')
else:
    music = None

_tta_start_mark('before OnscreenText import')
from direct.gui.DirectGui import OnscreenText
_tta_start_mark('after OnscreenText import')
serverVersion = ConfigVariableString('server-version', 'no_version_set').value
print('ToontownStart: serverVersion: ', serverVersion)
version = OnscreenText(serverVersion, pos=(-1.3, -0.975), scale=0.06, fg=Vec4(0, 0, 1, 0.6), align=TextNode.ALeft)
loader.beginBulkLoad('init', TTLocalizer.LoaderLabel, 138, 0, TTLocalizer.TIP_NONE)
_tta_start_mark('before client repository import')
from toontown.distributed.ToontownClientRepository import ToontownClientRepository
_tta_start_mark('after client repository import')
_tta_start_mark('before client repository construction')
cr = ToontownClientRepository(serverVersion, launcher)
_tta_start_mark('after client repository construction')
cr.music = music
del music
base.initNametagGlobals()
base.cr = cr
_tta_start_mark('before end bulk load')
loader.endBulkLoad('init')
_tta_start_mark('after end bulk load')
# (the friend manager is a district object the server sends us, like the time manager: there is no global object 4501 to talk to)
if not launcher.isDummy():
    _tta_start_mark('before startShow')
    base.startShow(cr, launcher.getGameServer())
    _tta_start_mark('after startShow')
else:
    _tta_start_mark('before startShow')
    base.startShow(cr)
    _tta_start_mark('after startShow')

backgroundNodePath.reparentTo(hidden)
backgroundNodePath.removeNode()
del backgroundNodePath
del backgroundNode
del tempLoader
version.cleanup()
del version
builtins.loader = base.loader
autoRun = ConfigVariableBool('toontown-auto-run', 1)
if autoRun and launcher.isDummy() and (not Thread.isTrueThreads() or __name__ == '__main__'):
    try:
        base.run()
    except SystemExit:
        raise
    except:
        from otp.otpbase import PythonUtil
        print(PythonUtil.describeException())
        raise

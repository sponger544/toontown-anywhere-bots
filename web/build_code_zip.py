#!/usr/bin/env python3
"""Build web/root/_packs/_code.zip from this working tree.

Reproducible, self-contained: every input lives inside the repo.

The pack is what the pygbag client boots from (see web/root/tta-ui.js: it
unzips _code.zip and maps _code/* onto the game's sys.path). It must contain
every module the client imports, either directly or through a DC file. The
rule below is "package tree minus the known server-only leftovers", plus
vendored pytz, the three etc/* files, the Open Toontown license/notice and the
web-specific source patches.

Usage:
    python3 web/build_code_zip.py            # write web/root/_packs/_code.zip
    python3 web/build_code_zip.py --dry-run  # report what would ship
    python3 web/build_code_zip.py --check    # rebuild and diff against the
                                             # pack already on disk
"""

import argparse
import hashlib
import io
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                 # repo root (parent of web/)
BUILD = os.path.join(HERE, '_build')         # vendored inputs + patches
OUT = os.path.join(HERE, 'root', '_packs', '_code.zip')
PACKS_JSON = os.path.join(HERE, 'root', 'packs.json')

# --------------------------------------------------------------------------
# What ships.  Each entry is a (source_dir, pack_prefix) pair: the source
# directory is walked, every *.py inside it is added under pack_prefix.
# --------------------------------------------------------------------------
SOURCE_DIRS = [
    ('otp', '_code/otp'),
    ('toontown', '_code/toontown'),
    ('otpy', '_code/otpy'),
]

# Vendored third-party code that ships verbatim (pytz is needed by
# toontown/parties/ToontownTimeManager.py; the client has no stdlib pytz).
VENDOR = [
    (os.path.join(BUILD, 'pytz'), '_code/pytz'),
]

# Individual files that ship verbatim.
FILES = [
    ('etc/Configrc.prc',      '_code/etc/Configrc.prc'),
    ('etc/otp.dc',            '_code/etc/otp.dc'),
    ('etc/toon.dc',           '_code/etc/toon.dc'),
    (os.path.join(BUILD, 'etc', 'twhitelist.dat'), '_code/etc/twhitelist.dat'),
    (os.path.join(BUILD, 'patches', 'NOTICE.txt'), '_code/NOTICE.txt'),
    (os.path.join(BUILD, 'patches', 'LICENSE-OpenToontown'), '_code/LICENSE-OpenToontown'),
]

# Client-specific source overrides: the file under patches/ replaces the tree
# copy of the same relative path.  These carry the web/phone build's tweaks
# (bigger chat buttons + a History button, quest-bubble repositioning,
# startup timing marks, the removed global friend manager).
PATCHES = {}

# Excluded relative paths (relative to their source dir).  These are the
# server/authoring leftovers that are not part of the client's import graph.
EXCLUDE = {
    'bots/BotViewAudit.py',        # P10 battle-audit tool, not loaded at runtime
    'bots/tools/bake_interiors.py',  # authoring tool that bakes interiors.json
}


def collect():
    """Return an ordered list of (pack_path, absolute_source_path)."""
    entries = []
    seen = set()

    for src_dir, prefix in SOURCE_DIRS:
        base = os.path.join(ROOT, src_dir)
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d != '__pycache__')
            for name in sorted(filenames):
                if not name.endswith('.py'):
                    continue
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, base)
                if rel in EXCLUDE:
                    continue
                pack_path = prefix + '/' + rel.replace(os.sep, '/')
                entries.append((pack_path, full))
                seen.add(pack_path)

    for base, prefix in VENDOR:
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d != '__pycache__')
            for name in sorted(filenames):
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, base)
                pack_path = prefix + '/' + rel.replace(os.sep, '/')
                entries.append((pack_path, full))
                seen.add(pack_path)

    for src, pack_path in FILES:
        full = src if os.path.isabs(src) else os.path.join(ROOT, src)
        entries.append((pack_path, full))
        seen.add(pack_path)

    # Patches win over the tree copies (they may share a pack_path with a
    # SOURCE_DIRS entry above, so they are applied last and replace it).
    for rel, patch_src in sorted(PATCHES.items()):
        pack_path = '_code/' + rel
        entries = [e for e in entries if e[0] != pack_path]
        entries.append((pack_path, patch_src))
        seen.add(pack_path)

    return entries


def build(entries):
    """Return (zip_bytes, per-path sha256) deterministically."""
    buf = io.BytesIO()
    hashes = {}
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for pack_path, full in entries:
            data = open(full, 'rb').read()
            info = zipfile.ZipInfo(pack_path, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
            hashes[pack_path] = hashlib.sha256(data).hexdigest()
    return buf.getvalue(), hashes


def update_packs_json(size):
    """Set _code's size in packs.json (the client keys its cache on it).

    packs.json is a flat list of [pack_name, zip_size] pairs.
    """
    import json
    with open(PACKS_JSON) as f:
        packs = json.load(f)
    changed = False
    for p in packs:
        if isinstance(p, list) and len(p) == 2 and p[0] == '_code':
            if p[1] != size:
                p[1] = size
                changed = True
    if changed:
        with open(PACKS_JSON, 'w') as f:
            json.dump(packs, f, separators=(',', ':'))
            f.write('\n')
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true', help='report, do not write')
    ap.add_argument('--check', action='store_true',
                    help='build, diff against the pack on disk, write unless identical')
    args = ap.parse_args()

    entries = collect()
    print('pack entries: %d' % len(entries))

    data, hashes = build(entries)
    print('zip size: %d bytes' % len(data))

    if args.dry_run:
        for pack_path, _ in entries[:20]:
            print('  ', pack_path)
        print('   ... (%d more)' % max(0, len(entries) - 20))
        return 0

    old = None
    if os.path.exists(OUT):
        old = open(OUT, 'rb').read()
        print('existing pack: %d bytes' % len(old))

    if args.check and old == data:
        print('identical — nothing to do')
        return 0

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, 'wb') as f:
        f.write(data)
    print('wrote', OUT)

    if update_packs_json(len(data)):
        print('updated', PACKS_JSON)
    return 0


if __name__ == '__main__':
    sys.exit(main())
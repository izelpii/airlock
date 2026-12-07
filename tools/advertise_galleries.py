#!/usr/bin/env python3
"""
Announce published gallery deployments on the local network (Bonjour / mDNS),
so the Airlock TV app can find them without anyone typing an address.

    documentation/specs/player-api-spec.md, section 16 ("Discovery")

One service per ENABLED deployment, public or locked:

    type     _airlock-gallery._tcp
    name     the deployment's name (deployment.json "name")
    port     the album-gallery port (3001), served over plain HTTP
    TXT      v=1  path=/d/<catalog>/<slug>/  port=3001  scheme=http  locked=0|1
             catalog=<catalog>  slug=<slug>  server=<this machine's name>  sid=<id>

NO HOST IN THE RECORD. The TV resolves the service through Bonjour and connects to
the address it actually reached. A machine has several addresses (Wi-Fi,
Ethernet, a VPN, podman's own 10.88.x network) and the responder answers on each
network with the one that is valid there, which this script could only guess.

`server` is display only (the name shown on the TV). `sid` identifies the SERVER
across address changes: Airlock TV connects to one server, and finds it again by
this id when the router hands the machine a new IP. It is the id the gallery
itself reports at /api/v1/galleries (kept in its state folder, section 17), so a
TV that found the server by Bonjour and one given its IP agree on who it is. Only
when the gallery is too old to say does this fall back to a hashed machine id.

WHY ON THE HOST, NOT IN THE CONTAINER. On macOS the containers run inside the
podman VM, and multicast from there never reaches the home network. The host's
own responder (mDNSResponder through `dns-sd`, or avahi on Linux) does. So this
runs next to start-all.sh, reads the same catalogs folder the gallery mounts,
and holds one `dns-sd -R` registration per deployment.

WHY PORT 3001 OVER HTTP. The gateway redirects :80 to :443, and :443 uses
Airlock's private CA, which Apple TV does not trust. The gallery's own port
answers plain HTTP, and the app only ever connects to local addresses.

WHAT IS REVEALED. Only the names of enabled deployments, to devices on the same
network - the same name a locked deployment's /info already gives anyone with
its address. Disabled deployments are never announced. Nothing else is read:
no album titles, no counts, no passwords.

The folder is rescanned every 30 s, so a deployment published, renamed,
disabled or removed shows up (or disappears) on the TV without a restart.

    python3 tools/advertise_galleries.py             # run until stopped
    python3 tools/advertise_galleries.py --list      # print what would be announced

Standard library only. Started by start-all.sh, stopped by stop-all.sh.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request

SERVICE_TYPE = '_airlock-gallery._tcp'
# The gallery's own rule (gallery-core.mjs SLUG): anything else would 404.
SLUG = re.compile(r'^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$')
MAX_INSTANCE_BYTES = 63          # a DNS label


def log(message):
    print(time.strftime('%Y-%m-%d %H:%M:%S'), message, flush=True)


def default_catalogs_dir():
    if os.environ.get('CATALOGS_HOST_DIR'):
        return os.environ['CATALOGS_HOST_DIR']
    root = os.environ.get('AIRLOCK_ROOT') or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, 'catalogs')


def server_name():
    """A friendly name for this machine, shown on the TV ('Izelpi's MacBook Pro')."""
    if os.environ.get('AIRLOCK_TV_SERVER_NAME'):
        return os.environ['AIRLOCK_TV_SERVER_NAME']
    if sys.platform == 'darwin':
        try:
            name = subprocess.run(['/usr/sbin/scutil', '--get', 'ComputerName'], capture_output=True,
                                  text=True, check=True).stdout.strip()
            if name:
                return name
        except (OSError, subprocess.CalledProcessError):
            pass
    return socket.gethostname().split('.')[0]


def server_id():
    """A stable id for this machine, hashed so the raw hardware id never leaves it."""
    raw = None
    if sys.platform == 'darwin':
        try:
            out = subprocess.run(['/usr/sbin/ioreg', '-rd1', '-c', 'IOPlatformExpertDevice'],
                                 capture_output=True, text=True, check=True).stdout
            match = re.search(r'"IOPlatformUUID" = "([^"]+)"', out)
            raw = match.group(1) if match else None
        except (OSError, subprocess.CalledProcessError):
            pass
    for path in ('/etc/machine-id', '/var/lib/dbus/machine-id'):
        if raw:
            break
        try:
            with open(path, encoding='utf-8') as fh:
                raw = fh.read().strip() or None
        except OSError:
            pass
    raw = raw or socket.gethostname()
    return hashlib.sha256(f'airlock-tv|{raw}'.encode()).hexdigest()[:16]


def read_json(path):
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def instance_name(name):
    """A service instance name: at most 63 UTF-8 bytes, cut on a character."""
    name = ' '.join(str(name).split()) or 'Airlock gallery'
    while len(name.encode('utf-8')) > MAX_INSTANCE_BYTES:
        name = name[:-1]
    return name


def scan(catalogs_dir, port, server, sid):
    """Every enabled deployment, as {key: (instance name, [TXT entries])}."""
    index = read_json(os.path.join(catalogs_dir, 'catalogs.json'))
    if not isinstance(index, dict):
        return {}
    found = {}
    for catalog, directory in sorted(index.items()):
        if not isinstance(catalog, str) or not SLUG.match(catalog) or not isinstance(directory, str):
            continue
        deployments = os.path.join(catalogs_dir, directory, 'cache', 'Deployments')
        try:
            slugs = sorted(os.listdir(deployments))
        except OSError:
            continue
        for slug in slugs:
            if not SLUG.match(slug):
                continue
            dep = os.path.join(deployments, slug)
            meta = read_json(os.path.join(dep, 'deployment.json'))
            if not isinstance(meta, dict) or meta.get('enabled') is False:
                continue
            locked = os.path.exists(os.path.join(dep, '.auth.json'))
            txt = [
                'v=1',
                f'path=/d/{catalog}/{slug}/',
                f'port={port}',
                'scheme=http',
                f'locked={1 if locked else 0}',
                f'catalog={catalog}',
                f'slug={slug}',
                f'server={server}',
                f'sid={sid}',
            ]
            found[f'{catalog}/{slug}'] = (instance_name(meta.get('name') or slug), txt)
    return found


def register_command(name, port, txt):
    if shutil.which('dns-sd'):
        return ['dns-sd', '-R', name, SERVICE_TYPE, 'local', str(port), *txt]
    if shutil.which('avahi-publish-service'):
        return ['avahi-publish-service', name, SERVICE_TYPE, str(port), *txt]
    return None


def gallery_has_player_api(port):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3) as response:
            return bool(json.load(response).get('player_api'))
    except Exception:
        return None          # not answering (yet): say nothing


def gallery_server_id(port):
    """The server id the gallery reports, or None (not running, or too old to have one)."""
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/v1/galleries', timeout=3) as response:
            sid = (json.load(response).get('server') or {}).get('id')
    except Exception:
        return None
    return sid if isinstance(sid, str) and re.fullmatch(r'[0-9a-f]{16}', sid) else None


class Advertiser:
    def __init__(self, catalogs_dir, port, server, sid):
        self.catalogs_dir = catalogs_dir
        self.port = port
        self.server = server
        self.sid = sid                 # the fallback: a hashed machine id
        self.gallery_sid = None        # the gallery's own, once it has answered
        self.running = {}    # key -> (signature, Popen)
        self.warned_api = False

    def sync(self):
        # Remembered, so a gallery restarting between two passes does not make
        # every announcement flip to the fallback id and back.
        self.gallery_sid = gallery_server_id(self.port) or self.gallery_sid
        wanted = scan(self.catalogs_dir, self.port, self.server, self.gallery_sid or self.sid)
        for key in list(self.running):
            if key not in wanted or self.running[key][0] != wanted[key]:
                self.stop(key, 'removed' if key not in wanted else 'changed')
        for key, entry in wanted.items():
            signature, proc = self.running.get(key, (None, None))
            if proc is not None and proc.poll() is None:
                continue
            name, txt = entry
            command = register_command(name, self.port, txt)
            if command is None:
                log('neither dns-sd nor avahi-publish-service is installed; nothing announced')
                return
            self.running[key] = (entry, subprocess.Popen(command, stdout=subprocess.DEVNULL,
                                                         stderr=subprocess.DEVNULL))
            log(f'announced "{name}" ({key}{", locked" if "locked=1" in txt else ""})')
        if not self.warned_api and self.running:
            ok = gallery_has_player_api(self.port)
            if ok is False:
                log('warning: the gallery on port %d has no player API yet; rebuild it '
                    '(./start-all.sh --build=gallery) or the TV will say it needs an update' % self.port)
                self.warned_api = True
            elif ok:
                self.warned_api = True

    def stop(self, key, why='stopped'):
        _, proc = self.running.pop(key)
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        log(f'withdrew {key} ({why})')

    def stop_all(self):
        for key in list(self.running):
            self.stop(key)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--catalogs', default=default_catalogs_dir(),
                        help='the catalogs root (default: $CATALOGS_HOST_DIR or <airlock>/catalogs)')
    parser.add_argument('--port', type=int, default=int(os.environ.get('AIRLOCK_GALLERY_PORT', '3001')),
                        help='the album-gallery port (default 3001)')
    parser.add_argument('--interval', type=float, default=30.0, help='seconds between rescans')
    parser.add_argument('--list', action='store_true', help='print what would be announced, then exit')
    args = parser.parse_args()

    server, sid = server_name(), server_id()
    if args.list:
        sid = gallery_server_id(args.port) or sid
        for key, (name, txt) in sorted(scan(args.catalogs, args.port, server, sid).items()):
            print(f'{name}\t{key}\t{" ".join(txt)}')
        return 0

    advertiser = Advertiser(args.catalogs, args.port, server, sid)
    stopping = False

    def on_signal(signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    log(f'announcing galleries from {args.catalogs} on port {args.port} as "{server}" ({SERVICE_TYPE})')
    try:
        while not stopping:
            advertiser.sync()
            deadline = time.monotonic() + args.interval
            while not stopping and time.monotonic() < deadline:
                time.sleep(0.5)
    finally:
        advertiser.stop_all()
        log('stopped')
    return 0


if __name__ == '__main__':
    sys.exit(main())

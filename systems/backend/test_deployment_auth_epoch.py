"""
The password epoch in a deployment's .auth.json (_write_auth_file).

    python -m pytest test_deployment_auth_epoch.py

documentation/specs/player-api-spec.md section 9, P3: the gallery signs every
session with the deployment's epoch, so the epoch must move when - and only
when - the password does. _write_auth_file runs on every publish and refresh,
so "only when" is the half that, broken, would sign every visitor out of every
locked gallery on every republish.
"""

import json
import os
import stat
from types import SimpleNamespace

import pytest

from test_deploy_album_video import app_module  # noqa: F401  (the isolated app fixture)


@pytest.fixture
def deployment(app_module, tmp_path):  # noqa: F811
    catalog = SimpleNamespace(id=1, name='Test', target_directory=str(tmp_path))
    path = app_module._auth_file_path(catalog, 'summer')

    def write(password_hash):
        app_module._write_auth_file(catalog, 'summer', password_hash)
        return json.load(open(path)) if os.path.exists(path) else None
    return write, path


def test_a_first_lock_gets_an_epoch(deployment):
    write, path = deployment
    auth = write('scrypt:1:1:1$a$aa')
    assert auth['password_hash'] == 'scrypt:1:1:1$a$aa'
    assert isinstance(auth['epoch'], int) and 0 < auth['epoch'] <= 2 ** 48
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_a_republish_with_the_same_hash_changes_nothing(deployment):
    write, path = deployment
    first = write('scrypt:1:1:1$a$aa')
    before = (open(path).read(), os.stat(path).st_mtime_ns)
    again = write('scrypt:1:1:1$a$aa')
    assert again == first
    assert (open(path).read(), os.stat(path).st_mtime_ns) == before   # not even rewritten


def test_a_file_written_before_epochs_keeps_epoch_zero(deployment):
    """Existing locked deployments: nobody is signed out by the upgrade itself."""
    write, path = deployment
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as fh:
        json.dump({'password_hash': 'scrypt:1:1:1$a$aa', 'updated_at': '2026-10-01'}, fh)
    auth = write('scrypt:1:1:1$a$aa')
    assert 'epoch' not in auth                         # the gallery reads absent as 0


def test_a_new_password_gets_a_new_epoch(deployment):
    write, path = deployment
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as fh:
        json.dump({'password_hash': 'scrypt:1:1:1$a$aa'}, fh)     # epoch 0
    moved = write('scrypt:1:1:1$b$bb')
    assert moved['password_hash'] == 'scrypt:1:1:1$b$bb' and moved['epoch'] > 0
    later = write('scrypt:1:1:1$c$cc')
    assert later['epoch'] not in (0, moved['epoch'])   # within one second too


def test_unlocking_and_locking_again_never_reuses_an_epoch(deployment):
    write, _ = deployment
    first = write('scrypt:1:1:1$a$aa')['epoch']
    second = write('scrypt:1:1:1$b$bb')['epoch']
    assert write(None) is None                         # unlocked: the file is gone
    third = write('scrypt:1:1:1$a$aa')['epoch']
    # The same password as the first lock, within the same second: still a
    # different epoch, so the first lock's sessions stay signed out.
    assert third not in (0, first, second)

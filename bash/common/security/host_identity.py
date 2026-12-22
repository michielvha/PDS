"""Derive a PDS-specific host identifier and a private administrative binding."""

import hashlib
import hmac
import os
import platform
import plistlib
import re
import secrets
import stat
import subprocess
import uuid
from xml.parsers.expat import ExpatError

from artifacts import TrustedDirectory, UnsafePath


SECRET_NAME = "host-binding.key"
APP_ID = b"PDS security compliance machine identity v1"


def native_identity():
    system = platform.system()
    if system == "Linux":
        with TrustedDirectory("/etc", owner_uid=0) as directory:
            raw = directory.read("machine-id", max_bytes=64).strip()
        if not re.fullmatch(rb"[a-f0-9]{32}", raw):
            raise ValueError("The native machine identity is unavailable")
        identity = bytes.fromhex(raw.decode("ascii"))
    elif system == "Darwin":
        process = subprocess.run(["/usr/sbin/ioreg", "-a", "-r", "-d", "1", "-c", "IOPlatformExpertDevice"],
                                 env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
                                 capture_output=True, timeout=30, check=False)
        if process.returncode or len(process.stdout) > 1024 * 1024:
            raise ValueError("The native platform identity is unavailable")
        try:
            values = plistlib.loads(process.stdout)
            if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
                raise ValueError("Ambiguous native platform identity")
            identity = uuid.UUID(values[0]["IOPlatformUUID"]).bytes
        except (AttributeError, KeyError, TypeError, ValueError, plistlib.InvalidFileException, ExpatError) as error:
            raise ValueError("The native platform identity is unavailable") from error
    else:
        raise ValueError("Unsupported native host identity")
    if len(identity) != 16 or identity == bytes(16):
        raise ValueError("The native identity is missing or uninitialized")
    return system, identity


def application_host_id():
    system, identity = native_identity()
    # The raw operating-system identifier is never returned, stored or logged.
    return hmac.digest(identity, APP_ID + b"\0" + system.encode("ascii"), "sha256").hex()


def read_binding_secret(directory):
    if not directory.private:
        raise UnsafePath("Administrative identity requires private storage")
    handle = directory.open_input(SECRET_NAME)
    try:
        info = os.fstat(handle)
        if info.st_uid != directory.owner_uid or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != 32:
            raise UnsafePath("Administrative host binding has unexpected metadata")
        secret = os.read(handle, 33)
        current = os.stat(SECRET_NAME, dir_fd=directory.fd, follow_symlinks=False)
        if len(secret) != 32 or not hmac.compare_digest(directory.read(SECRET_NAME, max_bytes=32), secret):
            raise UnsafePath("Administrative host binding was altered")
        if (info.st_dev, info.st_ino, info.st_mtime_ns) != (current.st_dev, current.st_ino, current.st_mtime_ns):
            raise UnsafePath("Administrative host binding was replaced")
        directory.verify()
        return secret
    finally:
        os.close(handle)


def provision_binding_secret(directory):
    try:
        read_binding_secret(directory)
    except FileNotFoundError:
        # Never invent a new binding for an existing recovery store.
        if os.listdir(directory.fd):
            raise UnsafePath("An existing transaction store has no recorded host binding")
        directory.write_new(SECRET_NAME, secrets.token_bytes(32))
        read_binding_secret(directory)


def current_host_binding(directory_path, *, owner_uid=0):
    with TrustedDirectory(directory_path, private=True, owner_uid=owner_uid) as directory:
        secret = read_binding_secret(directory)
        machine = application_host_id()
        return hmac.new(secret, b"PDS local administrative binding v1\0" + machine.encode("ascii"), hashlib.sha256).hexdigest()

"""Provision the shared Unix security-operation lock and private admin state."""

import os
import platform
import stat
from pathlib import Path

from artifacts import OperationLock, TrustedDirectory, UnsafePath
from host_identity import provision_binding_secret


STORE_NAME = "pds-security"
LOCK_NAME = "operation.lock"


def system_store_parent():
    system = platform.system()
    if system == "Linux":
        return Path("/var/lib")
    if system == "Darwin":
        return Path("/private/var/db")
    raise ValueError("Unsupported Unix security store")


def host_store_paths(parent=None):
    root = (Path(parent) if parent is not None else system_store_parent()) / STORE_NAME
    return {"root": root, "lock": root / LOCK_NAME, "transactions": root / "transactions", "tools": root / "tools"}


def ensure_directory(parent, name, mode):
    parent.verify()
    created = None
    try:
        os.mkdir(name, mode, dir_fd=parent.fd)
        created = os.stat(name, dir_fd=parent.fd, follow_symlinks=False)
    except FileExistsError:
        pass
    # An existing path is never chmodded or replaced. Newly created paths may
    # have a more restrictive inherited umask and can be set to their exact mode.
    child = TrustedDirectory(parent.path / name, private=mode == 0o700, owner_uid=parent.owner_uid)
    try:
        info = os.fstat(child.fd)
        if info.st_uid != parent.owner_uid:
            raise UnsafePath("Security store directory has the wrong owner")
        if created is not None:
            if (info.st_dev, info.st_ino) != (created.st_dev, created.st_ino):
                raise UnsafePath("New security store directory was replaced")
            os.fchmod(child.fd, mode)
            os.fsync(child.fd)
            info = os.fstat(child.fd)
        if stat.S_IMODE(info.st_mode) != mode:
            raise UnsafePath("Security store directory has unexpected permissions")
        parent.verify()
        os.fsync(parent.fd)
        return child
    except BaseException:
        child.close()
        raise


def ensure_lock(root):
    root.verify()
    try:
        descriptor = os.open(LOCK_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                             0o644, dir_fd=root.fd)
    except FileExistsError:
        pass
    else:
        try:
            os.fchmod(descriptor, 0o644)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.fsync(root.fd)
    descriptor = root.open_input(LOCK_NAME)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != root.owner_uid or stat.S_IMODE(info.st_mode) != 0o644 or info.st_size != 0:
            raise UnsafePath("Security store coordination lock has unexpected metadata")
    finally:
        os.close(descriptor)


def provision_host_store(parent=None, *, owner_uid=0):
    """Explicit setup only. Use a fixed OS directory in the actual workflow."""
    if os.geteuid() != owner_uid:
        raise PermissionError("Security host coordination store requires its administrative owner")
    paths = host_store_paths(parent)
    with TrustedDirectory(paths["root"].parent, owner_uid=owner_uid) as existing:
        with ensure_directory(existing, STORE_NAME, 0o755) as root:
            ensure_lock(root)
            with OperationLock(paths["lock"], owner_uid=owner_uid):
                with ensure_directory(root, "transactions", 0o700) as transactions:
                    provision_binding_secret(transactions)
                with ensure_directory(root, "tools", 0o700):
                    pass
    return paths

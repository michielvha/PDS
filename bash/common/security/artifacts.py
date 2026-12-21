"""Unix file-descriptor based security artifact storage.

Callers select a trusted, existing directory. All file operations are relative to
its held directory descriptor, never to an unvalidated caller-supplied path.
"""

import errno
import fcntl
import os
import secrets
import stat
from pathlib import Path


class UnsafePath(ValueError):
    """The file or directory failed its ownership or identity checks."""


class OperationBusy(RuntimeError):
    """Another operation holds the host lock."""


DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
INPUT_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def _identity(info):
    return info.st_dev, info.st_ino


def _trusted_owner(info, owner_uid):
    return info.st_uid in (0, owner_uid)


def _check_file(info, owner_uid):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise UnsafePath("Expected one regular, non-linked file")
    if not _trusted_owner(info, owner_uid) or info.st_mode & 0o022:
        raise UnsafePath("File ownership or permissions are unsafe")


def _check_directory(info, *, private, ancestor, owner_uid):
    if not stat.S_ISDIR(info.st_mode) or not _trusted_owner(info, owner_uid):
        raise UnsafePath("Directory ownership or type is unsafe")
    if private and info.st_mode & 0o077:
        raise UnsafePath("Private directory permits other users to access it")
    if info.st_mode & 0o022:
        # A root-owned sticky ancestor such as /tmp cannot have another user's
        # child removed or replaced by an ordinary writer. Every child is also
        # opened without following links and checked for trusted ownership.
        if not (ancestor and info.st_uid == 0 and info.st_mode & stat.S_ISVTX):
            raise UnsafePath("Directory can be modified by an untrusted user")


def _filename(name):
    if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\\" in name or "\0" in name:
        raise UnsafePath("Expected a single filename inside the trusted directory")
    return name


class TrustedDirectory:
    """Hold a verified existing directory and guard against path replacement."""

    def __init__(self, path, *, private=False, owner_uid=None):
        self.path = Path(path).absolute()
        if ".." in self.path.parts:
            raise UnsafePath("Parent traversal is not a trusted directory path")
        self.private = private
        self.owner_uid = os.geteuid() if owner_uid is None else owner_uid
        self.fd = self._open_path()
        self.identity = _identity(os.fstat(self.fd))

    def _open_path(self):
        descriptor = os.open("/", DIRECTORY_FLAGS)
        try:
            _check_directory(os.fstat(descriptor), private=self.private and self.path == Path("/"), ancestor=self.path != Path("/"), owner_uid=self.owner_uid)
            parts = self.path.parts[1:]
            for index, part in enumerate(parts):
                child = os.open(part, DIRECTORY_FLAGS, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
                final = index == len(parts) - 1
                _check_directory(os.fstat(descriptor), private=self.private and final, ancestor=not final, owner_uid=self.owner_uid)
            return descriptor
        except BaseException:
            os.close(descriptor)
            raise

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def verify(self):
        if self.fd is None:
            raise UnsafePath("Trusted directory has been closed")
        try:
            current = self._open_path()
        except OSError as error:
            raise UnsafePath("Trusted directory is no longer reachable") from error
        try:
            if _identity(os.fstat(current)) != self.identity:
                raise UnsafePath("Trusted directory was replaced")
        finally:
            os.close(current)

    def open_input(self, name):
        self.verify()
        name = _filename(name)
        descriptor = os.open(name, INPUT_FLAGS, dir_fd=self.fd)
        try:
            opened = os.fstat(descriptor)
            _check_file(opened, self.owner_uid)
            current = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            if _identity(opened) != _identity(current):
                raise UnsafePath("Input changed while opening it")
            return descriptor
        except BaseException:
            os.close(descriptor)
            raise

    def read(self, name, *, max_bytes=None):
        descriptor = self.open_input(name)
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            if max_bytes is not None and before.st_size > max_bytes:
                raise UnsafePath("Input exceeds the size limit")
            content = stream.read() if max_bytes is None else stream.read(max_bytes + 1)
            if max_bytes is not None and len(content) > max_bytes:
                raise UnsafePath("Input exceeds the size limit")
            after = os.fstat(stream.fileno())
            _check_file(after, self.owner_uid)
            current = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            if (before.st_mtime_ns, before.st_size, _identity(before)) != (after.st_mtime_ns, after.st_size, _identity(current)):
                raise UnsafePath("Input changed during the read")
            self.verify()
            return content

    def create_run(self, name):
        """Create a fresh private destination without adopting an existing path."""
        self.verify()
        name = _filename(name)
        os.mkdir(name, 0o700, dir_fd=self.fd)
        created = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        try:
            self.verify()
            run = TrustedDirectory(self.path / name, private=True, owner_uid=self.owner_uid)
            if run.identity != _identity(created):
                run.close()
                raise UnsafePath("Run directory was replaced")
            os.fsync(self.fd)
            return run
        except BaseException:
            current = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            if _identity(current) == _identity(created):
                os.rmdir(name, dir_fd=self.fd)
            raise

    def _stage(self, content, *, executable=False):
        self.verify()
        temporary = ".pds-" + secrets.token_hex(16)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=self.fd)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                if executable:
                    os.fchmod(stream.fileno(), 0o500)
                os.fsync(stream.fileno())
            return temporary
        except BaseException:
            os.unlink(temporary, dir_fd=self.fd)
            raise

    def write_new(self, name, content, *, executable=False):
        name = _filename(name)
        temporary = self._stage(content, executable=executable)
        try:
            self.verify()
            # An atomic link creates the final name only if it is absent. In
            # contrast to replace(), this cannot clobber an existing artifact.
            os.link(temporary, name, src_dir_fd=self.fd, dst_dir_fd=self.fd, follow_symlinks=False)
        finally:
            os.unlink(temporary, dir_fd=self.fd)
            os.fsync(self.fd)

    def replace(self, name, expected, content):
        """Update a private journal while its caller holds the operation lock."""
        name = _filename(name)
        if self.read(name) != expected:
            raise UnsafePath("Journal does not have the expected previous content")
        temporary = self._stage(content)
        try:
            self.verify()
            if self.read(name) != expected:
                raise UnsafePath("Journal changed before replacement")
            os.replace(temporary, name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
            temporary = None
        finally:
            if temporary is not None:
                os.unlink(temporary, dir_fd=self.fd)
            os.fsync(self.fd)

    def remove_expected(self, name, expected):
        """Remove an owned artifact only while its verified bytes still match."""
        name = _filename(name)
        descriptor = self.open_input(name)
        try:
            original = os.fstat(descriptor)
            if self.read(name) != expected:
                raise UnsafePath("Owned artifact changed before removal")
            self.verify()
            current = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            if (_identity(current) != _identity(original) or current.st_mtime_ns != original.st_mtime_ns
                    or current.st_size != original.st_size or current.st_mode != original.st_mode
                    or current.st_uid != original.st_uid or current.st_gid != original.st_gid):
                raise UnsafePath("Owned artifact was changed or replaced before removal")
            os.unlink(name, dir_fd=self.fd)
            os.fsync(self.fd)
        finally:
            os.close(descriptor)


def stage_verified_tree(bundle, destination, name, *, max_file_bytes):
    """Materialize an already verified regular-file source tree privately."""
    with TrustedDirectory(destination, private=True) as parent:
        root = parent.create_run(name)
    try:
        for parts in sorted(bundle["directories"] - {()}, key=lambda path: (len(path), path)):
            with TrustedDirectory(root.path.joinpath(*parts[:-1]), private=True) as directory:
                with directory.create_run(parts[-1]):
                    pass
        for parts, (content, executable) in sorted(bundle["files"].items()):
            with TrustedDirectory(root.path.joinpath(*parts[:-1]), private=True) as directory:
                directory.write_new(parts[-1], content, executable=executable)
        verify_source_tree(bundle, root.path, max_file_bytes=max_file_bytes)
        return root
    except BaseException:
        root.close()
        raise


def verify_source_tree(bundle, path, *, max_file_bytes, generated_paths=()):
    """Refuse altered file bytes, permissions, unexpected files or directories."""
    root = Path(path).absolute()
    directories, files = bundle["directories"], bundle["files"]
    for parts in directories:
        expected = {entry[-1] for entry in (*directories, *files) if entry and entry[:-1] == parts}
        with TrustedDirectory(root.joinpath(*parts), private=True) as directory:
            actual = set(os.listdir(directory.fd))
            permitted = {entry[-1] for entry in generated_paths if entry and entry[:-1] == parts}
            actual -= permitted - expected
            if actual != expected:
                raise ValueError(f"Source tree differs from the verified release inventory at {'/'.join(parts) or '.'}")
            for entry in files:
                if entry[:-1] != parts:
                    continue
                content, executable = files[entry]
                actual = directory.read(entry[-1], max_bytes=max_file_bytes)
                info = os.stat(entry[-1], dir_fd=directory.fd, follow_symlinks=False)
                if actual != content or stat.S_IMODE(info.st_mode) != (0o500 if executable else 0o600):
                    raise ValueError("Source tree file differs from its pinned identity")
            directory.verify()


class OperationLock:
    """Acquire an existing, trusted host coordination lock without modifying it."""

    def __init__(self, path, *, owner_uid=0):
        self.path = Path(path).absolute()
        self.owner_uid = owner_uid
        self.directory = None
        self.descriptor = None

    def __enter__(self):
        self.directory = TrustedDirectory(self.path.parent, owner_uid=self.owner_uid)
        try:
            self.descriptor = self.directory.open_input(self.path.name)
            if os.fstat(self.descriptor).st_uid != self.owner_uid:
                raise UnsafePath("Coordination lock has the wrong owner")
            try:
                fcntl.flock(self.descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno in (errno.EACCES, errno.EAGAIN):
                    raise OperationBusy("Another PDS operation holds the lock") from error
                raise
            current = os.stat(self.path.name, dir_fd=self.directory.fd, follow_symlinks=False)
            if _identity(current) != _identity(os.fstat(self.descriptor)):
                raise UnsafePath("The coordination lock was replaced")
            self.directory.verify()
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        if self.descriptor is not None:
            os.close(self.descriptor)
            self.descriptor = None
        if self.directory is not None:
            self.directory.close()
            self.directory = None

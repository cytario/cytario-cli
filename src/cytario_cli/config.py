"""Local configuration and token storage.

The CLI stores its host, the OIDC endpoints, and the refresh grant in a
user-private directory (~/.config/cytario/cli). Token files consumed by the
AWS CLI (web_identity_token_file) live under ~/.aws/cytario/<profile>/.
Everything is written with 0600 permissions.

Sandboxed agents (Claude Code sandboxing, container runs, read-only $HOME)
cannot write those paths. CYTARIO_STATE_DIR redirects all writes to a
writable directory while reads still fall back to the default state, so an
agent picks up the user's existing sign-in and needs no re-login inside the
sandbox. CYTARIO_CLI_HOME (full override) and CYTARIO_CLI_AWS_HOME
(tokens-only override) remain supported.
"""

from __future__ import annotations

import errno
import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

if TYPE_CHECKING:
    from collections.abc import Iterator

CLIENT_ID = "cytario-cli"
SCOPE = "openid profile organization"
SCOPE_OFFLINE = f"{SCOPE} offline_access"

DEFAULT_CONFIG_DIR = Path.home() / ".config" / "cytario" / "cli"


class StateWriteError(Exception):
    """Raised when the CLI's state directory cannot be written (sandboxed?)."""


def _state_dirs() -> tuple[Path, Path]:
    """Return the read-state and write-state directories.

    CYTARIO_CLI_HOME overrides both (the pre-sandbox behaviour); a plain
    CYTARIO_STATE_DIR overrides writes only, so an agent in a sandbox reads
    the user's existing session from the default location and persists
    rotated grants into the writable override instead.
    """
    read_dir = DEFAULT_CONFIG_DIR
    if cli_home := os.environ.get("CYTARIO_CLI_HOME"):
        read_dir = Path(cli_home)
        return read_dir, read_dir
    if state_dir := os.environ.get("CYTARIO_STATE_DIR"):
        return read_dir, Path(state_dir)
    return read_dir, read_dir


READ_STATE_DIR, WRITE_STATE_DIR = _state_dirs()
STATE_FILE = READ_STATE_DIR / "state.json"
WRITE_STATE_FILE = WRITE_STATE_DIR / "state.json"

# Under a CYTARIO_STATE_DIR redirect the whole sandbox run is self-contained:
# token files go to <state-dir>/tokens unless CYTARIO_CLI_AWS_HOME relocates
# them, so `connections env`/`auth refresh` never touch ~/.aws at all.
if aws_home := os.environ.get("CYTARIO_CLI_AWS_HOME"):
    TOKENS_DIR = Path(aws_home)
elif os.environ.get("CYTARIO_STATE_DIR"):
    TOKENS_DIR = WRITE_STATE_DIR / "tokens"
else:
    TOKENS_DIR = Path.home() / ".aws" / "cytario"

FILE_MODE = stat.S_IRUSR | stat.S_IWUSR  # 0600


def state_dir_is_redirected() -> bool:
    """Whether a CYTARIO_STATE_DIR override redirects state writes."""
    return WRITE_STATE_DIR != READ_STATE_DIR


def _write_text_private(path: Path, text: str) -> None:
    """Write text to path (0600) with an actionable sandbox hint on failure."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(FILE_MODE)
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise StateWriteError(
                f"cannot write {path.parent} (permission denied — sandboxed?); "
                "set CYTARIO_STATE_DIR (and --aws-config-file / CYTARIO_CLI_AWS_HOME "
                "for setup) to a writable directory"
            ) from error
        raise


@dataclass
class CliState:
    """Persisted between invocations: the host and the refresh grant."""

    host: str
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    refresh_token: str
    id_token: str | None = None
    id_token_expires_at: float = 0.0  # epoch seconds; 0 = unknown
    access_token: str | None = None
    access_token_expires_at: float = 0.0  # epoch seconds; 0 = unknown

    @classmethod
    def load(cls) -> CliState | None:
        """Read the persisted state; None when absent or truncated.

        Under a CYTARIO_STATE_DIR redirect the override is authoritative (it
        holds the newest rotated grant), with the default location as
        fallback; without one there is a single state file.
        """
        state_files = [WRITE_STATE_FILE, STATE_FILE] if state_dir_is_redirected() else [STATE_FILE]
        data = None
        for state_file in state_files:
            try:
                data = json.loads(state_file.read_text(encoding="utf-8"))
                break
            except (OSError, json.JSONDecodeError):
                continue
        if data is None:
            return None
        try:
            return cls(
                host=data["host"],
                issuer=data["issuer"],
                authorization_endpoint=data["authorization_endpoint"],
                token_endpoint=data["token_endpoint"],
                refresh_token=data["refresh_token"],
                id_token=data.get("id_token"),
                id_token_expires_at=data.get("id_token_expires_at", 0.0),
                access_token=data.get("access_token"),
                access_token_expires_at=data.get("access_token_expires_at", 0.0),
            )
        except KeyError:
            return None

    def save(self) -> None:
        """Persist the state to the write-state file (0600).

        With CYTARIO_STATE_DIR set, the rotated grant is also written back to
        the default state file when that is possible: the identity service
        rotates the refresh grant on every use and rejects a replayed one, so
        a sandbox run that left its rotation only in the override directory
        would sign the user's next normal CLI use out.
        """
        payload = json.dumps(self.__dict__)
        if state_dir_is_redirected():
            _write_text_private(WRITE_STATE_FILE, payload)
            with suppress(StateWriteError):
                _write_text_private(STATE_FILE, payload)  # sandbox may deny the default location
        else:
            _write_text_private(STATE_FILE, payload)

    def delete(self) -> None:
        """Remove the persisted state (signed-out / dead grant)."""
        STATE_FILE.unlink(missing_ok=True)
        if state_dir_is_redirected():
            WRITE_STATE_FILE.unlink(missing_ok=True)


def _lock(handle: IO[str]) -> None:
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        return
    handle.seek(0)
    handle.write(" ")
    handle.flush()
    handle.seek(0)
    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)


def _unlock(handle: IO[str]) -> None:
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return
    handle.seek(0)
    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def refresh_lock() -> Iterator[None]:
    """Serialise token refreshes across processes.

    The identity service rotates the refresh grant on use and rejects a
    replayed one, so concurrent invocations must not redeem the same grant.
    The lock lives next to the state file being written (the writable
    directory under a CYTARIO_STATE_DIR override).
    """
    lock_dir = WRITE_STATE_DIR if state_dir_is_redirected() else STATE_FILE.parent
    lock_path = lock_dir / "refresh.lock"
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = lock_path.open("a", encoding="utf-8")
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise StateWriteError(
                f"cannot write {lock_dir} (permission denied — sandboxed?); "
                "set CYTARIO_STATE_DIR to a writable directory"
            ) from error
        raise
    with handle:
        lock_path.chmod(FILE_MODE)
        _lock(handle)
        try:
            yield
        finally:
            _unlock(handle)


def write_token_file(profile_slug: str, id_token: str, tokens_dir: Path | None = None) -> Path:
    """Write the ID token for one connection profile and return its path."""
    directory = tokens_dir or TOKENS_DIR
    try:
        directory.mkdir(parents=True, exist_ok=True)
        token_dir = directory / profile_slug
        token_dir.mkdir(parents=True, exist_ok=True)
        token_file = token_dir / "id_token"
        token_file.write_text(id_token, encoding="utf-8")
        token_file.chmod(FILE_MODE)
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise StateWriteError(
                f"cannot write {directory} (permission denied — sandboxed?); "
                "set CYTARIO_CLI_AWS_HOME to a writable directory"
            ) from error
        raise
    return token_file

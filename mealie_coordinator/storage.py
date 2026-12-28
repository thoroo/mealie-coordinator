"""Private JSON plans and journals."""
import errno
import json
import os
from contextlib import contextmanager


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))

def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if os.name == "posix":
        tmp.chmod(0o600)
    tmp.replace(path)


class PlanDirectoryBusy(RuntimeError):
    """Another process holds the apply lock."""


@contextmanager
def lock_applies(directory):
    """Serialize applies using a lock file that survives journal replacement."""
    descriptor = os.open(directory / ".apply.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            try:
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno == errno.EACCES:
                    raise PlanDirectoryBusy from exc
                raise
            try:
                yield
            finally:
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise PlanDirectoryBusy from exc
            yield
    finally:
        os.close(descriptor)

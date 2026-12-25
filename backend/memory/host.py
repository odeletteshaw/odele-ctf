"""Process lifetime ownership of one local SQLite host. No stale PID reclamation."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path


@contextmanager
def exclusive(path):
    if str(path)==":memory:":
        yield
        return
    target = Path(path).resolve()
    target.parent.mkdir(parents=True,exist_ok=True)
    # Never unlink this sidecar: another opener must always lock the same inode.
    lock = target.with_name(target.name+".host.lock")
    with os.fdopen(os.open(lock,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600),"r+b") as handle:
        try:
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("database already owned by another host") from exc
        if target.exists() and target.stat().st_nlink!=1:
            raise ValueError("host requires a single database path")
        yield

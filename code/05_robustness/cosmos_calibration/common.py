"""Paths, checkpoints, and input-integrity checks for advertised-salary calibration."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import hashlib
import json
import resource
from datetime import datetime, timezone
from pathlib import Path
import duckdb


def now():
    return datetime.now(timezone.utc).isoformat()


def save(path, obj):
    p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
    t = p.with_name(p.name + '.tmp'); t.write_text(json.dumps(obj, indent=2, ensure_ascii=False)); t.replace(p)


def load(path):
    return json.loads(Path(path).read_text())


def q(value):
    return "'" + str(value).replace("'", "''") + "'"


def configure_file_limit(required=8192):
    """Raise only this worker's soft limit within the existing hard limit."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < required:
        if hard != resource.RLIM_INFINITY and hard < required:
            raise RuntimeError(f'Worker needs {required} file descriptors; hard limit is {hard}')
        resource.setrlimit(resource.RLIMIT_NOFILE, (required, hard))
    return dict(previous_soft=soft, current_soft=resource.getrlimit(resource.RLIMIT_NOFILE)[0], hard=hard,
                scope='this Python worker only; no system/global configuration changed')


def connect(cfg):
    limit = configure_file_limit()
    save(Path(cfg['logs'])/'worker_file_limit.json', limit)
    c = duckdb.connect()
    c.execute("SET threads=6")
    c.execute("SET memory_limit='32GB'")
    c.execute("SET max_temp_directory_size='200GB'")
    c.execute('SET temp_directory='+q(Path(cfg['out'])/'spill'))
    c.execute("SET preserve_insertion_order=false")
    return c


def stage(cfg, name, **values):
    obj = dict(stage=name, updated_at=now(), **values)
    save(Path(cfg['logs'])/'stage.json', obj)
    print(json.dumps(obj), flush=True)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def stat(path):
    s = Path(path).stat()
    return dict(bytes=s.st_size, mtime_ns=s.st_mtime_ns, inode=s.st_ino)


def check_guards(cfg):
    for p, v in cfg['guard_hash'].items():
        assert sha(p) == v, ('Protected input changed', p)
    for p, v in cfg['guard_stat'].items():
        assert stat(p) == v, ('Protected input changed', p)

"""Step10 recoverable state, readonly input guards, bounded DuckDB connection."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import hashlib,json
from pathlib import Path
from datetime import datetime,timezone
import duckdb

def now():return datetime.now(timezone.utc).isoformat()
def q(x):return "'"+str(x).replace("'","''")+"'"
def load(p):return json.loads(Path(p).read_text())
def save(p,x):
 p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);t=p.with_name(p.name+'.tmp');t.write_text(json.dumps(x,indent=2,ensure_ascii=False));t.replace(p)
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def stat(p):
 s=Path(p).stat();return dict(bytes=s.st_size,mtime_ns=s.st_mtime_ns,inode=s.st_ino)
def guards(cfg):
 for p,s in cfg['guard_stat'].items():assert stat(p)==s,('Protected input changed',p)
 for p,s in cfg['guard_hash'].items():assert sha(p)==s,('Protected input changed',p)
def stage(cfg,name,**k):
 x=dict(stage=name,updated_at=now(),**k);save(Path(cfg['logs'])/'stage.json',x);print(json.dumps(x),flush=True)
def connect(cfg):
 c=duckdb.connect();c.execute('SET threads=6');c.execute("SET memory_limit='32GB'");c.execute("SET max_temp_directory_size='200GB'")
 c.execute('SET temp_directory='+q(cfg['temp_dir']));return c

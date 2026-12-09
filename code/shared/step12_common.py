import csv,hashlib,json
from pathlib import Path
from datetime import datetime,timezone
def now(): return datetime.now(timezone.utc).isoformat()

def load(p): return json.loads(Path(p).read_text())

def save(p, obj):
 p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
 tmp=p.with_name(p.name+'.tmp');tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+'\n');tmp.replace(p)

def sha(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()

def stat(p):
 s=Path(p).stat();return dict(bytes=s.st_size,mtime_ns=s.st_mtime_ns,inode=s.st_ino)

def read(p):
 with Path(p).open(newline='') as f:return list(csv.DictReader(f))

def write(p, rows, fields=None):
 p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
 fields=fields or list(dict.fromkeys(k for row in rows for k in row))
 with p.open('w',newline='') as f:
  w=csv.DictWriter(f,fieldnames=fields,lineterminator='\n');w.writeheader();w.writerows(rows)

def guards(cfg):
 for p,h in cfg['guard_hash'].items():assert sha(p)==h,('Protected result changed',p)
 for p,s in cfg['guard_stat'].items():assert stat(p)==s,('Protected input changed',p)

def stage(cfg, name, **extra):
 s=dict(stage=name,updated_at=now(),**extra);save(Path(cfg['logs'])/'stage.json',s)
 print(json.dumps(s,ensure_ascii=False),flush=True)

def sqlpath(p):return "'"+str(p).replace("'","''")+"'"

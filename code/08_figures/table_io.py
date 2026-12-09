import csv,json
from pathlib import Path
def require(ok,message):
 if not ok:raise ValueError(message)
def one(rows,**where):
 z=[r for r in rows if all(str(r.get(k))==str(v) for k,v in where.items())]
 require(len(z)==1,f"Expected unique row: {where}")
 return z[0]
def read(path):
 with open(path,newline='') as f:return list(csv.DictReader(f))
def load(path):return json.loads(Path(path).read_text())

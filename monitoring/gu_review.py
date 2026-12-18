"""Local face-presence triage for GU photos outside the target ID."""
from pathlib import Path
import hashlib, subprocess, time, json, re, sys
from check_gu import ROOT, now, read_json, write_json, thumbnail

TARGET='1642'
CACHE=ROOT/'.gu-cache'
def images(obj, path=()):
    if isinstance(obj,list):
        for i,v in enumerate(obj):yield from images(v,path+(str(i),))
    if isinstance(obj,dict):
        url=obj.get('image') or obj.get('imageUrl')
        if isinstance(url,str) and url.startswith('https://image.uniqlo.com/GU/'):
            ids=[str(m['modelId']) for m in (obj.get('model') or []) if m.get('modelId')]
            yield url,ids,path,obj.get('colorCode')
        for k,v in obj.items():
            if k!='chip' and isinstance(v,(dict,list)):yield from images(v,path+(k,))

def scan(work,watch=False):
    binary=CACHE/'gu_faces'
    src=ROOT/'gu_faces.swift'
    if not binary.exists() or binary.stat().st_mtime<src.stat().st_mtime:
        subprocess.run(['swiftc',str(src),'-o',str(binary)],check=True)
    cache=CACHE/'previews'
    cache.mkdir(exist_ok=True,parents=True)
    seen=read_json(CACHE/'screened.json',{})
    maps={};done=set();attempted=set();errors={}
    today=work.name
    while True:
        for f in sorted((work/'details').glob('*.json')):
            if f.stem in done:continue
            done.add(f.stem)
            for url,ids,path,color in images(read_json(f)['images']):
                if TARGET not in ids: maps.setdefault(url,[]).append([f.stem,path,color])
        todo=[u for u in maps if u not in attempted and seen.get(u,{}).get('date')!=today]
        todo.sort(key=lambda u: ('/jp/' not in u, '/sub/' not in u))
        if not todo:
            if not watch or (work/'errors.json').exists() or len(done)>=len(read_json(work/'catalog.json')['keys']):break
            time.sleep(5);continue
        batch=todo[:150];attempted.update(batch)
        args=['curl','--silent','--show-error','--fail','--parallel','--parallel-max','10','--max-time','25','--connect-timeout','10','--proto','=https','--globoff','--write-out','%{urlnum} %{http_code}\\n']
        dest={}
        for i,url in enumerate(batch):
            path=cache/(hashlib.sha256(url.encode()).hexdigest()+'.jpg')
            dest[i]=path
            args+=['-o',str(path),thumbnail(url).replace('width=300','width=192')]
        resp=subprocess.run(args,capture_output=True,text=True)
        codes={int(i):s for i,s in re.findall(r'^(\d+) (\d+)$',resp.stdout,re.M)}
        valid={}
        for i,u in enumerate(batch):
            if codes.get(i)=='200' and dest[i].is_file():valid[str(dest[i])]=u
            else:errors[u]=codes.get(i,'request failed')
        if valid:
            proc=subprocess.run([str(binary),*valid],capture_output=True,text=True,check=True)
            for line in proc.stdout.splitlines():
                name,count=line.rsplit('\t',1)
                u=valid.pop(name)
                if int(count)<0: errors[u]='Vision failed';continue
                seen[u]=dict(date=today,faces=int(count),preview=Path(name).name,sha256=hashlib.sha256(Path(name).read_bytes()).hexdigest())
            for u in valid.values():errors[u]='missing result'
        write_json(CACHE/'screened.json',seen)
        print('screened',len(attempted),'of',len(maps),'faces',sum(seen.get(u,{}).get('faces',0)>0 for u in maps),'errors',len(errors),flush=True)
        if any(code in ('403','429','401') for code in errors.values()) or len(errors)>20:break
    found={u:dict(seen[u],products=maps[u]) for u in maps if seen.get(u,{}).get('date')==today and seen[u]['faces']}
    out=dict(total=len(maps),checked=sum(seen.get(u,{}).get('date')==today for u in maps),candidates=found,errors=errors)
    write_json(work/'review.json',out)
    return out

if __name__=='__main__':
    summary=scan(CACHE/now()[:10], '--watch' in sys.argv)
    print(summary['total'],summary['checked'],len(summary['candidates']),list(summary['errors'].items())[:2])

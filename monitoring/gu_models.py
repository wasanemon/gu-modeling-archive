"""Archive GU Japan photos associated with the supplied products' model ID."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from html import escape as esc
import sys, fcntl, hashlib, json, re, time, shutil
from check_gu import ROOT, Fetcher, now, read_json, write_json, save_image
from gu_catalog import collect
from gu_review import images, scan, CACHE

DEST=ROOT/'model-1642'
TARGET='1642'

def entries(d):
    for url,ids,path,color in images(d['images']):
        if path[0]=='main':color=path[1]
        if color is not None:color=str(color)
        canonical=f"https://www.gu-global.com/jp/ja/products/{d['productId']}/{d['priceGroup']}"
        if color and re.fullmatch('[0-9]{2}',color):canonical+='?colorDisplayCode='+color
        yield dict(product=d['productId'],group=d['priceGroup'],name=d['name'],page=canonical,
                   color=color,slot='/'.join(path),url=url,models=ids)

def diff(old,rows):
    def key(x):return (x['product'],x['group'],x['url'])
    before={key(x):x for x in old}; after={key(x):x for x in rows}
    return dict(added=[x for k,x in after.items() if k not in before],
                changed=[x for k,x in after.items() if k in before and before[k]['sha256']!=x['sha256']],
                absent=[x for k,x in before.items() if k not in after])

def gallery(rows, title, note, file):
    grouped=defaultdict(list)
    for x in rows:grouped[x['sha256']].append(x)
    cards=[]
    for digest,places in grouped.items():
        x=places[0];src=esc(x['file']);name=esc(x['name'])
        links=[]
        for m in places:
            label=m['product']+' / '+m['group']+' · '+(m['color'] or '共通')+' · '+m['slot']
            links.append(f'<a href="{esc(m["page"])}">{esc(label)}</a>')
        cards.append(f'<article><a href="{src}"><img loading="lazy" src="{src}" alt="{name}"></a><h2>{name}</h2>'+ '<br>'.join(dict.fromkeys(links))+'</article>')
    out='''<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{max-width:1450px;margin:4vw auto;padding:0 4vw;background:#faf9f6;color:#182321;font:15px/1.6 system-ui}h1{letter-spacing:-.02em;line-height:1.3}h2{font-size:16px;margin:.6em 0 .25em}section{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,255px),1fr));gap:32px 18px}img{width:100%;aspect-ratio:3/4;object-fit:contain;background:#efefed}a{color:#285450;font-size:13px}header{margin-bottom:32px}small{letter-spacing:.15em}</style>'''
    out+=f'<title>{esc(title)}</title><header><small>GU JAPAN　 /　 {now()[:10]}</small><h1>{esc(title)}</h1><b>{len(grouped)}枚　·　{len(set(x["product"] for x in rows))}商品番号</b><p>{esc(note)}</p><a href="index.html">モデルID一致</a>　<a href="shortlist.html">坊主・短髪の候補</a></header><section>'+''.join(cards)+'</section></html>'
    tmp=file.with_suffix('.tmp');tmp.write_text(out);tmp.replace(file)

def archive(work,counts,keys,errors,run):
    matches=[];known=set();untagged=defaultdict(list);details={}
    for k in keys:
        if k in errors:continue
        d=read_json(work/'details'/(k+'.json'))
        for x in entries(d):
            if TARGET in x['models']:
                matches.append(x);known.add(x['url']);details[k]=d
            elif not x['models']:untagged[x['url']].append(x)
    if not matches:raise ValueError('No matches found. Check the API schema before replacing the baseline.')
    for url in known:matches.extend(untagged.get(url,[]))
    fetch=Fetcher();fetch.deadline=time.monotonic()+3600
    photos=DEST/'photos';photos.mkdir(parents=True,exist_ok=True)
    def download(url):
        tmp=work/(hashlib.sha256(url.encode()).hexdigest()+'.jpg')
        try:
            h=save_image(fetch,url,tmp)
            fn=photos/(h+'.jpg')
            if not fn.exists() or hashlib.sha256(fn.read_bytes()).hexdigest()!=h:tmp.replace(fn)
            else:tmp.unlink()
            return dict(sha256=h,file='photos/'+fn.name)
        except Exception as e:
            return dict(error=str(e))
    with ThreadPoolExecutor(max_workers=3) as pool:
        downloads=dict(zip(sorted(known),pool.map(download,sorted(known))))
    failed={url:v['error'] for url,v in downloads.items() if 'error' in v}
    rows=[dict(x,**downloads[x['url']]) for x in matches if x['url'] not in failed]
    old=read_json(DEST/'baseline.json',{})
    changes=diff(old.get('photos',[]),rows)
    complete=not errors and not failed
    if not complete:changes['absent']=[]
    result=dict(checked=now(),categories=counts,listed=len(keys),checked_details=len(keys)-len(errors),
                detail_errors=errors,image_errors=failed,complete=complete,
                products=len({x['product'] for x in rows}),pages=len(details),unique_photos=len({x['sha256'] for x in rows}),
                placements=len(rows),initial=not old,run=str(run),changes={k:len(v) for k,v in changes.items()})
    write_json(run/'result.json',result);write_json(run/'diff.json',changes)
    write_json(run/'sources.json',details);write_json(run/'catalog.json',dict(counts=counts,keys=keys))
    write_json(run/'manifest.json',rows)
    if complete:
        gallery(rows,'モデルID 1642 の掲載写真','GUの商品詳細で指定写真と同じモデルIDが付いた写真と、同じ画像の掲載先。写真を開くと元サイズで表示されます。',DEST/'index.html')
        write_json(DEST/'baseline.json',dict(checked=result['checked'],photos=rows))
    write_json(DEST/'last.json',result)
    print(json.dumps(result,ensure_ascii=False)[:1800],flush=True)
    return result

def review(work,run):
    catalog=read_json(work/'catalog.json',{}).get('keys',{})
    if not catalog or read_json(work/'errors.json')!={} or any(not (work/'details'/(k+'.json')).exists() for k in catalog):
        raise ValueError('Finish the catalog scan before screening previews')
    report=scan(work)
    if not report['total']:raise ValueError('No untagged images found, check schema')
    rows=[]
    previews=DEST/'review';previews.mkdir(exist_ok=True)
    for u,info in report['candidates'].items():
        f=CACHE/'previews'/info['preview'];target=previews/(info['sha256']+'.jpg')
        if not target.exists():shutil.copyfile(f,target)
        for key,path,color in info['products']:
            d=read_json(work/'details'/(key+'.json'))
            for x in entries(d):
                if x['url']==u and list(x['slot'].split('/'))==list(path):
                    rows.append(dict(x,file='review/'+target.name,sha256=info['sha256']))
    gallery(rows,'モデルIDなし・確認候補','顔が写っている可能性のある縮小画像です。髪型や本人の確認はしていません。',DEST/'review.html')
    old=read_json(DEST/'review-baseline.json',[])
    write_json(run/'review.json',rows);write_json(run/'review-diff.json',diff(old,rows))
    if report['checked']==report['total']:write_json(DEST/'review-baseline.json',rows)
    status={k:v for k,v in report.items() if k!='candidates'}
    status['candidates']=len(report['candidates'])
    write_json(run/'screening.json',status);print(str(status)[:1000],flush=True)
    return report['checked']==report['total']

def main():
    work=CACHE/now()[:10]
    run=DEST/'runs'/work.name
    run.mkdir(parents=True,exist_ok=True)
    if '--review-only' in sys.argv:return 0 if review(work,run) else 2
    counts,keys,errors=collect(work)
    result=archive(work,counts,keys,errors,run)
    if '--matched-only' not in sys.argv and not review(work,run):return 2
    return 0 if result['complete'] else 2

if __name__=='__main__':
    with (ROOT/'.model.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:sys.exit(main())
        except Exception as exc:
            status='review-error.json' if '--review-only' in sys.argv else 'last.json'
            write_json(DEST/status,dict(checked=now(),complete=False,error=str(exc)))
            raise

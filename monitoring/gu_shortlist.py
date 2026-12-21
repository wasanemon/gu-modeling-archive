"""Keep the union of face and haircut candidates separate from GU ID matches."""
import hashlib
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from html import escape
from gu_links import ProductLinks
from gu_models import DEST, CACHE, TARGET, entries, gallery, reason_label
from check_gu import read_json, write_json, now, Fetcher, save_image

def prepare(work):
    urls=read_json(work/'faces.json',[])
    seen=read_json(CACHE/'screened.json',{})
    processed=read_json(DEST/'reviewed.json',{})
    existing={x['sha256'] for x in urls}
    extra=set(read_json(work/'face-result.json',{}).get('detected',[]))
    current={x['url'] for f in (work/'details').glob('*.json') for x in entries(read_json(f))
             if TARGET not in x['models']}
    for u,x in seen.items():
        if u not in current:continue
        if x['date']!=work.name or x['sha256'] in existing or x['sha256'] in processed: continue
        if not (x['faces'] or u in extra or '_sub18_' in u or '_sub19_' in u):continue
        urls.append(dict(url=u,**x));existing.add(x['sha256'])
    write_json(work/'faces.json',urls)
    for i in range(0,len(urls),100):
        part=urls[i:i+100];sheet=work/f"sheet-{i+1}-{i+len(part)}.jpg"
        if sheet.exists():continue
        paths=[str(CACHE/'previews'/x['preview']) for x in part]
        subprocess.run(['magick','montage','-font','/System/Library/Fonts/Helvetica.ttc',*paths,'-tile','10x','-geometry','90x120+1+1',str(sheet)],check=True)
    print('Candidates',len(urls),'sheets',work)

def merge(rows, additions, reason):
    # A change of the public URL must not add a duplicate or erase a reason.
    def key(x):
        return (x['url'],x.get('product'),x.get('group'),x['slot'],x['sha256'])
    existing={key(x):x for x in rows}
    for item in additions:
        k=key(item)
        if k not in existing:
            existing[k]=dict(item,reasons=[])
        row=existing[k]
        row['reasons']=sorted(set(row.get('reasons',['hair']))|{reason})
    return list(existing.values())

def render(rows,root=DEST,market='jp'):
    tagged={x['product'] for x in read_json(root/'baseline.json')['photos']}
    def order(x):
        reasons=x.get('reasons',['hair'])
        return (not x.get('priority',False),'face' not in reasons,bool(x['models']),'hair' not in reasons,x['product'] not in tagged,x['product'],x['url'])
    rows.sort(key=order)
    gallery(rows,'追加候補','顔の類似で選んだ候補です。以前に髪型で選んだ写真や関連カットも残しています。「優先」は原寸写真を使った再確認で比較元の3枚以上と強い類似があった候補です。「GU別ID」は公式データに別のモデルIDがある写真です。本人かどうかは未確認です。',root/'shortlist.html',market)
    write_json(root/'shortlist.json',rows)
    cards={}
    for row in rows:
        cards.setdefault(row['sha256'],row)
    back='../../../README.md' if root.parent==DEST.parent else '../index.html'
    md=['# 追加候補','', f'[掲載写真に戻る]({back})','',
        f'保存済み {len(cards)} 枚。顔の類似で選んだ候補と過去の保存分です。「優先」は比較元3枚以上と強く似た候補です。「GU別ID」は別のモデルIDが付いた写真です。関連カットも含みます。','',
        '| 写真 | 写真 | 写真 |','| :---: | :---: | :---: |']
    cells=[]
    for x in cards.values():
        src=x['sha256']+'.jpg'
        label=reason_label(x)
        name=escape(x['name']).replace('|','&#124;')
        number=x['product'][1:7]+(' · 色 '+x['color'] if x['color'] else '')
        link=f'[{number}]({x["page"]})' if x['page'] else number+'（リンク未確認）'
        cells.append(f'<a href="{src}"><img src="{src}" width="230" alt="{name}"></a><br>**{label}**<br>{name}<br>{link}')
    for i in range(0,len(cells),3):
        md.append('| '+' | '.join((cells[i:i+3]+['',''])[:3])+' |')
    (root/'shortlist'/'README.md').write_text('\n'.join(md)+'\n')

def save_candidates(work,picked,reason,*,root=DEST,market='jp',links=None,engine=None):
    folder=root/'shortlist';folder.mkdir(exist_ok=True)
    rows=read_json(root/'shortlist.json',[])
    data=[]
    for f in sorted((work/'details').glob('*.json')):
        for x in entries(read_json(f)):
            if x['url'] in picked and TARGET not in x['models']:data.append(x)
    if picked-{x['url'] for x in data}:raise ValueError('Unresolved candidate URL')
    saved={}
    fetch=Fetcher()
    def download(u):
        tmp=work/(hashlib.sha256(u.encode()).hexdigest()+'.selected.jpg')
        digest=save_image(fetch,u,tmp)
        dest=folder/(digest+'.jpg')
        tmp.replace(dest)
        return digest,str(dest.relative_to(root))
    errors={}
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures={u:pool.submit(download,u) for u in sorted(picked)}
        for u,task in futures.items():
            try:
                saved[u]=task.result()
            except Exception as exc:
                errors[u]=str(exc)
    additions=[dict(x,sha256=saved[x['url']][0],file=saved[x['url']][1]) for x in data if x['url'] in saved]
    result=merge(rows,additions,reason)
    if links is None:links=ProductLinks.load(work)
    if not errors and read_json(work/'errors.json')=={}:
        links.check_previous(work,result)
    links.apply(result)
    if engine is not None:
        priority={v[0]: engine.priority(root/v[1]) for v in saved.values()}
        for row in result:
            if row['sha256'] in priority:row['priority']=priority[row['sha256']]
    render(result,root,market)
    write_json(work/(reason+'-errors.json'),errors)
    if errors:
        raise RuntimeError(f'{len(errors)} {reason} downloads failed. Retry before advancing review.')
    print('Saved',reason,len(saved),'total unique',len(set(x['sha256'] for x in result)))

def save_face_candidates(work,report):
    if report['date']!=work.name:raise ValueError('Stale matches')
    # A previous hair decision never vetoes a face result.
    save_candidates(work,set(report['matches']),'face')

def select(work,selected,through,pairs=False):
    urls=read_json(work/'faces.json',[])
    if not (0<=through<=len(urls) and all(1<=n<=through for n in selected)):
        raise ValueError('Review sheet index out of range')
    picked={urls[n-1]['url'] for n in selected}
    if pairs:
        picked={u.replace('_sub18_', '_sub19_') for u in picked if '_sub18_' in u}
    save_candidates(work,picked,'pair' if pairs else 'hair')
    if pairs:return
    processed=read_json(DEST/'reviewed.json',{})
    for n,x in enumerate(urls[:through],1):
        if x['sha256'] not in processed:processed[x['sha256']]=dict(date=work.name,selected=n in selected)
        elif n in selected:processed[x['sha256']]['selected']=True
    write_json(DEST/'reviewed.json',processed)
    print('Reviewed',through)

if __name__=='__main__':
    work=CACHE/now()[:10]
    if len(sys.argv)==1:prepare(work)
    elif sys.argv[1]=="--pairs":select(work,{int(n) for n in sys.argv[3:]},int(sys.argv[2]),True)
    else:select(work,{int(n) for n in sys.argv[2:]},int(sys.argv[1]))

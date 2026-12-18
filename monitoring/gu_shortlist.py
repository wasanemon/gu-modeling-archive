"""Prepare contact sheets and save selected hairstyle candidates, separate from ID hits."""
from pathlib import Path
import sys, hashlib, subprocess, json, shutil
from gu_models import DEST, CACHE, entries, gallery
from gu_review import images
from check_gu import read_json, write_json, now, Fetcher, save_image

def prepare(work):
    urls=read_json(work/'faces.json',[])
    seen=read_json(CACHE/'screened.json',{})
    processed=read_json(DEST/'reviewed.json',{})
    existing={x['sha256'] for x in urls}
    for u,x in seen.items():
        # Include standard outfit fronts even if detection misses a head.
        standalone_back='_sub19_' in u and u.replace('_sub19_', '_sub18_') not in seen
        if not x['faces'] and '_sub18_' not in u and not standalone_back:continue
        if x['date']!=work.name or x['sha256'] in existing or x['sha256'] in processed: continue
        urls.append(dict(url=u,**x));existing.add(x['sha256'])
    write_json(work/'faces.json',urls)
    for i in range(0,len(urls),100):
        part=urls[i:i+100];sheet=work/f"sheet-{i+1}-{i+len(part)}.jpg"
        if sheet.exists():continue
        paths=[str(CACHE/'previews'/x['preview']) for x in part]
        subprocess.run(['magick','montage','-font','/System/Library/Fonts/Helvetica.ttc',*paths,'-tile','10x','-geometry','90x120+1+1',str(sheet)],check=True)
    print('Candidates',len(urls),'sheets',work)

def select(work,selected,through,pairs=False):
    urls=read_json(work/'faces.json',[])
    assert 0<=through<=len(urls) and all(1<=n<=through for n in selected)
    picked={urls[n-1]['url'] for n in selected}
    if pairs:
        # Only accept companion shots actually listed in the same product data.
        picked={u.replace('_sub18_', '_sub19_') for u in picked if '_sub18_' in u}
    fetch=Fetcher()
    folder=DEST/'shortlist';folder.mkdir(exist_ok=True)
    rows=read_json(DEST/'shortlist.json',[])
    processed=read_json(DEST/'reviewed.json',{})
    saved={}
    for f in sorted((work/'details').glob('*.json')):
        for x in entries(read_json(f)):
            url=x['url']
            if url not in picked or x['models']:continue
            if url not in saved:
                tmp=work/'selected.jpg'
                digest=save_image(fetch,url,tmp)
                dest=folder/(digest+'.jpg')
                tmp.replace(dest)
                saved[url]=(digest,str(dest.relative_to(DEST)))
            digest,filename=saved[url]
            item=dict(x,sha256=digest,file=filename)
            if item not in rows:rows.append(item)
    if picked-set(saved):raise ValueError('Unresolved candidate URL')
    tagged={x['product'] for x in read_json(DEST/'baseline.json')['photos']}
    rows.sort(key=lambda x:(x['product'] not in tagged,x['product'],x['url']))
    gallery(rows,'坊主・短髪の確認候補','モデルIDが一致した商品を先頭に表示。髪型や対になる着用カットを目安に選びました。別のモデルも含まれます。本人と確認した写真ではありません。',DEST/'shortlist.html')
    write_json(DEST/'shortlist.json',rows)
    for n,x in enumerate(urls[:through],1):
        if x['sha256'] not in processed:processed[x['sha256']]=dict(date=work.name,selected=n in selected)
        elif n in selected:processed[x['sha256']]['selected']=True
    write_json(DEST/'reviewed.json',processed)
    print('Reviewed',through,'selected this time',len(saved),'total unique',len(set(x['sha256'] for x in rows)))

if __name__=='__main__':
    work=CACHE/now()[:10]
    if len(sys.argv)==1:prepare(work)
    elif sys.argv[1]=="--pairs":select(work,{int(n) for n in sys.argv[3:]},int(sys.argv[2]),True)
    else:select(work,{int(n) for n in sys.argv[2:]},int(sys.argv[1]))

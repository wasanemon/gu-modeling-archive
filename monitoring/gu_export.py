"""Validate saved files and export an offline edition of the current GU gallery."""
import hashlib
import json
import re
from zipfile import ZipFile, ZIP_DEFLATED
from gu_models import DEST, read_json, gallery

def export():
    data=read_json(DEST/'baseline.json')
    day=data['checked'][:10]
    main=data['photos']
    products={x['product'] for x in main}
    extra=[x for x in read_json(DEST/'shortlist.json',[]) if x['product'] in products]
    path=DEST/f'GU_{day}.zip'
    temp=path.with_suffix('.tmp')
    with ZipFile(temp,'w',compression=ZIP_DEFLATED) as z:
        for rows,folder,name,title,description in [
            (main,'モデルID一致','index.html','GU 掲載写真','モデルID 1642 の写真。写真を開くと元サイズで表示されます。'),
            (extra,'未確認','shortlist.html','同じ商品の追加候補','モデルIDが付いていない着用写真です。本人かどうかは未確認です。')]:
            files={}
            manifest=[]
            for x in rows:
                digest=x['sha256']
                if digest not in files:
                    src=DEST/x['file']
                    if hashlib.sha256(src.read_bytes()).hexdigest()!=digest:
                        raise ValueError(src)
                    label=re.sub(r'[/\\:*?"<>|]','_',x['name'])
                    filename=f"{folder}/{x['product'][1:7]}_{label}_{x['color'] or '共通'}_{x['slot'].replace('/','-')}_{digest[:8]}.jpg"
                    files[digest]=filename
                    z.write(src,filename)
                manifest.append(dict(x,file=files[digest]))
            z.writestr(folder+'/掲載情報.json',json.dumps(manifest,ensure_ascii=False,indent=2))
            page=DEST/(name+'.export')
            gallery(manifest,title,description,page)
            z.write(page,name)
            page.unlink()
            print(folder,len(files))
    with ZipFile(temp) as z:
        if z.testzip():raise ValueError('ZIP failed verification')
    temp.replace(path)
    print(path)

if __name__=='__main__':export()

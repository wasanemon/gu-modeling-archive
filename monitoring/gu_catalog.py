"""Read all public GU Japan product details. Cache each successful response for resumption."""
import json, time, re, threading
from concurrent.futures import ThreadPoolExecutor
from check_gu import API, Fetcher, write_json, read_json, FetchError

CATEGORIES = {'WOMEN':2256, 'MEN':2257, 'KIDS・TEEN':2258}

def catalog(fetch, work):
    counts, keys = {}, {}
    for name, gender in CATEGORIES.items():
        ids = set()
        offset = 0
        total = None
        while total is None or offset < total:
            url = f'{API}/products?path={gender}&sort=1&offset={offset}&limit=100'
            raw = json.loads(fetch(url))
            page = raw['result']['pagination']
            rows = raw['result']['items']
            if total is None:
                total = page['total']
            if (raw['status']!='ok' or not total or total!=page['total'] or offset!=page['offset']
                    or len(rows)!=page['count'] or len(rows)!=min(100,total-offset)):
                raise FetchError(f'Incomplete listing {name} at {offset}')
            for x in rows:
                key = x['productId']+'_'+x['priceGroup']
                if not re.fullmatch(r'E[0-9]{6}-[0-9]{3}_[0-9]{2}',key) or key in ids:
                    raise FetchError(f'Duplicate or invalid identifier {key}')
                ids.add(key)
                keys.setdefault(key,[]).append(name)
            offset+=len(rows)
        counts[name]=total
        print(name,total,flush=True)
    write_json(work/'catalog.json',dict(counts=counts,keys=keys))
    return counts,keys

def collect(work):
    fetch=Fetcher()
    fetch.deadline=time.monotonic()+3600
    cache=work/'details'
    cache.mkdir(exist_ok=True,parents=True)
    if (work/'catalog.json').exists():
        saved=read_json(work/'catalog.json')
        counts,keys=saved['counts'],saved['keys']
    else:
        counts,keys=catalog(fetch,work)
    print('Products',len(keys),flush=True)
    stop=threading.Event()
    def download(key):
        pid,group=key.split('_')
        path=cache/(key+'.json')
        if path.exists():return
        if stop.is_set():return 'paused after access error'
        try:
            raw=json.loads(fetch(f'{API}/products/{pid}/price-groups/{group}/details'))
            d=raw['result']
            if (raw['status']!='ok' or d['productId']!=pid or d['priceGroup']!=group or not d.get('images')):
                raise FetchError(f'Invalid details {key}')
            write_json(path,d)
        except Exception as e:
            if getattr(e,'kind','')=='access_denied' or 'HTTP 429' in str(e):
                stop.set()
            return str(e)
    errors={}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for n,(key,err) in enumerate(zip(keys,pool.map(download,keys)),1):
            if err:errors[key]=err
            if n%100==0:print(n,'checked',len(errors),'errors',flush=True)
    write_json(work/'errors.json',errors)
    print('Details',len(keys)-len(errors),'errors',len(errors),list(errors.items())[:3],flush=True)
    return counts,keys,errors

if __name__=='__main__':
    from check_gu import ROOT, now
    folder=ROOT/'.gu-cache'/now()[:10]
    print(folder,flush=True)
    if collect(folder)[2]:raise SystemExit(2)

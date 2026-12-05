#!/usr/bin/env python3
"""GU public catalog monitor. Python standard library + curl; no browser/login."""
import argparse
import concurrent.futures
from datetime import datetime, timezone, timedelta
import fcntl
import hashlib
import html
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit, urlunsplit, urlencode, parse_qsl

ROOT = Path(__file__).resolve().parent
SOURCE = 'https://www.gu-global.com/jp/ja/men/all-item?sort=1'
API = 'https://www.gu-global.com/jp/api/commerce/v5/ja'
CATALOG = API + '/products?path=2257&sort=1&offset=0&limit=100'
JST = timezone(timedelta(hours=9))


def now():
    return datetime.now(JST).isoformat(timespec='seconds')


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(path)


def read_json(path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


class FetchError(RuntimeError):
    def __init__(self, message, kind='validation_error'):
        super().__init__(message)
        self.kind = kind


class Fetcher:
    def __init__(self):
        self.deadline = time.monotonic() + 600

    def __call__(self, url):
        u = urlsplit(url)
        if u.scheme != 'https' or u.hostname not in {'www.gu-global.com', 'image.uniqlo.com'}:
            raise FetchError('Unexpected URL: ' + url)
        for attempt in range(2):
            remaining = self.deadline - time.monotonic()
            if remaining < 1:
                raise FetchError('10 minute execution limit', 'timeout')
            timeout = min(30, int(remaining))
            p = subprocess.run(['curl', '--silent', '--show-error', '--location',
                '--proto', '=https', '--proto-redir', '=https', '--connect-timeout', '10',
                '--max-time', str(timeout), '--write-out', '\n%{http_code}', url],
                capture_output=True, timeout=timeout + 3)
            data, _, code = p.stdout.rpartition(b'\n')
            status = int(code) if code.isdigit() else 0
            if p.returncode == 0 and status == 200:
                return data
            if status in (401, 403):
                raise FetchError(f'HTTP {status}: {url}', 'access_denied')
            if status in (404, 410):
                raise FetchError(f'HTTP {status}: {url}', 'not_found')
            if attempt == 0 and (status == 0 or status == 429 or 500 <= status < 600):
                time.sleep(2)
                continue
            raise FetchError(f'HTTP {status}, curl {p.returncode}: {url}', 'http_error')


def thumbnail(url):
    u = urlsplit(url)
    q = dict(parse_qsl(u.query))
    q['width'] = '300'
    return urlunsplit((u.scheme, u.netloc, u.path, urlencode(q), ''))


def normalize(payload, fetch=None, resolution_dir=None):
    if payload.get('status') != 'ok':
        raise FetchError('Catalog response status is not ok')
    r = payload['result']
    products, page = r['items'], r['pagination']
    expected = min(100, page['total'])
    if expected < 1 or page['offset'] != 0 or len(products) != expected or page['count'] != expected:
        raise FetchError('Incomplete or empty catalog response')
    items = []
    for rank, p in enumerate(products, 1):
        key = p['productId']
        color = p['representativeColorDisplayCode']
        if not re.fullmatch(r'E\d{6}-\d{3}', key) or not re.fullmatch(r'\d{2}', p['priceGroup']):
            raise FetchError('Unexpected product identifier')
        main_image = p.get('images', {}).get('main', {}).get(color, {}).get('image')
        image_source = 'catalog'
        if not main_image and fetch is not None:
            # The catalog can omit a sold-out color while still selecting it as
            # representative. Resolve that exact color from public details;
            # never silently substitute a different color or invent an image URL.
            endpoint = f'{API}/products/{key}/price-groups/{p["priceGroup"]}/details'
            details = json.loads(fetch(endpoint))
            if resolution_dir is not None:
                write_json(resolution_dir / (key + '.json'), details)
            product = details.get('result', {})
            if (details.get('status') != 'ok' or product.get('productId') != key
                    or product.get('priceGroup') != p['priceGroup']):
                raise FetchError('Mismatched image detail response: ' + key)
            main_image = product.get('images', {}).get('main', {}).get(color, {}).get('image')
            image_source = 'product_details'
        if not isinstance(main_image, str) or not main_image:
            raise FetchError(f'Missing representative image: {key}, color {color}')
        canonical = f'https://www.gu-global.com/jp/ja/products/{key}/{p["priceGroup"]}'
        items.append(dict(rank=rank, product_key=key, name=p['name'],
            canonical_url=canonical, url=canonical + '?colorDisplayCode=' + color,
            price_group=p['priceGroup'], image_url=thumbnail(main_image),
            image_source=image_source, representative_color=color))
    if len({x['product_key'] for x in items}) != len(items):
        raise FetchError('Duplicate product IDs in catalog')
    return items, page['total']


def compare(old, current):
    if old is None:
        return dict(initial_baseline=True, entered=[], left_window=[], changed=[], reordered=[], meaningful=False)
    before = {x['product_key']: x for x in old['items']}
    after = {x['product_key']: x for x in current}
    changed, reordered = [], []
    for key in before.keys() & after.keys():
        fields = [f for f in ('name', 'canonical_url', 'image_url', 'image_sha256')
                  if before[key].get(f) != after[key].get(f)]
        if fields:
            changed.append(dict(product_key=key, fields=fields,
                                before={f: before[key].get(f) for f in fields},
                                after={f: after[key].get(f) for f in fields}))
        if before[key]['rank'] != after[key]['rank']:
            reordered.append(dict(product_key=key, before=before[key]['rank'], after=after[key]['rank']))
    entered = [x for x in after if x not in before]
    left = [x for x in before if x not in after]
    return dict(initial_baseline=False, entered=entered, left_window=left,
                changed=sorted(changed, key=lambda x: x['product_key']),
                reordered=sorted(reordered, key=lambda x: x['after']),
                meaningful=bool(entered or left or changed or reordered))


def save_image(fetch, url, path):
    data = fetch(url)
    if not (data.startswith(b'\xff\xd8\xff') or data.startswith(b'\x89PNG\r\n\x1a\n')
            or (data.startswith(b'RIFF') and data[8:12] == b'WEBP')):
        raise FetchError('Not an image: ' + url)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def image_urls(images):
    urls = []
    def visit(value):
        if isinstance(value, dict):
            if isinstance(value.get('image'), str):
                urls.append(value['image'])
            for k, v in value.items():
                if k != 'chip':
                    visit(v)
        elif isinstance(value, list):
            for v in value:
                visit(v)
    visit(images)
    return list(dict.fromkeys(urls))


def archive_candidate(fetch, item, folder, archive_root):
    key = item['product_key']
    folder.mkdir(parents=True, exist_ok=True)
    endpoint = f'{API}/products/{key}/price-groups/{item["price_group"]}/details'
    payload = json.loads(fetch(endpoint))
    if payload.get('status') != 'ok' or payload['result']['productId'] != key:
        raise FetchError('Invalid product detail response')
    write_json(folder / 'details.json', payload)
    detail = payload['result']
    photos = []
    urls = image_urls(detail['images'])
    if not urls:
        raise FetchError('No detail images')
    for n, url in enumerate(urls, 1):
        filename = f'{n:03}.jpg'
        photos.append(dict(url=url, file=filename, sha256=save_image(fetch, url, folder / filename)))
    # Save original HTML if obtainable; JSON and local photos remain independently usable.
    try:
        source = fetch(item['url'])
        if b'<html' not in source.lower() or key[1:7].encode() not in source:
            raise FetchError('Unexpected product page HTML')
        (folder / 'source.html').write_bytes(source)
        html_status = 'saved'
    except (FetchError, subprocess.TimeoutExpired) as exc:
        html_status = str(exc)
    known = read_json(archive_root / '商品情報.json', {})
    known_photos = read_json(archive_root / '写真一覧.json', [])
    matching_names = [k for k, v in known.items() if v.get('name') == item['name']]
    reused = sorted({p['product_id'] for p in known_photos if p.get('url') in urls})
    manifest = dict(product_key=key, name=item['name'], url=item['url'], checked_at=now(),
                    photos=photos, source_html=html_status, known_product_id=key[1:7] in known,
                    same_name_product_ids=matching_names, reused_image_product_ids=reused,
                    person_identification='未確認（顔から本人判定は行わない）')
    write_json(folder / 'manifest.json', manifest)
    body = ''.join(f'<a href="{p["file"]}"><img loading="lazy" src="{p["file"]}"></a>' for p in photos)
    (folder / 'index.html').write_text('<!doctype html><meta charset="utf-8"><title>' +
        html.escape(item['name']) + '</title><style>body{font:16px sans-serif;margin:24px}img{width:300px;max-width:100%}</style>' +
        '<h1>' + html.escape(item['name']) + '</h1><p>取得日時: ' + now() +
        '</p><p>保存した公開画像の一覧です。元サイトの画面のスクリーンショットではありません。</p>' +
        f'<p><a href="{html.escape(item["url"], quote=True)}">元の商品ページ</a></p>' + body)
    return manifest


def gallery(run, items, diff, candidates):
    candidate_ids = set(candidates)
    cards = []
    for item in items:
        key = item['product_key']
        note = '今回の確認候補・本人掲載は未確認' if key in candidate_ids else ''
        details = f'<a href="candidates/{key}/index.html">保存画像</a>' if (run / 'candidates' / key / 'index.html').exists() else ''
        cards.append(f'<article><img loading="lazy" src="images/{key}.jpg"><h2>{item["rank"]}. {html.escape(item["name"])}</h2><p>{key}</p><p>{note}</p>{details} <a href="{html.escape(item["url"], quote=True)}">元ページ</a></article>')
    (run / 'index.html').write_text('<!doctype html><meta charset="utf-8"><title>GU新作順 取得記録</title>' +
        '<style>body{font:16px sans-serif;margin:24px;background:#f5f5f5}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:16px}article{background:white;padding:12px}img{width:100%}h2{font-size:16px}</style>' +
        '<h1>GUメンズ新作順・先頭100件</h1><p>取得日時: ' + now() + '</p>' +
        f'<p>範囲内へ追加 {len(diff["entered"])}件 / 内容変更 {len(diff["changed"])}件 / 順位変更 {len(diff["reordered"])}件 / 範囲外へ移動 {len(diff["left_window"])}件</p>' +
        '<p>追加は新発売とは限らず、範囲外への移動は販売終了を意味しません。保存したデータによる一覧で、元サイトの画面キャプチャではありません。</p><div class="grid">' + ''.join(cards) + '</div>')


def run_check(root=ROOT, fetch=None):
    root.mkdir(parents=True, exist_ok=True)
    fetch = fetch or Fetcher()
    stamp = datetime.now(JST).strftime('%Y-%m-%dT%H%M%S-%f')
    run = root / 'runs' / stamp
    run.mkdir(parents=True)
    old = read_json(root / 'baseline.json')
    if old:
        write_json(run / 'previous-baseline.json', old)
    previous_attempt = read_json(root / 'last_attempt.json', {})
    result = dict(started_at=now(), source_url=SOURCE, api_url=CATALOG,
                  run_path=str(run), baseline_updated=False,
                  previous_status=previous_attempt.get('status'))
    try:
        raw = fetch(CATALOG)
        (run / 'catalog-response.json').write_bytes(raw)
        items, total = normalize(json.loads(raw), fetch, run / 'image-metadata')
        def download(item):
            dest = run / 'images' / (item['product_key'] + '.jpg')
            item['image_sha256'] = save_image(fetch, item['image_url'], dest)
            item['image_local_path'] = str(dest.relative_to(root))
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(download, items))
        diff = compare(old, items)
        write_json(run / 'diff.json', diff)
        pending = read_json(root / 'pending_candidates.json', {})
        by_id = {x['product_key']: x for x in items}
        for key in diff['entered'] + [x['product_key'] for x in diff['changed']]:
            pending[key] = by_id[key]
        # Persist pending work before advancing the list baseline, including failures.
        write_json(root / 'pending_candidates.json', pending)
        candidate_results, errors = {}, {}
        for key, item in list(pending.items()):
            try:
                candidate_results[key] = archive_candidate(fetch, item, run / 'candidates' / key,
                                                          root.parent / 'GU_商品写真')
                del pending[key]
            except Exception as exc:
                errors[key] = str(exc)
        write_json(root / 'pending_candidates.json', pending)
        write_json(run / 'candidates.json', dict(saved=candidate_results, errors=errors))
        gallery(run, items, diff, set(candidate_results) | set(errors))
        listing = dict(source_url=SOURCE, api_url=CATALOG, checked_at=result['started_at'],
                       sort='新作順', sort_verified=True, total_listed=total, scope='先頭100商品',
                       method='public_commerce_api', items=items, item_count=len(items),
                       image_hash_count=len(items), status='success', completed_at=now())
        write_json(run / 'listing.json', listing)
        result.update(status='partial' if errors else 'success', item_count=len(items),
                      image_hash_count=len(items), total_listed=total, diff=diff,
                      candidate_count=len(candidate_results), candidate_errors=errors,
                      meaningful=diff['meaningful'], gallery=str(run / 'index.html'))
        write_json(run / 'result.json', result)
        write_json(root / 'baseline.json', listing)
        result['baseline_updated'] = True
    except Exception as exc:
        result.update(status='failed', error=str(exc), error_type=getattr(exc, 'kind', 'parse_or_io_error'),
                      meaningful=False)
    result['completed_at'] = now()
    write_json(run / 'result.json', result)
    write_json(root / 'last_attempt.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args()
    args.root.mkdir(parents=True, exist_ok=True)
    with (args.root / '.check.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Another monitor run is active', file=sys.stderr)
            return 3
        result = run_check(args.root)
    compact = {k: v for k, v in result.items() if k != 'diff'}
    if 'diff' in result:
        compact['difference_counts'] = {k: len(result['diff'][k]) for k in ('entered', 'left_window', 'changed', 'reordered')}
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    return 0 if result['status'] == 'success' else 2


if __name__ == '__main__':
    sys.exit(main())

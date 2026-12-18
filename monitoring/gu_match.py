"""Compare new GU photos locally with the 13 original, user-selected main shots."""
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor

import cv2 as cv
import numpy as np

from check_gu import ROOT, Fetcher, now, read_json, write_json, thumbnail
from gu_models import CACHE, DEST, TARGET, entries

MODELS = {
    'face_detection_yunet_2023mar.onnx': '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4',
    'face_recognition_sface_2021dec.onnx': '0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79',
}
THRESHOLD = 0.363
cv.setNumThreads(1)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def original_photos():
    root = ROOT.parent / 'GU_商品写真'
    return [root / x['path'] for x in read_json(root/'写真一覧.json') if x['kind']=='main']


class Compare:
    def __init__(self):
        for model, digest in MODELS.items():
            if sha((CACHE / model).read_bytes()) != digest:
                raise ValueError('Check model file: ' + model)
        detector, recognizer = [str(CACHE / name) for name in MODELS]
        self.detect = cv.FaceDetectorYN.create(detector, '', (320,320), 0.60)
        self.model = cv.FaceRecognizerSF.create(recognizer, '')
        self.refs = []
        ref_hashes = []
        for photo in original_photos():
            ref_hashes.append(sha(photo.read_bytes()))
            img = cv.resize(cv.imread(str(photo)), (720,960), interpolation=cv.INTER_AREA)
            faces = self.find(img)
            if len(faces) != 1:
                raise ValueError('Expected one face in ' + photo.name)
            self.refs.append(self.vector(img, faces[0]))
        if len(self.refs) != 13:
            raise ValueError('Incomplete reference set')
        self.refs = np.asarray(self.refs)
        self.version = sha(str([ref_hashes, MODELS, THRESHOLD, 'v1']).encode())[:16]

    def find(self, img):
        if img is None:
            raise ValueError('Invalid image')
        self.detect.setInputSize((img.shape[1],img.shape[0]))
        faces = self.detect.detect(img)[1]
        return [] if faces is None else faces

    def vector(self, img, face):
        aligned = self.model.alignCrop(img, face)
        v = self.model.feature(aligned).flatten()
        return v / max(np.linalg.norm(v), 1e-8)

    def priority(self, path):
        # A second look at the original affects ordering only, never retention.
        img = cv.imread(str(path))
        h,w = img.shape[:2]
        img = cv.resize(img, (720, round(h*720/w)), interpolation=cv.INTER_AREA)
        return any(np.count_nonzero(self.refs @ self.vector(img, f) >= 0.50) >= 3
                   for f in self.find(img))

    def matches(self, img):
        faces = self.find(img)
        return bool(len(faces)), any(np.max(self.refs @ self.vector(img,f)) >= THRESHOLD for f in faces)


def compare(work):
    db = read_json(CACHE/'screened.json')
    if read_json(work/'errors.json') != {}:
        raise RuntimeError('Incomplete product catalog')
    engine = Compare()
    state = CACHE / ('decisions-' + engine.version + '.json')
    decisions = read_json(state, {})
    catalog = read_json(work/'catalog.json')['keys']
    urls = set()
    known = set()
    for k in catalog:
        for x in entries(read_json(work/'details'/(k+'.json'))):
            (known if TARGET in x['models'] else urls).add(x['url'])
    urls -= known
    missing = [u for u in urls if db.get(u,{}).get('date') != work.name]
    if missing or not urls:
        raise RuntimeError(f'Finish --review-only first: {len(missing)} previews missing')
    pending = {}
    for u in sorted(urls):
        digest = db[u]['sha256']
        if digest not in decisions:
            pending.setdefault(digest, u)
    print('Images',len(urls),'new previews',len(pending),flush=True)
    fetch = Fetcher()
    fetch.deadline = time.monotonic()+3600
    failures = {}
    def larger(u):
        data = fetch(thumbnail(u).replace('width=300','width=640'))
        return cv.imdecode(np.frombuffer(data,np.uint8),cv.IMREAD_COLOR)
    items = list(pending.items())
    with ThreadPoolExecutor(max_workers=6) as pool:
        for i in range(0,len(items),100):
            tasks = {}
            for digest,u in items[i:i+100]:
                preview = (CACHE/'previews'/db[u]['preview']).read_bytes()
                if sha(preview) != digest:
                    raise ValueError('Preview digest changed')
                img = cv.imdecode(np.frombuffer(preview,np.uint8),cv.IMREAD_COLOR)
                faces = engine.find(img)
                if len(faces) or db[u]['faces'] or '_sub18_' in u:
                    tasks[digest] = (u,pool.submit(larger,u))
                else:
                    decisions[digest] = [False, False]
            for digest,(u,task) in tasks.items():
                try:
                    detected,match = engine.matches(task.result())
                    decisions[digest] = [detected, match]
                except Exception as e:
                    failures[u] = str(e)
                    if getattr(e,'kind','')=='access_denied' or '429' in str(e) or len(failures)>15:
                        write_json(state,decisions)
                        raise
            write_json(state,decisions)
            if i%500==0:print('Checked',min(i+100,len(items)), 'errors',len(failures),flush=True)
    results = {u:decisions[db[u]['sha256']] for u in sorted(urls) if db[u]['sha256'] in decisions}
    report = dict(date=work.name,products=len(catalog),total=len(urls),checked=len(results),
                  detected=[u for u,(face,_) in results.items() if face],
                  matches=[u for u,(_,match) in results.items() if match],errors=failures)
    write_json(work/'face-result.json', report)
    print('Finished',len(results),'detected',len(report['detected']),'candidates',len(report['matches']),'errors',len(failures),flush=True)
    return report


if __name__ == '__main__':
    day = CACHE/now()[:10]
    report = compare(day)
    from gu_shortlist import save_face_candidates
    save_face_candidates(day,report)
    from gu_shortlist import render
    engine = Compare()
    rows = read_json(DEST/'shortlist.json')
    checks = {}
    for row in rows:
        if 'face' in row.get('reasons', []):
            name = row['file']
            if name not in checks:
                checks[name] = engine.priority(DEST/name)
            row['priority'] = bool(checks[name])
    render(rows)
    summary = dict(products=report['products'], total=report['total'], checked=report['checked'],
                   detected=len(report['detected']), matched=len(report['matches']), errors=len(report['errors']))
    write_json(DEST/'runs'/day.name/'face-summary.json',summary)
    if report['errors']:
        raise SystemExit(2)

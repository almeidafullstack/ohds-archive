#!/usr/bin/env python3
"""Photo-submission triage for the OHD photo archive.

Driven by the /triage-photos skill (.claude/skills/triage-photos/SKILL.md); each
command does one deterministic step so the agent never handles photo bytes.

  pull                 fetch un-triaged form rows + photos, make review previews
  docs --assets F      write the review artifact's db documents for this pull
  mark --status S ...  set "Triage status" on sheet rows (Queued/Published/Rejected)
  build --db DIR       apply approved reviews: webp derivatives + data.json + BUILD
  verify               integrity check of docs/data.json against docs/thumbs, docs/view
  doctor               one-time setup check, with plain-language fixes

Talks to the Apps Script web app in tools/triage/endpoint.gs. Its URL and token
live in tools/triage/.env (git-ignored):
  TRIAGE_ENDPOINT=https://script.google.com/macros/s/.../exec
  TRIAGE_TOKEN=...
Add --fixture DIR to any command to use a local stand-in instead (DIR/list.json,
DIR/files/<id>.<ext>), for testing without the live form.

Needs Pillow with WebP. HEIC uploads are converted with macOS `sips`, or with
pillow-heif if installed.
"""
import argparse, base64, datetime, json, mimetypes, os, re, shutil, subprocess, sys, unicodedata
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(ROOT, 'docs')
HERE = os.path.join(ROOT, 'tools', 'triage')
WORK = os.path.join(HERE, 'work')
DATA = os.path.join(DOCS, 'data.json')
INDEX = os.path.join(DOCS, 'index.html')

THUMB = (480, 72)    # long edge px, webp quality; must match README "Regenerating derivatives"
VIEW = (1800, 80)
PREVIEW = 1600       # review-page preview, jpeg

try:
    from PIL import Image, ImageOps
except ImportError:
    sys.exit('Pillow is required: python3 -m pip install Pillow')
try:
    import pillow_heif  # optional
    pillow_heif.register_heif_opener()
except ImportError:
    pass


# ── endpoint ────────────────────────────────────────────────────────────────

class Endpoint:
    def __init__(self, fixture=None):
        self.fixture = fixture
        if fixture:
            return
        env = dict(os.environ)
        path = os.path.join(HERE, '.env')
        if os.path.exists(path):
            for line in open(path):
                if '=' in line and not line.lstrip().startswith('#'):
                    k, v = line.split('=', 1)
                    env.setdefault(k.strip(), v.strip().strip('"\''))
        self.url, self.token = env.get('TRIAGE_ENDPOINT'), env.get('TRIAGE_TOKEN')
        if not (self.url and self.token):
            sys.exit('Missing TRIAGE_ENDPOINT / TRIAGE_TOKEN in tools/triage/.env (see tools/triage/endpoint.gs).')

    def call(self, action, **kw):
        if self.fixture:
            return self._fixture(action, **kw)
        body = json.dumps(dict(kw, action=action, token=self.token)).encode()
        req = urllib.request.Request(self.url, data=body, headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=120) as r:   # follows Apps Script's 302 to the result
            raw = r.read().decode()
        try:
            res = json.loads(raw)
        except ValueError:
            sys.exit('Endpoint did not return JSON. Is the web app deployed with access "Anyone"?')
        if 'error' in res:
            sys.exit(f'Endpoint error on {action}: {res["error"]}')
        return res

    def _fixture(self, action, **kw):
        lst = json.load(open(os.path.join(self.fixture, 'list.json')))
        if action == 'list':
            st = kw.get('status', '')
            return {'items': [i for i in lst['items'] if i.get('status', '') == st]}
        if action == 'file':
            d = os.path.join(self.fixture, 'files')
            for f in os.listdir(d):
                if f.split('.')[0] == kw['id']:
                    data = open(os.path.join(d, f), 'rb').read()
                    return {'name': f, 'mimeType': mimetypes.guess_type(f)[0] or '', 'data': base64.b64encode(data).decode()}
            sys.exit(f'fixture has no file {kw["id"]}')
        if action == 'mark':
            for u in kw['updates']:
                for i in lst['items']:
                    if i['row'] == u['row']:
                        i['status'] = u['status']
            json.dump(lst, open(os.path.join(self.fixture, 'list.json'), 'w'), indent=1)
            return {'updated': len(kw['updates'])}


def sub_id(item):
    return 'r%d-%s' % (item['row'], re.sub(r'\D', '', item['submitted_at'])[:14])


def fetch_original(ep, file_id, dest_dir):
    """Download one upload; return a path Pillow can open (HEIC converted to JPEG)."""
    os.makedirs(dest_dir, exist_ok=True)
    res = ep.call('file', id=file_id)
    ext = os.path.splitext(res.get('name', ''))[1].lower() or mimetypes.guess_extension(res.get('mimeType', '')) or '.bin'
    path = os.path.join(dest_dir, file_id + ext)
    with open(path, 'wb') as f:
        f.write(base64.b64decode(res['data']))
    try:
        Image.open(path).verify()
        return path, res.get('name', '')
    except Exception:
        pass
    if shutil.which('sips'):
        jpg = os.path.splitext(path)[0] + '.converted.jpg'
        subprocess.run(['sips', '-s', 'format', 'jpeg', path, '--out', jpg], check=True, capture_output=True)
        return jpg, res.get('name', '')
    sys.exit(f'Cannot read {res.get("name")} ({res.get("mimeType")}). Install pillow-heif for HEIC.')


def load_image(path, rotate=0):
    im = ImageOps.exif_transpose(Image.open(path))
    if rotate:
        im = im.rotate(-int(rotate), expand=True)       # rotate is degrees clockwise
    return im.convert('RGB')


def fit(im, edge):
    im = im.copy()
    im.thumbnail((edge, edge), Image.LANCZOS)
    return im


# ── archive helpers ─────────────────────────────────────────────────────────

def load_data():
    return json.load(open(DATA, encoding='utf-8'))


def save_data(d):
    with open(DATA, 'w', encoding='utf-8') as f:
        f.write(json.dumps(d, indent=1, ensure_ascii=False) + '\n')


def archive_meta(d):
    """Address list for the review page: matching, interpolation, counts."""
    rows = []
    for a in d['addresses']:
        rows.append([a['address'], a['street'], a['lat'], a['lon'], len({p.get('clean_file') or p['file'] for p in a['photos']})])
    years = sorted({p['year'] for a in d['addresses'] for p in a['photos'] if p['year']} |
                   {s['year'] for s in d['scenes'] if s.get('year')})
    return {'addresses': rows, 'years': years, 'updated': datetime.date.today().isoformat()}


def slug(s):
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', '-', s).strip('-')


def default_caption(address, year):
    cap = re.sub(r'\b(St|Blvd|Ave|Pl)$', r'\1.', address.replace('-', '–'))
    return f'{cap}, {year}' if year else cap


def bump_build():
    html = open(INDEX, encoding='utf-8').read()
    today = datetime.date.today().isoformat()
    m = re.search(r"const BUILD = '([^']+)';", html)
    old = m.group(1)
    suffix = old[len(today):] if old.startswith(today) else ''
    nxt = today + (chr(ord(suffix[-1]) + 1) if suffix else 'a')
    html = html.replace(f"const BUILD = '{old}';", f"const BUILD = '{nxt}';", 1)
    open(INDEX, 'w', encoding='utf-8').write(html)
    return old, nxt


# ── commands ────────────────────────────────────────────────────────────────

def cmd_pull(ep, args):
    items = ep.call('list', status='')['items']
    if os.path.isdir(WORK):
        shutil.rmtree(WORK)
    os.makedirs(WORK)
    out = []
    for it in items:
        sid = sub_id(it)
        d = os.path.join(WORK, sid)
        photos = []
        for fid in it['files']:
            path, name = fetch_original(ep, fid, os.path.join(d, 'orig'))
            prev = os.path.join(d, f'{fid}.jpg')
            fit(load_image(path), PREVIEW).save(prev, 'JPEG', quality=85)
            w, h = Image.open(prev).size
            photos.append({'drive_id': fid, 'name': name, 'preview': os.path.relpath(prev, ROOT), 'w': w, 'h': h})
        out.append(dict(it, id=sid, photos=photos))
    json.dump({'pulled_at': datetime.datetime.now().isoformat(timespec='seconds'), 'items': out},
              open(os.path.join(WORK, 'pull.json'), 'w'), indent=1)
    json.dump(archive_meta(load_data()), open(os.path.join(WORK, 'meta.json'), 'w'))
    previews = [p['preview'] for i in out for p in i['photos']]
    print(json.dumps({'new_submissions': len(out), 'photos': len(previews),
                      'rows': [i['row'] for i in out], 'previews': previews}, indent=1))


def cmd_doctor(ep, args):
    def ok(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=30).returncode == 0
        except Exception:
            return False
    from PIL import features
    checks = {
        'pillow_webp': features.check('webp'),
        'heic_support': bool(shutil.which('sips')) or 'pillow_heif' in sys.modules,
        'endpoint_configured': os.path.exists(os.path.join(HERE, '.env')),
        'github_cli': ok(['gh', 'auth', 'status']),
        'git_identity': ok(['git', 'config', 'user.email']),
    }
    if checks['endpoint_configured']:
        try:
            Endpoint().call('list', status='')
            checks['endpoint_reachable'] = True
        except SystemExit as e:
            checks['endpoint_reachable'] = str(e)
    print(json.dumps(checks, indent=1))


def cmd_docs(ep, args):
    """assets.json maps preview path -> {"id": ..., "url": ...} from the Artifact asset upload."""
    pull = json.load(open(os.path.join(WORK, 'pull.json')))
    assets = json.load(open(args.assets))
    ddir = os.path.join(WORK, 'docs')
    os.makedirs(ddir, exist_ok=True)
    writes = []
    for it in pull['items']:
        photos = []
        for p in it['photos']:
            a = assets.get(p['preview'])
            if not a:
                sys.exit(f'no asset for {p["preview"]}')
            photos.append({'asset_id': a['id'], 'url': a['url'], 'drive_id': p['drive_id'],
                           'name': p['name'], 'w': p['w'], 'h': p['h']})
        doc = {'id': it['id'], 'row': it['row'], 'submitted_at': it['submitted_at'],
               'address_raw': it['address'], 'info_raw': it['info'], 'year_raw': it['year'],
               'permission_raw': it['permission'], 'photos': photos, 'state': 'queued'}
        path = os.path.join(ddir, it['id'] + '.json')
        json.dump(doc, open(path, 'w'), indent=1)
        writes.append({'op': 'set', 'collection': 'submissions', 'doc_id': it['id'], 'file_path': path})
    meta = {'op': 'set', 'collection': 'meta', 'doc_id': 'archive', 'file_path': os.path.join(WORK, 'meta.json')}
    if args.meta_version:
        meta['if_version'] = args.meta_version
    writes.append(meta)
    json.dump(writes, open(os.path.join(WORK, 'batch.json'), 'w'), indent=1)
    print(json.dumps({'batch': os.path.join(WORK, 'batch.json'), 'writes': len(writes)}, indent=1))


def cmd_mark(ep, args):
    res = ep.call('mark', updates=[{'row': r, 'status': args.status, 'note': args.note} for r in args.rows])
    print(json.dumps(res))


def read_db_dir(base, coll):
    """Docs saved by ArtifactData read with out_dir: <base>/<coll>/<id>.json."""
    d = os.path.join(base, coll)
    out = {}
    if not os.path.isdir(d):
        return out
    for f in os.listdir(d):
        if f.endswith('.json'):
            doc = json.load(open(os.path.join(d, f)))
            if isinstance(doc.get('data'), dict) and 'version' in doc:   # {id, data, version, updatedAt}
                doc = doc['data']
            out[f[:-5]] = doc
    return out


def cmd_build(ep, args):
    subs = read_db_dir(args.db, 'submissions')
    reviews = read_db_dir(args.db, 'reviews')
    data = load_data()
    by_addr = {a['address']: a for a in data['addresses']}
    report = {'published': [], 'rejected': [], 'skipped': [], 'new_addresses': [], 'photos_added': 0}
    problems = []
    for sid, sub in sorted(subs.items()):
        if sub.get('state') != 'queued':
            continue
        rv = reviews.get(sid)
        dec = rv and rv.get('decision')
        if dec == 'reject':
            report['rejected'].append({'id': sid, 'row': sub['row'], 'note': rv.get('note', '')})
            continue
        if dec != 'approve':
            report['skipped'].append({'id': sid, 'row': sub['row'], 'decision': dec or 'unreviewed'})
            continue
        addr, street = (rv.get('address') or '').strip(), (rv.get('street') or '').strip()
        year = (rv.get('year') or '').strip() or None
        if not addr or not street:
            problems.append(f'{sid}: approved without address/street')
            continue
        if year and not re.fullmatch(r'\d{4}', year):
            problems.append(f'{sid}: year "{year}" is not a 4-digit year')
            continue
        if not str(sub.get('permission_raw', '')).lower().startswith('yes'):
            problems.append(f'{sid}: submitter did not confirm permission')
            continue
        entry = by_addr.get(addr)
        if not entry:
            if rv.get('lat') is None or rv.get('lon') is None:
                problems.append(f'{sid}: new address "{addr}" has no coordinates')
                continue
            entry = {'address': addr, 'street': street, 'photos': [], 'lat': float(rv['lat']),
                     'lon': float(rv['lon']), 'description': ''}
            data['addresses'].append(entry)
            by_addr[addr] = entry
            report['new_addresses'].append(addr)
        if rv.get('use_info_as_description') and (rv.get('description') or '').strip() and not entry['description']:
            entry['description'] = rv['description'].strip()
        opts = rv.get('photos') or []
        added = []
        for i, p in enumerate(sub['photos']):
            o = opts[i] if i < len(opts) and isinstance(opts[i], dict) else {}
            if o.get('include') is False:
                continue
            stem = f'{addr} - {year} - s{sub["row"]}' if year else f'{addr} - s{sub["row"]}'
            if len(sub['photos']) > 1:
                stem += f'-{i + 1}'
            clean = f'{street}/{stem}.jpg'
            path, _ = fetch_original(ep, p['drive_id'], os.path.join(WORK, 'build', sid))
            im = load_image(path, o.get('rotate', 0))
            for base, (edge, q) in (('thumbs', THUMB), ('view', VIEW)):
                dest = os.path.join(DOCS, base, clean[:-4] + '.webp')
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                fit(im, edge).save(dest, 'WEBP', quality=q, method=6)   # no exif= arg: metadata stripped
            entry['photos'].append({'file': slug(stem) + '.jpg', 'original': p.get('name') or stem,
                                    'year': year, 'street': street, 'clean_file': clean,
                                    'caption': (rv.get('caption') or '').strip() or default_caption(addr, year)})
            added.append(clean)
        report['photos_added'] += len(added)
        report['published'].append({'id': sid, 'row': sub['row'], 'address': addr, 'files': added})
    if problems:
        print(json.dumps({'problems': problems}, indent=1))
        sys.exit(1)
    if report['photos_added']:
        save_data(data)
        report['build'] = bump_build()
    os.makedirs(WORK, exist_ok=True)
    json.dump(report, open(os.path.join(WORK, 'build_report.json'), 'w'), indent=1)
    print(json.dumps(report, indent=1))


def cmd_verify(ep, args):
    d = load_data()
    missing, files = [], set()
    for a in d['addresses']:
        for k in ('address', 'street', 'lat', 'lon', 'photos'):
            if k not in a:
                missing.append(f'{a.get("address")}: no {k}')
        for p in a['photos']:
            rel = (p.get('clean_file') or p['file'])
            files.add(rel)
            for base in ('thumbs', 'view'):
                if not os.path.exists(os.path.join(DOCS, base, re.sub(r'\.jpe?g$', '.webp', rel, flags=re.I))):
                    missing.append(f'{base}/{rel}')
    for s in d['scenes']:
        rel = s.get('clean_file') or ('_scenes/' + s['original'])
        files.add('scene:' + rel)
        for base in ('thumbs', 'view'):
            if not os.path.exists(os.path.join(DOCS, base, re.sub(r'\.jpe?g$', '.webp', rel, flags=re.I))):
                missing.append(f'{base}/{rel}')
    res = {'addresses': len(d['addresses']), 'unique_photos': len(files),
           'build': re.search(r"const BUILD = '([^']+)'", open(INDEX).read()).group(1), 'problems': missing[:50]}
    print(json.dumps(res, indent=1))
    sys.exit(1 if missing else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--fixture', help='local stand-in for the endpoint')
    sp = ap.add_subparsers(dest='cmd', required=True)
    sp.add_parser('pull')
    p = sp.add_parser('docs'); p.add_argument('--assets', required=True)
    p.add_argument('--meta-version', type=int, help='current version of meta/archive, if it exists')
    p = sp.add_parser('mark'); p.add_argument('--status', required=True, choices=['Queued', 'Published', 'Rejected'])
    p.add_argument('--note'); p.add_argument('rows', nargs='+', type=int)
    p = sp.add_parser('build'); p.add_argument('--db', required=True, help='dir from ArtifactData list with out_dir')
    sp.add_parser('verify')
    sp.add_parser('doctor')
    args = ap.parse_args()
    ep = None if args.cmd in ('verify', 'doctor') else Endpoint(args.fixture)
    {'pull': cmd_pull, 'docs': cmd_docs, 'mark': cmd_mark, 'build': cmd_build, 'verify': cmd_verify,
     'doctor': cmd_doctor}[args.cmd](ep, args)


if __name__ == '__main__':
    main()

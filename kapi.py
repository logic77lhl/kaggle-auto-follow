"""Kaggle internal-API + CLI helpers shared by every competition.

Design rules (each one is a scar, see PLAYBOOK.md section 11):

  * direct first, local proxy as the single fallback -- never a retry loop
  * API failure returns None; the caller decides, nothing retries silently
  * kernel versions come from ListKernelVersions, never from guessing numbers
  * `search` and `userName` are IGNORED by ListKernels on this endpoint
    (verified 2026-11-09); the only reliable lookup is competition-scoped
    pagination with an exact slug match
"""
import csv, io, json, os, subprocess, tempfile, time, urllib.request, zipfile

BASE = 'https://www.kaggle.com/api/i/'
PROXY = os.environ.get('KAGGLE_PROXY', 'http://127.0.0.1:7890')

# Local machine profile (2026-11-10, see references/00-local.md):
#   kaggle.com API and CLI work DIRECT; the 127.0.0.1:7890 proxy is only a fallback.
#   github.com is blocked, api.github.com is open -> use gh api for repos.
_VENV = os.path.join(os.path.expanduser('~'), '.venvs', 'kaggle', 'Scripts', 'kaggle.exe')
KAGGLE_BIN = os.environ.get('KAGGLE_BIN') or (_VENV if os.path.exists(_VENV) else 'kaggle')

# The CLI prints its "outdated version" nag on STDOUT, which silently corrupts every
# csv.DictReader downstream (verified 2026-11-10: submissions() returned 0 rows).
_NOISE = ('Warning: Looks like you', 'Warning: Your Kaggle API', 'Warning: Looks like')


def _clean(text):
    """Drop the CLI's stdout warnings so CSV/JSON parsing sees only data."""
    if not text:
        return text
    lines = text.splitlines(True)
    kept = [ln for ln in lines if not ln.lstrip().startswith(_NOISE)]
    return ''.join(kept)


def api(path, body, timeout=90):
    """POST to the internal API. One direct attempt, one proxy attempt. Else None."""
    data = json.dumps(body).encode()
    err = None
    for prox in (None, PROXY):
        try:
            handler = urllib.request.ProxyHandler(
                {} if prox is None else {'http': prox, 'https': prox})
            req = urllib.request.Request(BASE + path, data=data,
                                         headers={'Content-Type': 'application/json'})
            with urllib.request.build_opener(handler).open(req, timeout=timeout) as r:
                return json.loads(r.read())
        except Exception as e:  # noqa: BLE001 - we deliberately swallow and try once more
            err = e
    return None


def cli(args, timeout=300, cwd=None):
    """Run the kaggle CLI. One direct attempt, one proxy attempt. Returns CompletedProcess or None."""
    last = None
    for prox in (None, PROXY):
        env = dict(os.environ)
        # 清掉所有代理变量（大小写都要清，ALL_PROXY 也要）：
        # 本机 127.0.0.1:7890 的代理经常不在，而 kaggle.com 直连是通的。
        # 只清 HTTP_PROXY/HTTPS_PROXY 会让 requests 走 ALL_PROXY -> ProxyError。
        for k in list(env):
            if k.upper() in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
                env.pop(k, None)
        env['NO_PROXY'] = '*'
        env['no_proxy'] = '*'
        env['PYTHONIOENCODING'] = 'utf-8'
        if prox:
            env['HTTP_PROXY'] = env['HTTPS_PROXY'] = prox
        try:
            r = subprocess.run([KAGGLE_BIN] + args, capture_output=True, text=True,
                               encoding='utf-8', errors='replace', env=env,
                               timeout=timeout, cwd=cwd)
            r.stdout = _clean(r.stdout)
            if r.returncode == 0:
                return r
            last = r
        except Exception as e:  # noqa: BLE001
            last = e
    return last if hasattr(last, 'returncode') else None


# ---------------------------------------------------------------- competitions

def competition(slug):
    """Resolve a competition slug (or full name) to its metadata dict."""
    j = api('competitions.CompetitionService/GetCompetition', {'competitionName': slug})
    if j and j.get('id'):
        return j
    j = api('competitions.CompetitionService/ListCompetitions',
            {'search': slug, 'pageSize': 10, 'page': 1})
    comps = (j or {}).get('competitions') or []
    if not comps:
        return None
    for c in comps:
        if (c.get('competitionName') or '').lower() == slug.lower():
            return c
    return comps[0]


def leaderboard(slug, cache_dir=None):
    """Download the public leaderboard and parse it.

    The CLI writes `<slug>.zip`; despite the extension it is a real zip that
    contains one CSV. Returns rows in the platform's own `Rank` order, each with
    numeric `score` and `rank`, plus the module-level direction in `direction`.

    NEVER re-sort by score to derive a rank: the platform's `Rank` column is the
    only authority, and the metric direction is per-competition. On
    2026-11-10 squares-in-squares ("Lower is better") got sorted descending and
    our rank read 1608 instead of 267.
    """
    tmp = tempfile.mkdtemp(prefix='lb-')
    r = cli(['competitions', 'leaderboard', '-c', slug, '--download', '-p', tmp])
    if not hasattr(r, 'stdout'):
        return []
    zips = [f for f in os.listdir(tmp) if f.endswith('.zip')]
    if not zips:
        return []
    rows = []
    with zipfile.ZipFile(os.path.join(tmp, zips[0])) as z:
        name = z.namelist()[0]
        raw = io.TextIOWrapper(z.open(name), encoding='utf-8-sig')
        for row in csv.DictReader(raw):
            try:
                row['score'] = float(row.get('Score') or '')
            except ValueError:
                continue
            try:
                row['rank'] = int(float(row.get('Rank') or 0))
            except ValueError:
                row['rank'] = 0
            if row['rank'] <= 0:
                # Kaggle appends benchmark rows (TeamName = a filename) with Rank 0.
                # They are not teams: keeping them puts a 0.042 "submission.parquet"
                # at the top of the board.
                continue
            rows.append(row)
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
        out = os.path.join(cache_dir, 'leaderboard.csv')
        with io.open(out, 'w', encoding='utf-8', newline='') as f:
            w = csv.writer(f)
            w.writerow(['rank', 'team', 'score', 'last_submission', 'submissions'])
            for row in rows:
                w.writerow([row['rank'], row.get('TeamName'), row['score'],
                            row.get('LastSubmissionDate'), row.get('SubmissionCount')])
    return rows


def direction_of(rows):
    """'lower' or 'higher', inferred from the platform's own Rank order.

    Rank 1 having the smaller score means lower is better. Cheap, needs no
    metadata field, and cannot drift from what the leaderboard actually shows.
    """
    if len(rows) < 2:
        return 'higher'
    a = [r for r in rows if r.get('rank') == 1]
    last = max(rows, key=lambda r: r.get('rank') or 0)
    if a and a[0]['score'] < last['score']:
        return 'lower'
    return 'higher'


def better(a, b, direction='higher'):
    """Is score `a` better than `b`?"""
    if a is None:
        return False
    if b is None:
        return True
    return a < b if direction == 'lower' else a > b


def distribution(rows, cuts=(0.60, 0.65, 0.66, 0.67, 0.68, 0.69, 0.70, 0.72),
                 direction='higher'):
    """How many teams sit at or above each score. Rank is a function of this, not the reverse."""
    scores = [r['score'] for r in rows]
    top = [r['score'] for r in sorted(rows, key=lambda r: r.get('rank') or 0)[:5]]
    if direction == 'lower':
        return {'n': len(scores), 'top': top, 'direction': 'lower',
                'cuts': [(c, sum(1 for s in scores if s <= c + 1e-9)) for c in cuts]}
    return {'n': len(scores), 'top': top, 'direction': 'higher',
            'cuts': [(c, sum(1 for s in scores if s >= c - 1e-9)) for c in cuts]}


# -------------------------------------------------------------------- kernels

def kernels(cid, pages=6, sort='SCORE_DESCENDING'):
    out = []
    for page in range(1, pages + 1):
        j = api('kernels.KernelsService/ListKernels',
                {'kernelFilterCriteria': {'listRequest': {
                    'competitionId': cid, 'sortBy': sort,
                    'pageSize': 100, 'page': page}}})
        ks = (j or {}).get('kernels') or []
        out += ks
        if len(ks) < 100:
            break
    return out


def find_kernel(ref, cid, max_pages=12):
    """owner/slug -> {'id', 'score', 'slug'} by bounded exact-match scan.

    `search` / `userName` filters do not work on ListKernels, so this is the
    only non-guessing route. Bounded: never more than max_pages requests.

    私有 kernel 不在比赛的公开列表里（ListKernels 只返回 public），
    所以扫完没找到时再查一次自己的 kernel 列表。
    """
    want = ref.split('/')[-1].lower()
    for page in range(1, max_pages + 1):
        j = api('kernels.KernelsService/ListKernels',
                {'kernelFilterCriteria': {'listRequest': {
                    'competitionId': cid, 'sortBy': 'SCORE_DESCENDING',
                    'pageSize': 100, 'page': page}}})
        ks = (j or {}).get('kernels') or []
        for k in ks:
            if (k.get('currentUrlSlug') or '').lower() == want:
                return {'id': k.get('id'), 'score': k.get('bestPublicScore'),
                        'slug': k.get('currentUrlSlug'),
                        'owner': (k.get('author') or {}).get('userName')}
        if len(ks) < 100:
            break
    return _find_own_kernel(want)


def _find_own_kernel(want):
    """在「我自己的 kernel」里按 slug 精确匹配（私有 kernel 只能这样找到）。"""
    r = cli(['kernels', 'list', '--mine', '--page-size', '200', '--format', 'json'])
    if not hasattr(r, 'stdout'):
        return None
    try:
        items = json.loads(r.stdout)
    except ValueError:
        return None
    for it in items:
        ref = (it.get('ref') or '')
        if ref.split('/')[-1].lower() == want:
            return {'id': it.get('id'), 'score': it.get('bestPublicScore'),
                    'slug': ref.split('/')[-1],
                    'owner': ref.split('/')[0]}
    return None


def versions(kernel_id):
    j = api('kernels.KernelsService/ListKernelVersions', {'kernelId': kernel_id})
    out = []
    for it in (j or {}).get('items') or []:
        v = it.get('version') or {}
        r = it.get('run') or {}
        out.append({'version': v.get('versionNumber') or 0,
                    'status': r.get('status'),
                    'date': str(r.get('dateCreated'))[:19]})
    out.sort(key=lambda x: -x['version'])
    return out


def latest_complete(kernel_id):
    for v in versions(kernel_id):
        if v['status'] == 'COMPLETE':
            return v['version']
    return None


# ------------------------------------------------------------------ community

def topics(fid, pages=2, sort='TOP'):
    out, seen = [], set()
    for page in range(1, pages + 1):
        j = api('discussions.DiscussionsService/GetTopicListByForumId',
                {'forumId': fid, 'page': page, 'pageSize': 20, 'sortBy': sort})
        ts = (j or {}).get('topics') or []
        for t in ts:
            if t.get('id') in seen:
                continue
            seen.add(t.get('id'))
            out.append(t)
        if len(ts) < 20:
            break
    return out


def submissions(slug):
    r = cli(['competitions', 'submissions', '-c', slug, '--csv'])
    if not hasattr(r, 'stdout'):
        return []
    return [x for x in csv.DictReader(io.StringIO(r.stdout)) if x.get('ref')]


def used_today(rows):
    today = time.strftime('%Y-%m-%d')
    return sum(1 for x in rows if (x.get('date') or '').startswith(today))

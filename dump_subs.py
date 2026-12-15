"""导出比赛的全部提交历史（public/private 分数）到 CSV。

用途：比赛结束后复盘、以及截止前手动挑选最终提交用 —— Kaggle 的"自动选择"
按 public 分挑最好的两次提交，但 private 分才决定最终名次。

为什么不用 `kaggle competitions submissions`：
  * 它只打一页（默认 50 条），且 CLI 不输出 next_page_token，没法翻页；
  * 这里直接调它底层用的同一个接口 competitions.CompetitionApiService/ListSubmissions
    （https://api.kaggle.com/v1），用 nextPageToken 翻到底。

用法:
  python dump_subs.py <slug> <out.csv>          # 单场
  python dump_subs.py --all                     # 全部在跟的比赛 -> submissions_<key>.csv
"""
import csv
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import kapi  # noqa: E402

BASE = 'https://api.kaggle.com/v1/'
ENDPOINT = 'competitions.CompetitionApiService/ListSubmissions'
FIELDS = ['ref', 'fileName', 'date', 'description', 'status', 'publicScore', 'privateScore']

COMPETITIONS = [
    ('casmi', 'enveda-CASMI26-molecule-id-mass-spectra'),
    ('santa', 'santa-2026'),
    ('sis', 'squares-in-squares'),
    ('vqcc', 'google-verifiable-quantum-circuit-compilation'),
    ('ntl', 'name-that-llm'),
]


def _get(d, *names):
    for n in names:
        if n in d and d[n] is not None:
            return d[n]
    return ''


def to_row(s):
    return {
        'ref': _get(s, 'ref'),
        'fileName': _get(s, 'fileName', 'file_name'),
        'date': _get(s, 'date'),
        'description': _get(s, 'description'),
        'status': _get(s, 'status'),
        'publicScore': _get(s, 'publicScore', 'public_score'),
        'privateScore': _get(s, 'privateScore', 'private_score'),
    }


def list_all_api(slug, page_size=200):
    import requests
    token = os.environ.get('KAGGLE_API_TOKEN', '')
    headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    out, page_token = [], ''
    for i in range(50):
        body = {'competitionName': slug, 'pageSize': page_size}
        if page_token:
            body['pageToken'] = page_token
        r = requests.post(BASE + ENDPOINT, json=body, headers=headers, timeout=120)
        r.raise_for_status()
        j = r.json()
        subs = j.get('submissions') or []
        out.extend(subs)
        page_token = j.get('nextPageToken') or ''
        print('dump_subs[%s]: page %d -> %d rows (next=%s)' % (slug, i + 1, len(subs), bool(page_token)))
        if not page_token or not subs:
            break
    return [to_row(s) for s in out]


def list_all_cli(slug):
    """兜底：老办法，只拿得到第一页。"""
    r = kapi.cli(['competitions', 'submissions', '-c', slug, '--csv'], timeout=300)
    if not hasattr(r, 'stdout') or not r.stdout:
        return []
    lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
    if not lines:
        return []
    return list(csv.DictReader(lines))


def dump_one(slug, out):
    rows = []
    try:
        rows = list_all_api(slug)
    except Exception as e:  # noqa: BLE001
        print('dump_subs: api failed (%s: %s), fallback to CLI' % (type(e).__name__, str(e)[:120]))
    if not rows:
        rows = list_all_cli(slug)
    if not rows:
        print('dump_subs: empty for', slug)
        return 0
    uniq = {}
    for r in rows:
        uniq[str(r.get('ref'))] = r
    with open(out, 'w', encoding='utf-8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction='ignore')
        w.writeheader()
        for r in uniq.values():
            w.writerow(r)
    print('dump_subs: %s -> %s (%d rows)' % (slug, out, len(uniq)))
    return len(uniq)


def main():
    if len(sys.argv) < 2:
        print('usage: dump_subs.py <slug> <out.csv> | --all')
        return
    if sys.argv[1] == '--all':
        for key, slug in COMPETITIONS:
            out = os.path.join(HERE, 'submissions_%s.csv' % key)
            try:
                dump_one(slug, out)
            except Exception as e:  # noqa: BLE001
                print('dump_subs: %s failed: %s' % (key, e))
            if key == 'casmi':
                # 兼容旧文件名
                try:
                    if os.path.exists(out):
                        import shutil
                        shutil.copyfile(out, os.path.join(HERE, 'casmi_submissions.csv'))
                except Exception:  # noqa: BLE001
                    pass
        return
    if len(sys.argv) < 3:
        print('usage: dump_subs.py <slug> <out.csv> | --all')
        return
    dump_one(sys.argv[1], sys.argv[2])


if __name__ == '__main__':
    main()

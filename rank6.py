"""六场排名速查（快版）。

为什么快：
  * 六场比赛**并发**拉榜（原来一场接一场，总耗时是累加的）
  * 每场只下载 leaderboard 的 zip 并解析，不碰 kernel 列表
  * 结果缓存到临时目录，`--cache N` 秒内直接复用

用法：
  python rank6.py               # 表格
  python rank6.py --json        # 机器可读
  python rank6.py --cache 120   # 120 秒内复用上次结果
"""
import argparse
import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

for _k in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
    os.environ[_k] = ''
os.environ['NO_PROXY'] = '*'
os.environ['PYTHONIOENCODING'] = 'utf-8'

HERE = os.path.dirname(os.path.abspath(__file__))
_VENV_KG = os.path.join(os.path.expanduser('~'), '.venvs', 'kaggle', 'Scripts', 'kaggle.exe')
KG = os.environ.get('KAGGLE_BIN') or (_VENV_KG if os.path.exists(_VENV_KG) else 'kaggle')
TEAM = 'dan mx'
CACHE = os.path.join(tempfile.gettempdir(), 'kaggle_rank6.json')

COMPS = [
    ('NTL', 'name-that-llm', False),
    ('CASMI', 'enveda-CASMI26-molecule-id-mass-spectra', False),
    ('VQCC', 'google-verifiable-quantum-circuit-compilation', False),
    ('S6E11', 'playground-series-s6e11', False),
    ('Santa', 'santa-2026', True),
    ('SIS', 'squares-in-squares', True),
]


def fetch(name, slug, lower, timeout=300):
    """下载一场的榜单，返回 (ours, rank, teams, rows)。"""
    td = tempfile.mkdtemp(prefix='lb6-')
    try:
        subprocess.run([KG, 'competitions', 'leaderboard', '-c', slug,
                        '--download', '-p', td],
                       capture_output=True, timeout=timeout,
                       env={**os.environ, 'NO_PROXY': '*'})
    except Exception as e:  # noqa: BLE001
        return {'name': name, 'slug': slug, 'lower': lower, 'error': type(e).__name__}
    zips = [f for f in os.listdir(td) if f.endswith('.zip')]
    if not zips:
        return {'name': name, 'slug': slug, 'lower': lower, 'error': 'no zip'}
    rows = []
    with zipfile.ZipFile(os.path.join(td, zips[0])) as z:
        raw = io.TextIOWrapper(z.open(z.namelist()[0]), encoding='utf-8-sig')
        for r in csv.DictReader(raw):
            try:
                score = float(r.get('Score') or '')
                rank = int(float(r.get('Rank') or 0))
            except ValueError:
                continue
            if rank <= 0:
                continue  # benchmark 行（TeamName 是文件名）
            rows.append((rank, (r.get('TeamName') or '').strip(), score))
    if not rows:
        return {'name': name, 'slug': slug, 'lower': lower, 'error': 'empty'}
    rows.sort(key=lambda x: x[0])
    teams = len(rows)
    me = next((x for x in rows if x[1].lower() == TEAM), None)
    if not me:
        return {'name': name, 'slug': slug, 'lower': lower,
                'error': 'team not found', 'teams': teams}
    rank, _, score = me
    t200 = rows[199][2] if teams >= 200 else None
    return {
        'name': name, 'slug': slug, 'lower': lower,
        'score': score, 'rank': rank, 'teams': teams,
        'pct': 100.0 * rank / teams,
        'top200': t200,
        'in200': (score < t200) if (lower and t200 is not None) else (
            score > t200 if t200 is not None else None),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--cache', type=int, default=0, help='秒；>0 时复用缓存')
    a = ap.parse_args()

    if a.cache and os.path.exists(CACHE):
        try:
            data = json.load(open(CACHE, encoding='utf-8'))
            if time.time() - data.get('ts', 0) <= a.cache:
                return emit(data['rows'], a.json, cached=True)
        except Exception:  # noqa: BLE001
            pass

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=6) as ex:
        rows = list(ex.map(lambda c: fetch(*c), COMPS))
    rows.sort(key=lambda r: r.get('pct', 999))
    try:
        json.dump({'ts': time.time(), 'rows': rows},
                  open(CACHE, 'w', encoding='utf-8'), ensure_ascii=False)
    except Exception:  # noqa: BLE001
        pass
    emit(rows, a.json, elapsed=time.time() - t0)


def emit(rows, as_json, elapsed=None, cached=False):
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return
    if elapsed is not None:
        print('# 拉取耗时 %.1fs（6 场并发）' % elapsed)
    elif cached:
        print('# 来自缓存')
    print('%-7s %-16s %-6s %-7s %-8s %-14s %s' %
          ('比赛', '分数', '名次', '队数', '百分位', '前200线', '状态'))
    print('-' * 82)
    for r in rows:
        if r.get('error'):
            print('%-7s  ! %s' % (r['name'], r['error']))
            continue
        st = '[在内]' if r.get('in200') else ('[差一点]' if r.get('in200') is False else '-')
        print('%-7s %-16s %-6d %-7d %-8s %-14s %s' % (
            r['name'], ('%.10g' % r['score']), r['rank'], r['teams'],
            ('%.1f%%' % r['pct']),
            ('%.10g' % r['top200']) if r.get('top200') is not None else '-', st))


if __name__ == '__main__':
    main()

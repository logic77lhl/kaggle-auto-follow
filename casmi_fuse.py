"""CASMI 多内核产出融合：把几个公开 0.532 kernel 的 submission 做 RRF 合并。

为什么：casmi 公开前沿只有 3 个 kernel 到 0.532，我们的分数已经等于它，
"再跟"没有任何增量。但这 3 个 kernel 的模型组合不同、候选排序不同，
把它们各自最优的候选融合起来，有机会在 rank-1 上多命中几个 query ——
而 casmi 的 MRR 对 rank-1 极其敏感（+0.001 就能跨过几十上百名）。

做法：
  1. `kaggle kernels output <owner/slug>` 直接拉公开 kernel 的产出（不用跑 GPU）；
  2. 每个 query 按 1/(k + rank) 做加权融合；
  3. rank-1 默认"共识保护"：两份以上来源都排第一的候选，优先钉在第 1 位；
  4. 截到 25 个候选，写成 submission.csv。

用法：
  python casmi_fuse.py --dry       # 只下载+融合+打印统计，不提交
  python casmi_fuse.py             # 融合并提交（有额度/去重守卫）
  python casmi_fuse.py --sources a/b,c/d
"""
import argparse
import csv
import datetime
import hashlib
import json
import os
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_local = os.path.join(os.path.expanduser('~'), '.config', 'opencode',
                      'skills', 'kaggle', 'scripts', 'live')
if os.path.isdir(_local):
    sys.path.insert(0, _local)

import kapi  # noqa: E402

SLUG = 'enveda-CASMI26-molecule-id-mass-spectra'
LOG = os.path.join(HERE, 'casmi_fuse.log')
STATE = os.path.join(HERE, 'casmi_fuse_state.json')
DEDUPE_MIN = 15
MAX_CAND = 25
RRF_K = 3.0
REPEAT_DAYS = 7        # 融合结果完全一样时，7 天内不重复提交

# 三个 0.532 的公开 kernel（不同作者的融合管线，排序有分歧）
SOURCES = [
    'mizeroluckygall/casmi26-twelve-model-rank-2-25-fusion',
    'banany338/casmi26-0-532-explained-small-experiments',
    'cosmorin/how-to-reach-silver-casmi26-0-532-reproduction',
]


def log(msg):
    line = '[%s] %s' % (datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), msg)
    print(line)
    try:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ io

def find_submission(root):
    """在 kernel 产出目录里找 id,smiles 形态的 CSV，优先 submission.csv。"""
    hits = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if not name.lower().endswith('.csv'):
                continue
            path = os.path.join(dirpath, name)
            try:
                with open(path, encoding='utf-8-sig', newline='') as f:
                    header = [c.strip() for c in next(csv.reader(f), [])]
            except Exception:  # noqa: BLE001
                continue
            if {c.lower() for c in header} >= {'id', 'smiles'}:
                hits.append((0 if name.lower() == 'submission.csv' else 1,
                             os.path.getsize(path), path))
    if not hits:
        return None
    hits.sort()
    return hits[0][2]


def read_submission(path):
    """返回 {id: [smiles, ...]}（顺序即名次）。"""
    out = {}
    with open(path, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        cols = {c.lower(): c for c in (reader.fieldnames or [])}
        if 'id' not in cols or 'smiles' not in cols:
            raise ValueError('bad header %r' % (reader.fieldnames,))
        for row in reader:
            qid = str(row[cols['id']]).strip()
            raw = row[cols['smiles']] or ''
            cands = [s.strip() for s in raw.split(';') if s.strip()]
            if not qid or not cands:
                continue
            out[qid] = cands[:MAX_CAND]
    return out


def fuse(subs, k=RRF_K, pin_top1=True):
    """加权 RRF 融合。subs: {name: {id: [smiles]}} -> {id: [smiles]}。"""
    ids = sorted(set().union(*[set(s) for s in subs.values()])) if subs else []
    merged = {}
    changed_top1 = 0
    pinned = 0
    for qid in ids:
        lists = [(name, subs[name][qid]) for name in subs if qid in subs[name]]
        score = {}
        firsts = {}
        for name, cands in lists:
            for rank, smi in enumerate(cands, start=1):
                score[smi] = score.get(smi, 0.0) + 1.0 / (k + rank)
            if cands:
                firsts[cands[0]] = firsts.get(cands[0], 0) + 1
        order = sorted(score, key=lambda s: (-score[s], s))
        if pin_top1 and firsts:
            top_smi = max(firsts, key=lambda s: firsts[s])
            if firsts[top_smi] >= 2 and order and order[0] != top_smi:
                order.remove(top_smi)
                order.insert(0, top_smi)
                pinned += 1
        if len(lists) > 1 and lists[0][1] and order and order[0] != lists[0][1][0]:
            changed_top1 += 1
        merged[qid] = order[:MAX_CAND]
    return merged, {'ids': len(ids), 'pinned': pinned, 'top1_changed_vs_first': changed_top1}


def write_submission(merged, path):
    with open(path, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        w.writerow(['id', 'smiles'])
        for qid in sorted(merged):
            cands = merged[qid][:MAX_CAND]
            assert cands and len(set(cands)) == len(cands), qid
            w.writerow([qid, ';'.join(cands)])
    return os.path.getsize(path)


# ------------------------------------------------------------------ kaggle

def download_output(ref, workdir):
    d = os.path.join(workdir, ref.replace('/', '__'))
    os.makedirs(d, exist_ok=True)
    r = kapi.cli(['kernels', 'output', ref, '-p', d], timeout=1200)
    if not hasattr(r, 'stdout') or getattr(r, 'returncode', 1) != 0:
        detail = ((getattr(r, 'stderr', '') or '') + (getattr(r, 'stdout', '') or '')).strip()
        log('  下载产出失败 %s: %s' % (ref, detail[-160:] or 'no output'))
        return None
    return find_submission(d)


def minutes_since_last_submission(slug):
    best = None
    for x in (kapi.submissions(slug) or []):
        try:
            dt = datetime.datetime.strptime((x.get('date') or '')[:19], '%Y-%m-%d %H:%M:%S')
        except Exception:  # noqa: BLE001
            continue
        if best is None or dt > best:
            best = dt
    if best is None:
        return None
    return (datetime.datetime.utcnow() - best).total_seconds() / 60.0


def our_best(slug):
    rows = kapi.leaderboard(slug) or []
    me = next((x for x in rows if (x.get('TeamName') or '').strip().lower() == 'dan mx'), None)
    return (float(me.get('Score')), int(me.get('Rank')), len(rows)) if me else (None, None, len(rows))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--sources', help='逗号分隔的 owner/slug 列表')
    ap.add_argument('--pin-top1', action='store_true', default=True)
    ap.add_argument('--no-pin-top1', dest='pin_top1', action='store_false')
    ap.add_argument('--min-gap', type=int, default=60,
                    help='距离上次 casmi 提交不足这么多分钟就跳过（默认 360 = 6 小时）')
    a = ap.parse_args()

    sources = [s.strip() for s in a.sources.split(',')] if a.sources else list(SOURCES)

    ours, rank, teams = our_best(SLUG)
    log('=== casmi 融合开始 === 我们 %s rank %s/%s' % (ours, rank, teams))
    if not a.dry:
        gap = minutes_since_last_submission(SLUG)
        if gap is not None and gap < max(DEDUPE_MIN, a.min_gap):
            log('%.0f 分钟前刚交过（<%d），跳过' % (gap, max(DEDUPE_MIN, a.min_gap)))
            return

    subs = {}
    with tempfile.TemporaryDirectory(prefix='casmi-fuse-') as tmp:
        for ref in sources:
            path = download_output(ref, tmp)
            if not path:
                continue
            try:
                data = read_submission(path)
            except Exception as e:  # noqa: BLE001
                log('  解析失败 %s: %s' % (ref, e))
                continue
            subs[ref] = data
            log('  %-58s %d 条' % (ref, len(data)))

    if len(subs) < 2:
        log('可用的来源不足 2 个（%d），放弃' % len(subs))
        return

    merged, stats = fuse(subs, pin_top1=a.pin_top1)
    log('融合完成：%d 个 query，共识钉住 %d 个 rank-1，相对第一个来源改了 %d 个 rank-1'
        % (stats['ids'], stats['pinned'], stats['top1_changed_vs_first']))

    out = os.path.join(HERE, 'submission_casmi_fused.csv')
    size = write_submission(merged, out)
    log('已写出 %s (%.2f MB)' % (out, size / 1024 / 1024))

    digest = hashlib.sha256(open(out, 'rb').read()).hexdigest()
    state = {}
    try:
        with open(STATE, encoding='utf-8') as f:
            state = json.load(f)
    except Exception:  # noqa: BLE001
        state = {}

    if not a.dry and state.get('hash') == digest and state.get('submitted_at'):
        try:
            age_d = (datetime.datetime.utcnow()
                     - datetime.datetime.strptime(state['submitted_at'], '%Y-%m-%dT%H:%M:%SZ')).total_seconds() / 86400.0
        except Exception:  # noqa: BLE001
            age_d = 999
        if age_d < REPEAT_DAYS:
            log('与 %.1f 天前提交的融合结果完全相同（sha256 %s），跳过' % (age_d, digest[:12]))
            return

    if a.dry:
        log('--dry：不提交（sha256 %s）' % digest[:12])
        return

    r = kapi.cli(['competitions', 'submit', '-c', SLUG, '-f', out,
                  '-m', 'casmi rrf fusion of %d public kernels' % len(subs)], timeout=600)
    blob = ((getattr(r, 'stdout', '') or '') + (getattr(r, 'stderr', '') or '')).strip()
    ok = hasattr(r, 'stdout') and ('Submission ref' in blob or 'successfully' in blob.lower())
    log('提交%s: %s' % ('成功' if ok else '失败', blob.splitlines()[-1][:160] if blob else '无输出'))
    if ok:
        state.update({'hash': digest, 'submitted_at': datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'),
                      'sources': list(subs), 'ids': stats['ids'], 'pinned': stats['pinned']})
        try:
            with open(STATE, 'w', encoding='utf-8') as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
        except Exception:  # noqa: BLE001
            pass


if __name__ == '__main__':
    try:
        main()
    except Exception:  # noqa: BLE001
        log('casmi_fuse 异常：%s' % traceback.format_exc()[-400:])

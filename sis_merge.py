"""sis 按 n 组合并：从多个公开 packing 数据集里，对每个 n 取总边长最小的那份，
合成一份完整 submission —— 结果必然不劣于任何一个单独数据集。

做法：
  1. 下载 frontiers_sis.json 里登记的数据集（+自动从公开 kernel 发现新的）；
  2. 每份找 id,n,square_id,x,y,angle 形态的 submission CSV；
  3. 按 n 分组，用官方 metric 测每组的边长 L，取 L 最小的一组；
  4. 用官方 metric 复算合并后的总分并落决策记录。

用法:
  python sis_merge.py --dry        # 下载+合并+本地评分，不提交
  python sis_merge.py              # 提交（若合并分 < 我们当前最好）
"""
import argparse
import csv
import datetime
import io
import json
import math
import multiprocessing
import os
import sys
import tempfile
import time
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import kapi  # noqa: E402
from kapi import cli as kcli  # noqa: E402
import freeze  # noqa: E402

SLUG = 'squares-in-squares'
CFG = os.path.join(HERE, 'frontiers_sis.json')
FIELDS = ['id', 'n', 'square_id', 'x', 'y', 'angle']


def log(msg):
    line = '[%s] %s' % (datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), msg)
    print(line)
    try:
        with open(os.path.join(HERE, 'follow_log.txt'), 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:  # noqa: BLE001
        pass


def find_sub_csv(root):
    hits = []
    for dp, _dn, fns in os.walk(root):
        for fn in fns:
            if not fn.lower().endswith('.csv'):
                continue
            p = os.path.join(dp, fn)
            try:
                with open(p, encoding='utf-8-sig', newline='') as f:
                    hdr = set(c.strip().lower() for c in next(csv.reader(f), []))
            except Exception:  # noqa: BLE001
                continue
            if {'n', 'square_id', 'x', 'y', 'angle'} <= hdr:
                hits.append((0 if fn.lower().startswith('submission') else 1,
                             os.path.getsize(p), p))
    if not hits:
        return None
    hits.sort()
    return hits[0][2]


def load_n(path):
    """返回 {n: [(id, square_id, x, y, angle), ...]}。"""
    out = defaultdict(list)
    with open(path, encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            try:
                n = int(r['n'])
                if 1 <= n <= 1000:
                    out[n].append((r.get('id', ''), r['square_id'], r['x'], r['y'], r['angle']))
            except Exception:  # noqa: BLE001
                continue
    return dict(out)


def _mp_side(rows):
    """用 mpmath 高精度算这组方块的边界边长 L；失败返回 None。"""
    import math
    try:
        import mpmath
    except ImportError:
        return None
    old = mpmath.mp.dps
    try:
        mpmath.mp.dps = 60
        xs, ys = [], []
        for _sid, x, y, ang in [(r[1], r[2], r[3], r[4]) for r in rows]:
            cx, cy, a = mpmath.mpf(x), mpmath.mpf(y), mpmath.mpf(ang)
            c, s = mpmath.cos(a), mpmath.sin(a)
            h = mpmath.mpf(1) / 2
            for dx, dy in ((h*c-h*s, h*s+h*c), (-h*c-h*s, -h*s+h*c),
                           (-h*c+h*s, -h*s-h*c), (h*c+h*s, h*s-h*c)):
                xs.append(cx + dx); ys.append(cy + dy)
        return float(max(max(xs) - min(xs), max(ys) - min(ys)))
    except Exception:  # noqa: BLE001
        return None
    finally:
        mpmath.mp.dps = old


def _corners(cx, cy, ang):
    c, s = math.cos(ang), math.sin(ang)
    h = 0.5
    return [(cx + h*c - h*s, cy + h*s + h*c),
            (cx - h*c - h*s, cy - h*s + h*c),
            (cx - h*c + h*s, cy - h*s - h*c),
            (cx + h*c + h*s, cy + h*s - h*c)]


def _separated(c1, c2, angles, tol=-1e-9):
    """SAT：返回两个方块是否确定性分离（无重叠）。"""
    ax = []
    for a in angles[:2]:
        ax += [(math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))]
    # 用两条边的方向做轴
    axes = []
    for cor in (c1, c2):
        for k in range(4):
            x1, y1 = cor[k]; x2, y2 = cor[(k + 1) % 4]
            dx, dy = x2 - x1, y2 - y1
            L = math.hypot(dx, dy)
            if L > 1e-12:
                axes.append((dx / L, dy / L))
    for axx, axy in axes:
        p1 = [axx*x + axy*y for x, y in c1]
        p2 = [axx*x + axy*y for x, y in c2]
        # tol 取正：让"恰好接触"（间距 ~0）算作分离，与官方 AABB pad 一致
        if min(p1) - max(p2) > tol or min(p2) - max(p1) > tol:
            return True
    return False


def _overlaps(rows):
    """粗检：任意两方块是否重叠（AABB 快筛 + SAT）。有重叠 -> True。"""
    boxes = []
    for r in rows:
        try:
            cx, cy, a = float(r[2]), float(r[3]), float(r[4]) % (2*math.pi)
        except Exception:  # noqa: BLE001
            return True
        cor = _corners(cx, cy, a)
        xs = [p[0] for p in cor]; ys = [p[1] for p in cor]
        boxes.append((min(xs)-1e-7, max(xs)+1e-7, min(ys)-1e-7, max(ys)+1e-7, cor, a))
    boxes.sort(key=lambda b: b[0])
    for i in range(len(boxes)):
        x0i, x1i, y0i, y1i, ci, ai = boxes[i]
        for j in range(i+1, len(boxes)):
            x0j, x1j, y0j, y1j, cj, aj = boxes[j]
            if x0j > x1i:
                break
            if y1j < y0i or y1i < y0j:
                continue
            if not _separated(ci, cj, (ai, aj)):
                return True
    return False


def metric_of(n, rows, official=None):
    """score(n) = L/sqrt(n) - 1（越低越好）。

    直接用官方 sis_metric.evaluate_single_puzzle 判定（含 mpmath 区间算术的重叠检测，
    与评分完全一致），不再自写近似版 —— 自写 SAT 会把合法接触误判为重叠，
    导致所有 n 回退到网格上限（实测 28.9377 = trivial grid，没有任何增益）。
    """
    import math
    if official is None:
        try:
            import sis_metric as official
        except Exception as e:  # noqa: BLE001
            # 不能静默回退到网格分：否则所有 n 都是 28.937670，还会把一个列错位的文件提交上去
            raise RuntimeError('sis_metric import failed: %r' % (e,))
    # rows: [(id, square_id, x, y, angle)]
    dict_rows = [{'square_id': r[1], 'x': r[2], 'y': r[3], 'angle': r[4]} for r in rows]
    _n, puzzle_score, L_text, _reason = official.evaluate_single_puzzle(n, dict_rows)
    L = None
    if L_text is not None:
        try:
            L = float(L_text)
        except Exception:  # noqa: BLE001
            pass
    return puzzle_score, L


def fast_metric_of(n, rows):
    """快速用 double 精度算 L/sqrt(n)-1（与官方公式同形；不做 mpmath 区间验证）。

    官方 evaluate_single_puzzle 对 1000 题逐题跑 mpmath 要 ~13 分钟/份，
    这里每轮要比较 10-30 份公开 packing，不能每题都跑官方验证：
    先用快速公式选每 n 最优，最终由 Kaggle 官方 metric 复核。
    """
    xs = []
    ys = []
    for r in rows:
        cx, cy, a = float(r[2]), float(r[3]), float(r[4])
        c, s = math.cos(a) * 0.5, math.sin(a) * 0.5
        xs.extend((cx + c - s, cx - c - s, cx + c + s, cx - c + s))
        ys.extend((cy + s + c, cy - s + c, cy + s - c, cy - s - c))
    L = max(max(xs) - min(xs), max(ys) - min(ys))
    return max(0.0, L / math.sqrt(n) - 1.0)


def _verify_worker(args):
    n, rows = args
    try:
        import sis_metric
        dict_rows = [{'square_id': r[1], 'x': r[2], 'y': r[3], 'angle': r[4]} for r in rows]
        _n, sc, _L, reason = sis_metric.evaluate_single_puzzle(n, dict_rows)
        return n, sc, reason
    except Exception as e:  # noqa: BLE001
        return n, None, repr(e)


def _official_verify_all(by_n):
    """对选中的 1000 个 packing 跑官方 mpmath metric（多进程）。"""
    items = [(n, by_n[n][1]) for n in range(1, 1001)]
    cores = min(4, os.cpu_count() or 2)
    try:
        ctx = multiprocessing.get_context('fork')
        with ctx.Pool(processes=cores) as pool:
            res = pool.map(_verify_worker, items, chunksize=8)
    except Exception:  # noqa: BLE001
        res = [_verify_worker(x) for x in items]
    scores = {}
    bad = []
    for n, sc, reason in res:
        if sc is None or reason != 'ok':
            bad.append((n, reason))
            scores[n] = None
        else:
            scores[n] = float(sc)
    return scores, bad


def _grid_rows(n):
    k = math.ceil(math.sqrt(n))
    rows = []
    idx = 0
    for r in range(k):
        for c in range(k):
            if idx >= n:
                break
            rows.append((str(idx), str(idx), str(c + 0.5), str(r + 0.5), '0'))
            idx += 1
    return rows


def _grid_score(n):
    return math.ceil(math.sqrt(n)) / math.sqrt(n) - 1.0


def discover(cfg):
    """自动从该场公开 kernel 挂的数据集里补充。"""
    out = []
    try:
        c = kapi.competition(SLUG) or {}
        cid = c.get('id')
        if not cid:
            return out
        ks = kapi.kernels(cid, pages=4) or []
        ks = [k for k in ks if k.get('bestPublicScore') is not None]
        ks.sort(key=lambda k: k['bestPublicScore'])
        for k in ks[:int(cfg.get('discover_kernels', 20))]:
            for d in (k.get('dataSources') or []):
                u = d.get('dataSourceUrl') or ''
                if u.startswith('/datasets/'):
                    s = u[len('/datasets/'):]
                    if s and s not in out:
                        out.append(s)
    except Exception as e:  # noqa: BLE001
        log('sis_merge: discover failed: %s' % str(e)[:120])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true')
    a = ap.parse_args()
    ok_freeze, why_freeze = freeze.can_submit_slug(SLUG)
    if not ok_freeze and not a.dry:
        log('sis_merge: %s，跳过（最终冻结窗口）' % why_freeze)
        return
    try:
        cfg = json.load(open(CFG, encoding='utf-8'))
    except Exception:  # noqa: BLE001
        cfg = {}
    datasets = list(cfg.get('datasets') or [])
    if cfg.get('discover', True):
        datasets += [d for d in discover(cfg) if d not in datasets]

    by_n = {}
    with tempfile.TemporaryDirectory(prefix='sis-merge-') as tmp:
        for i, ds in enumerate(datasets):
            d = os.path.join(tmp, 'ds%d' % i)
            os.makedirs(d, exist_ok=True)
            r = kcli(['datasets', 'download', '-d', ds, '-p', d, '--unzip'], timeout=1200)
            if not hasattr(r, 'stdout') or getattr(r, 'returncode', 1) != 0:
                continue
            p = find_sub_csv(d)
            if not p:
                continue
            data = load_n(p)
            for n, rows in data.items():
                if len(rows) != n or len({str(r[1]) for r in rows}) != n:
                    continue
                sc = fast_metric_of(n, rows)
                cur = by_n.get(n)
                if cur is None or sc < cur[0]:
                    by_n[n] = (sc, rows, ds)
            log('sis_merge: %-56s groups=%d' % (ds, len(data)))

    missing = [n for n in range(1, 1001) if n not in by_n]
    if missing:
        log('sis_merge: 缺 %d 个 n，放弃（%s...）' % (len(missing), missing[:5]))
        return
    # 诊断：前 10 个 n 的取用分数与来源
    for n in range(1, 11):
        sc, rows, ds = by_n[n]
        print('sis_merge DIAG n=%d score=%.6f rows=%d from=%s' % (n, sc, len(rows), ds))
    # 对选中的 1000 个 packing 跑官方 mpmath 验证（多进程，CPU 2-4 核约 6-10 分钟）
    t0 = time.time()
    official_scores, bad = _official_verify_all(by_n)
    n_fallback = 0
    for n in range(1, 1001):
        if official_scores.get(n) is None:
            by_n[n] = (_grid_score(n), _grid_rows(n), 'fallback-grid')
            n_fallback += 1
        else:
            _sc, rows, ds = by_n[n]
            by_n[n] = (official_scores[n], rows, ds)
    merged_score = sum(by_n[n][0] for n in range(1, 1001))
    grid_total = sum(_grid_score(n) for n in range(1, 1001))
    log('sis_merge: official verify %.1fs  fallback_grid=%d  bad=%d'
        % (time.time() - t0, n_fallback, len(bad)))
    out = os.path.join(HERE, 'submission_sis_merged.csv')
    with open(out, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        idx = 0
        for n in range(1, 1001):
            for row in by_n[n][1]:
                # row = (old_id, square_id, x, y, angle)；列必须是 id,n,square_id,x,y,angle
                w.writerow([idx, n] + list(row[1:]))
                idx += 1

    # 写回后自检：列数 + 每个 n 的行数 == n
    with open(out, encoding='utf-8', newline='') as f:
        rd = csv.reader(f)
        hdr = next(rd)
        counts = defaultdict(int)
        for row in rd:
            if len(row) != len(FIELDS):
                raise RuntimeError('merged submission column mismatch: %d' % len(row))
            counts[int(row[1])] += 1
    if hdr != FIELDS or any(counts.get(n) != n for n in range(1, 1001)):
        raise RuntimeError('merged submission self-check failed')

    decision = {
        'competition': 'sis',
        'decided_at': datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'),
        'rule': 'per-n best fast-bbox selection, then official mpmath metric verification',
        'merged_score': merged_score,
        'grid_total': grid_total,
        'fallback_grid_puzzles': n_fallback,
        'datasets_used': len(datasets),
        'file': out,
    }
    json.dump(decision, open(os.path.join(HERE, 'sis_merge_result.json'), 'w', encoding='utf-8'),
              ensure_ascii=False, indent=2)
    log('sis_merge: 合并完成 local_score=%.10f  file=%s' % (merged_score, out))

    if a.dry:
        log('sis_merge: --dry 不提交')
        return
    if not (merged_score < grid_total - 1e-9):
        log('sis_merge: merged_score %.6f 等于网格上限 %.6f（本地判定全部无效），放弃提交'
            % (merged_score, grid_total))
        return
    best = None
    for _ in range(3):
        lb = kapi.leaderboard(SLUG) or []
        me = next((x for x in lb if (x.get('TeamName') or '').strip().lower() == 'dan mx'), None)
        if me:
            try:
                best = float(me.get('Score'))
                break
            except Exception:  # noqa: BLE001
                pass
        time.sleep(2)
    if best is None:
        log('sis_merge: 读不到我方最佳分，跳过提交（不盲提交）')
        return
    if not (merged_score < best - 1e-6):
        log('sis_merge: merged %.10f 不优于我方最佳 %.10f，跳过提交' % (merged_score, best))
        return
    now = datetime.datetime.utcnow()
    used = 0
    last_dt = None
    for x in (kapi.submissions(SLUG) or []):
        d = x.get('date') or ''
        try:
            dt = datetime.datetime.strptime(d[:19], '%Y-%m-%d %H:%M:%S')
        except Exception:  # noqa: BLE001
            continue
        if dt.date() == now.date():
            used += 1
        if last_dt is None or dt > last_dt:
            last_dt = dt
    if last_dt is not None and (now - last_dt).total_seconds() < 45 * 60:
        log('sis_merge: 最近一次提交在 %.0f 分钟前（<45），本轮跳过提交'
            % ((now - last_dt).total_seconds() / 60.0))
        return
    if used >= 4:
        log('sis_merge: 今日已提交 %d/10（UTC），达到 SIS 软上限 4，跳过提交' % used)
        return
    r = kcli(['competitions', 'submit', '-c', SLUG, '-f', out,
              '-m', 'sis per-n best packing merge (local metric %.6f)' % merged_score], timeout=600)
    blob = ((getattr(r, 'stdout', '') or '') + (getattr(r, 'stderr', '') or '')).strip()
    ok = hasattr(r, 'stdout') and ('Submission ref' in blob or 'successfully' in blob.lower())
    log('sis_merge: 提交%s: %s' % ('成功' if ok else '失败', blob.splitlines()[-1][:160] if blob else ''))


if __name__ == '__main__':
    main()

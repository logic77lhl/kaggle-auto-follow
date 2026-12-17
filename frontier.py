"""前沿数据集直提：跳过 notebook，直接把数据集里的成品转成 submission 提交。

为什么要有这个脚本
------------------
Santa 2026 的公开 kernel 基本都是"导出器"：从某个数据集里读 best_programs.csv，
原样写成 submission.csv，**没有任何优化代码**。分数 = 数据集里所有程序的总步数。

fork 这类 notebook 只会：
  * 跑一次（作者自己每 15 分钟跑一次、不断把更短的程序回写进数据集，累计 100+ 轮）；
  * 读到的往往是 fork 那一刻的数据集版本；
所以分数会永久停在同一个值。实测：两个不同来源、相隔 21 小时，输出都精确等于 127201。

本脚本改成直连数据源：
  1. 下载 frontiers.json 里为该比赛登记的每个 frontier 数据集；
  2. 逐个 puzzle id 取「最短程序」——多数据集合并，结果必然不劣于其中任何一个；
  3. 结构校验 + 本地算出确切总步数（不用真的跑 kernel 就能知道分数）；
  4. 只有严格优于我们榜单最好成绩时才提交。

用法
----
  python frontier.py --dry            # 只下载/合并/报数，不提交
  python frontier.py                  # 真提交（带额度/去重守卫）
  python frontier.py --comp santa     # 只跑某一场
  python frontier.py --probe          # 只打印各场头部 kernel 挂了哪些数据集
"""
import argparse
import csv
import datetime
import io
import json
import os
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_local = os.path.join(os.path.expanduser('~'), '.config', 'opencode',
                      'skills', 'kaggle', 'scripts', 'live')
if os.path.isdir(_local):
    sys.path.insert(0, _local)

import kapi  # noqa: E402
import freeze  # noqa: E402

CFG = os.path.join(HERE, 'frontiers.json')
STATE = os.path.join(HERE, 'frontier_state.json')
LOG = os.path.join(HERE, 'follow_log.txt')
DEDUPE_MIN = 15        # 同一场比赛 15 分钟内不重复提交（本 workflow 最快 3 小时一次，15 分钟足够挡住手工重复）
SAME_TOTAL_HOURS = 6   # 合并结果和上次完全一样时，6 小时内不再浪费一次提交


def log(msg):
    line = '[%s] %s' % (datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), msg)
    print(line)
    try:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:  # noqa: BLE001
        pass


def load_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def save_json(path, data):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- submission io

def find_program_csv(root):
    """在解压出来的数据集目录里找 (id, program) 形态的 CSV。

    优先 best_programs.csv，其次任何表头恰好是 id,program 的文件。
    """
    candidates = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if not name.lower().endswith('.csv'):
                continue
            path = os.path.join(dirpath, name)
            try:
                with open(path, encoding='utf-8-sig', newline='') as f:
                    header = next(csv.reader(f), None)
            except Exception:  # noqa: BLE001
                continue
            if header == ['id', 'program']:
                score = 0 if name.lower() == 'best_programs.csv' else 1
                candidates.append((score, os.path.getsize(path), path))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][2]


OPS = {'+', '-', '*', '/', '%', '^', '<<', '>>', 0, 1, 2, 3}


def describe_csvs(root, limit=4):
    """诊断用：列出目录里 CSV 的名字和表头，便于判断为什么没匹配上。"""
    out = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if not name.lower().endswith(('.csv', '.zip', '.json', '.gz')):
                continue
            path = os.path.join(dirpath, name)
            if name.lower().endswith('.csv'):
                try:
                    with open(path, encoding='utf-8-sig', newline='') as f:
                        header = next(csv.reader(f), None)
                except Exception:  # noqa: BLE001
                    header = '?'
                out.append('%s%s' % (name, header))
            else:
                out.append(name)
            if len(out) >= limit:
                return out
    return out


def read_programs(path):
    """返回 {id: (steps, json_text)}。只做结构校验（不重放 referee）。

    指令形如 ['*', i, j, d]：op 是字符串（也接受 0..3 的数字写法），i/j/d 是寄存器号。
    """
    out = {}
    with open(path, encoding='utf-8-sig', newline='') as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header != ['id', 'program']:
            raise ValueError('unexpected header %r' % (header,))
        for row in reader:
            if len(row) < 2:
                continue
            pid, raw = row[0], row[1]
            if len(raw.encode('utf-8')) > 131072:
                raise ValueError('%s: cell exceeds 128 KiB' % pid)
            prog = json.loads(raw)
            if not isinstance(prog, list) or not prog:
                raise ValueError('%s: program is not a non-empty list' % pid)
            for step in prog:
                if not isinstance(step, list) or len(step) != 4:
                    raise ValueError('%s: bad step %r' % (pid, step))
                op, i, j, d = step
                if not isinstance(op, str) and not isinstance(op, int):
                    raise ValueError('%s: bad op %r' % (pid, op))
                if not all(isinstance(v, int) for v in (i, j, d)):
                    raise ValueError('%s: non-int operand %r' % (pid, step))
            out[str(pid)] = (len(prog), json.dumps(prog, separators=(',', ':')))
    return out


def load_puzzles(slug, workdir, filename='puzzles.csv'):
    """下载并解析比赛的 puzzles.csv（referee 需要 starting_values/targets/value_limit/registers）。

    返回 {id: {...}}；拿不到就返回 None（调用方退化为只做结构校验）。
    """
    os.makedirs(workdir, exist_ok=True)
    r = kapi.cli(['competitions', 'download', '-c', slug, '-f', filename,
                  '-p', workdir, '--unzip'], timeout=600)
    path = os.path.join(workdir, filename)
    if not os.path.exists(path):
        detail = ((getattr(r, 'stderr', '') or '') + (getattr(r, 'stdout', '') or '')).strip()
        log('    拉 %s 失败: %s' % (filename, detail[-160:] or 'no output'))
        return None
    out = {}
    with open(path, encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            try:
                out[str(row['id'])] = {
                    'starting_values': tuple(json.loads(row['starting_values'])),
                    'targets': tuple(json.loads(row['targets'])),
                    'value_limit': int(row['value_limit']),
                    'registers': int(row['registers']),
                }
            except Exception:  # noqa: BLE001
                continue
    return out or None


def replay_program(puzzle, program):
    """按官方 referee 的规则重放一条程序。

    合法返回 None，否则返回原因字符串。规则（与竞赛评测一致）：
      * 指令 [op, i, j, d]，op ∈ + - * /，i/j/d 必须是 [0, registers) 的整数
      * 只能读已赋值的寄存器
      * 除法必须整除且除数非 0
      * 每一步结果必须落在 [1, value_limit]
      * 结束时每个 target 都必须至少被产生过一次
    注意：允许死代码（不会被判无效），所以只做"能不能跑通"的判定。
    """
    if not puzzle:
        return 'no puzzle data'
    starts, targets = puzzle['starting_values'], puzzle['targets']
    cap, nreg = puzzle['value_limit'], puzzle['registers']
    if not isinstance(program, list) or len(program) > 4096:
        return 'bad program length'
    regs = list(starts) + [None] * (nreg - len(starts))
    seen = set(starts)
    for t, ins in enumerate(program):
        if not isinstance(ins, list) or len(ins) != 4:
            return 'step %d malformed' % t
        op, i, j, d = ins
        if any(type(x) is not int or not (0 <= x < nreg) for x in (i, j, d)):
            return 'step %d register out of range' % t
        a, b = regs[i], regs[j]
        if a is None or b is None:
            return 'step %d reads undefined register' % t
        if op == '+':
            v = a + b
        elif op == '-':
            v = a - b
        elif op == '*':
            v = a * b
        elif op == '/':
            if b == 0 or a % b:
                return 'step %d bad division' % t
            v = a // b
        else:
            return 'step %d bad op %r' % (t, op)
        if not 1 <= v <= cap:
            return 'step %d value %d outside [1,%d]' % (t, v, cap)
        regs[d] = v
        seen.add(v)
    missing = [tg for tg in targets if tg not in seen]
    if missing:
        return 'missing %d target(s)' % len(missing)
    return None


def merge_programs(per_dataset, lower=True, puzzles=None):
    """逐个 id 取最短/最长程序；给了 puzzles 就按 referee 规则重放，跳过非法程序。

    返回 (best, contrib, stats)：
      best   = {id: (steps, json_text)}
      contrib= {数据集: 最终赢下的 puzzle 数}
      stats  = {replays, rejected, no_puzzle, ...}
    """
    cand = {}
    for slug, progs in per_dataset.items():
        for pid, (steps, text) in progs.items():
            cand.setdefault(pid, []).append((steps, text, slug))

    best, owner = {}, {}
    stats = {'replays': 0, 'rejected': 0, 'unchecked': 0}
    for pid, items in cand.items():
        items.sort(key=lambda t: (t[0] if lower else -t[0], len(t[1])))
        for steps, text, slug in items:
            if puzzles is not None:
                pz = puzzles.get(pid)
                if pz is None:
                    stats['unchecked'] += 1
                    continue
                stats['replays'] += 1
                err = replay_program(pz, json.loads(text))
                if err is not None:
                    stats['rejected'] += 1
                    continue
            best[pid] = (steps, text)
            owner[pid] = slug
            break

    contrib = {slug: 0 for slug in per_dataset}
    for slug in owner.values():
        contrib[slug] = contrib.get(slug, 0) + 1
    return best, contrib, stats


def write_submission(best, path):
    total = 0
    with open(path, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        w.writerow(['id', 'program'])
        for pid in sorted(best):
            steps, text = best[pid]
            total += steps
            w.writerow([pid, text])
    return total


# --------------------------------------------------------------------- kaggle

def our_best(slug):
    rows = kapi.leaderboard(slug) or []
    if not rows:
        return None, None, 0
    me = next((x for x in rows if (x.get('TeamName') or '').strip().lower() == 'dan mx'), None)
    if me is None:
        return None, None, len(rows)
    return float(me.get('score')), int(me.get('rank')), len(rows)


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


def daily_cap(slug):
    c = kapi.competition(slug) or {}
    return int(c.get('maxDailySubmissions') or 5)


def latest_score(slug, since=None, tries=6, wait=30):
    """提交后回读**这次**提交的真实分数。

    since 传提交前的 UTC 时间字符串（'YYYY-MM-DD HH:MM:SS'）；只有比它新的记录才算数，
    否则会把上一次提交的分数误当成这次的（实测踩过：第一次轮询读到的还是旧记录）。
    CLI 的 --csv 列表里分数列叫 publicScore/privateScore（不同版本还会出现 score），三种都试。
    """
    for i in range(tries):
        subs = kapi.submissions(slug) or []
        rows = []
        for x in subs:
            if 'complete' not in (x.get('status') or '').lower():
                continue
            if since and (x.get('date') or '') < since:
                continue
            rows.append(x)
        if rows:
            newest = max(rows, key=lambda x: x.get('date') or '')
            for key in ('score', 'publicScore', 'privateScore'):
                val = newest.get(key)
                if val in (None, '', '-', 'None'):
                    continue
                try:
                    return float(val), newest.get('date')
                except Exception:  # noqa: BLE001
                    continue
        if i + 1 < tries:
            time.sleep(wait)
    return None, None


# ----------------------------------------------------------------------- main

def parse_size_mb(text):
    """把 Kaggle CLI 的 '1.2 MB' / '300 KB' / '2 GB' 解析成 MB。"""
    t = (text or '').strip().upper().replace(' ', '')
    try:
        if t.endswith('GB'):
            return float(t[:-2]) * 1024
        if t.endswith('MB'):
            return float(t[:-2])
        if t.endswith('KB'):
            return float(t[:-2]) / 1024
        if t.endswith('B'):
            return float(t[:-1]) / 1024 / 1024
    except Exception:  # noqa: BLE001
        return None
    return None


def search_datasets(term, limit=40, max_mb=50, keywords=('santa', 'elf')):
    """用 kaggle datasets list -s 搜索独立数据集（不依赖有没有 kernel 引用它）。

    只保留名字里带关键字的、体积可控的；按最近更新排序，避免老基线挤占名额。
    """
    r = kapi.cli(['datasets', 'list', '-s', term, '--csv', '--page-size', '100',
                  '--sort-by', 'updated'], timeout=180)
    if not hasattr(r, 'stdout') or getattr(r, 'returncode', 1) != 0:
        return []
    out = []
    for row in csv.DictReader(io.StringIO(r.stdout)):
        ref = (row.get('ref') or '').strip()
        if not ref or '/' not in ref:
            continue
        if keywords and not any(k in ref.lower() for k in keywords):
            continue
        mb = parse_size_mb(row.get('size'))
        if mb is not None and mb > max_mb:
            continue
        out.append(ref)
        if len(out) >= limit:
            break
    return out


def discover_datasets(slug, lower, limit_kernels=15, pages=4):
    """扫描该比赛当前公开前沿 kernel 挂的数据集，用于自动跟上新出现的 frontier。

    ListKernels 的 SCORE_DESCENDING 是**数值降序**，与好坏方向无关（越低越好的比赛，
    最好的 kernel 排在最后），所以这里拉全量、在本地按方向重排，再取前 limit_kernels 个。
    只收 /datasets/ 类型的数据源；kernel/code 类型的数据源拉不下来，跳过。
    """
    c = kapi.competition(slug) or {}
    cid = c.get('id')
    if not cid:
        return []
    rows = []
    for k in (kapi.kernels(cid, pages=pages) or []):
        s = k.get('bestPublicScore')
        if s is None:
            continue
        rows.append((float(s), k))
    rows.sort(key=lambda t: t[0], reverse=not lower)
    out, seen = [], set()
    for _s, k in rows[:limit_kernels]:
        for d in (k.get('dataSources') or []):
            u = d.get('dataSourceUrl') or ''
            if not u.startswith('/datasets/'):
                continue
            ds = u[len('/datasets/'):]
            if ds and ds not in seen:
                seen.add(ds)
                out.append(ds)
    return out


def run_comp(key, cfg, dry=False):
    slug = cfg['slug']
    lower = bool(cfg.get('lower', True))
    datasets = list(cfg.get('datasets') or [])

    ours, rank, teams = our_best(slug)
    cap = daily_cap(slug)
    used = len([x for x in (kapi.submissions(slug) or [])
                if (x.get('date') or '').startswith(time.strftime('%Y-%m-%d'))])
    gap = minutes_since_last_submission(slug)
    log('[%s] 我们 %s rank %s/%s 额度 %d/%d 上次提交 %.0f 分钟前'
        % (key, ours, rank, teams, used, cap, gap if gap is not None else -1))

    if cfg.get('discover', True):
        found = []
        try:
            found += discover_datasets(slug, lower,
                                       limit_kernels=int(cfg.get('discover_kernels', 15)))
        except Exception:  # noqa: BLE001
            log('[%s] kernel 数据集扫描失败: %s' % (key, traceback.format_exc()[-160:]))
        for term in (cfg.get('search') or []):
            try:
                hits = search_datasets(term, limit=int(cfg.get('search_limit', 40)))
                log('[%s] 搜索 "%s" 命中 %d 个可用数据集' % (key, term, len(hits)))
                found += hits
            except Exception:  # noqa: BLE001
                log('[%s] 搜索 "%s" 失败: %s' % (key, term, traceback.format_exc()[-160:]))
        added = [d for d in dict.fromkeys(found) if d not in datasets]
        if added:
            log('[%s] 自动发现 %d 个未登记的数据集（已并入本轮）: %s'
                % (key, len(added), ', '.join(added[:6]) + (' ...' if len(added) > 6 else '')))
        datasets = datasets + added

    if not datasets:
        log('[%s] 没配数据集，跳过' % key)
        return

    # 去重守卫移到下载/写候选之后：即使本轮不提交，也要产出候选供本地记分牌挑选。
    # 用 blocked 标记，下载照常进行，最后跳过提交即可。
    blocked = False
    if not dry:
        if used >= cap - 1:
            log('[%s] 今日已提交 %d/%d，留 1 次余量，本轮只产候选不提交' % (key, used, cap))
            blocked = True
        elif gap is not None and gap < DEDUPE_MIN:
            log('[%s] %.0f 分钟前刚交过（<%d），本轮只产候选不提交' % (key, gap, DEDUPE_MIN))
            blocked = True

    per_dataset = {}
    with tempfile.TemporaryDirectory(prefix='frontier-') as tmp:
        for i, ds in enumerate(datasets):
            d = os.path.join(tmp, 'ds%d' % i)
            os.makedirs(d, exist_ok=True)
            r = kapi.cli(['datasets', 'download', '-d', ds, '-p', d, '--unzip'], timeout=1500)
            if not hasattr(r, 'stdout') or getattr(r, 'returncode', 1) != 0:
                detail = ((getattr(r, 'stderr', '') or '') + (getattr(r, 'stdout', '') or '')).strip()
                log('[%s] 下载失败 %s: %s' % (key, ds, detail[-160:] or str(r)[-160:]))
                continue
            path = find_program_csv(d)
            if not path:
                log('[%s] %s 里没有 id,program 形态的 csv，跳过；发现: %s'
                    % (key, ds, describe_csvs(d)))
                continue
            try:
                progs = read_programs(path)
            except Exception as e:  # noqa: BLE001
                log('[%s] %s 解析失败: %s' % (key, ds, e))
                continue
            per_dataset[ds] = progs
            log('[%s] %s: %d 条，合计 %d 步'
                % (key, ds, len(progs), sum(v[0] for v in progs.values())))

    if not per_dataset:
        log('[%s] 一个可用数据集都没有，放弃' % key)
        return

    expect = int(cfg.get('rows') or max(len(p) for p in per_dataset.values()))
    # 搜索会带进一些"练习用/全量"数据集（比如 9.7k 道练习题的），它们的 id 集合和正式赛不同。
    # 只保留与「出现次数最多的、条数正好 = expect」的 id 集合一致的数据集。
    from collections import Counter
    counts = Counter(frozenset(p.keys()) for p in per_dataset.values())
    sized = sorted(((n, s) for s, n in counts.items() if len(s) == expect),
                   key=lambda t: -t[0])
    if not sized:
        log('[%s] 没有 %d 条的数据集，放弃（见到 %d / %d 条）'
            % (key, expect, len(per_dataset), max(len(p) for p in per_dataset.values())))
        return
    canon = sized[0][1]
    canon_set = set(canon)
    kept = {}
    for ds, progs in per_dataset.items():
        if set(progs.keys()) <= canon_set:
            kept[ds] = progs          # 部分数据集（只有几十条）也保留，它们能贡献那部分更短的程序
        else:
            log('[%s] %s 含正式赛之外的 id（%d 条），已排除' % (key, ds, len(progs)))
    per_dataset = kept
    if not per_dataset:
        log('[%s] 排除后没有剩余数据集，放弃' % key)
        return

    puzzles = None
    if cfg.get('validate', True):
        pdir = tempfile.mkdtemp(prefix='frontier-comp-')
        puzzles = load_puzzles(slug, pdir, cfg.get('puzzles_file') or 'puzzles.csv')
        if puzzles is None:
            log('[%s] ⚠️ 拿不到 puzzles.csv，本轮只做结构校验（无法保证程序合法）' % key)
        else:
            log('[%s] referee 规则已载入：%d 道题' % (key, len(puzzles)))

    best, contrib, stats = merge_programs(per_dataset, lower=lower, puzzles=puzzles)
    if puzzles is not None:
        log('[%s] 规则重放：校验 %d 次，剔除非法程序 %d 条'
            % (key, stats['replays'], stats['rejected']))
    if len(best) != expect:
        log('[%s] 合并后 id 数 %d != 期望 %d，放弃' % (key, len(best), expect))
        return
    total = sum(v[0] for v in best.values())
    log('[%s] 合并完成：%d 个数据集，%d 条记录，总计 %d 步'
        % (key, len(per_dataset), len(best), total))
    for ds, n in sorted(contrib.items(), key=lambda kv: -kv[1])[:6]:
        if n:
            log('    %-60s 改善了 %d 个 puzzle' % (ds, n))

    # 总是先写出候选文件 —— 决策器要用本地记分牌对所有候选复算择优，
    # 不能因为"公开分没变好"就提前 return 导致没有候选可挑（casmi 教训：公开分不可信）。
    out = os.path.join(HERE, 'submission_%s.csv' % key)
    write_submission(best, out)
    log('[%s] 已写出候选 %s (%d 步, %.2f MB)'
        % (key, out, total, os.path.getsize(out) / 1024 / 1024))

    better = ours is None or (total < ours if lower else total > ours)
    if not better:
        log('[%s] 合并结果 %d 不比我们的 %s 好，只留候选不提交' % (key, total, ours))
        return

    st = load_json(STATE, {})
    rec = st.setdefault(key, {})
    last_total = rec.get('last_total')
    last_at = rec.get('last_submit_at')
    if last_total == total and last_at:
        age_h = (datetime.datetime.utcnow()
                 - datetime.datetime.strptime(last_at, '%Y-%m-%dT%H:%M:%SZ')).total_seconds() / 3600.0
        if age_h < SAME_TOTAL_HOURS:
            log('[%s] 与 %.1f 小时前提交的结果完全相同（%d 步），先不重复交'
                % (key, age_h, total))
            return

    if dry:
        log('[%s] --dry：不提交（本应提交 %d 步）' % (key, total))
        return

    if blocked:
        log('[%s] 本轮受去重守卫约束，候选已写出但不提交' % key)
        return

    ok_freeze, why_freeze = freeze.can_submit_key(key)
    if not ok_freeze:
        log('[%s] %s，跳过提交（最终冻结窗口）' % (key, why_freeze))
        return

    msg = 'frontier merge %d ds total=%d' % (len(per_dataset), total)
    since = datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
    r = kapi.cli(['competitions', 'submit', '-c', slug, '-f', out, '-m', msg], timeout=600)
    blob = ((getattr(r, 'stdout', '') or '') + (getattr(r, 'stderr', '') or '')).strip()
    ok = hasattr(r, 'stdout') and ('Submission ref' in blob or 'successfully' in blob.lower())
    log('[%s] 提交%s: %s' % (key, '成功' if ok else '失败', blob.splitlines()[-1][:160] if blob else '无输出'))
    if not ok:
        return

    score, when = latest_score(slug, since=since)
    rec.update({'last_total': total,
                'last_submit_at': datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'),
                'datasets': list(per_dataset), 'contrib': contrib})
    if score is None:
        log('[%s] 提交已被接受，但 2.5 分钟内没回读到新分数；下次运行用榜单核对' % key)
    else:
        rec['last_score'] = score
        log('[%s] 本次实测分数 %.6f（%s），提交前我们 %s' % (key, score, when, ours))
        if ours is None or (score < ours if lower else score > ours):
            log('[%s] ✅ 刷新最好成绩：%s → %.6f' % (key, ours, score))
        else:
            log('[%s] ⚠️ 这次没变好（%.6f）：合并没踩到预期，下次换数据集' % (key, score))
    save_json(STATE, st)


def probe():
    """只读：列出每场头部 kernel 挂了哪些数据集，用来判断哪场也能走"数据集直提"。"""
    comps = load_json(os.path.join(HERE, 'competitions.json'), {}).get('competitions', [])
    for c in comps:
        try:
            meta = kapi.competition(c['slug']) or {}
            cid = meta.get('id')
            if not cid:
                log('--- %s --- 取不到 id' % c['key'])
                continue
            ks = kapi.kernels(cid, pages=1)
            scored = [k for k in ks if k.get('bestPublicScore') is not None]
            scored.sort(key=lambda k: k['bestPublicScore'], reverse=not c.get('lower', True))
            print('--- %s --- 前 3 名 kernel 的数据集' % c['key'])
            for k in scored[:3]:
                ds = [d.get('dataSourceUrl') for d in (k.get('dataSources') or [])
                      if '/datasets/' in (d.get('dataSourceUrl') or '')]
                print('    %.6g %s/%s -> %s' % (k.get('bestPublicScore'),
                                                (k.get('author') or {}).get('userName'),
                                                k.get('currentUrlSlug'), ', '.join(ds) or '(无数据集)'))
        except Exception:  # noqa: BLE001
            print('%s probe 失败: %s' % (c['key'], traceback.format_exc()[-200:]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--comp', help='只跑这一场（competitions.json 里的 key）')
    ap.add_argument('--dry', action='store_true', help='只下载合并报数，不提交')
    ap.add_argument('--probe', action='store_true', help='只打印各场的数据集线索')
    a = ap.parse_args()

    if a.probe:
        probe()
        return

    cfg = load_json(CFG, {}).get('competitions', {})
    keys = [a.comp] if a.comp else list(cfg.keys())
    for key in keys:
        if key not in cfg:
            log('未配置：%s' % key)
            continue
        try:
            run_comp(key, cfg[key], dry=a.dry)
        except Exception:  # noqa: BLE001
            log('%s 失败：%s' % (key, traceback.format_exc()[-400:]))


if __name__ == '__main__':
    main()

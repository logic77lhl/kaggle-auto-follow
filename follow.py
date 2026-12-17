"""Kaggle 前沿自动跟随器。

对每场比赛：扫前沿 -> 挑分数比我们好的自包含 kernel -> fork -> 打补丁 ->
push -> 等完成 -> 检查产出文件 -> 提交 -> 记录结果。

四类已知陷阱全部自动处理：
  1. WRITE_SUBMISSION = False   -> 自动改成 True 重推
  2. 断言过严（assert new < old）-> 记录并跳过
  3. 分析型 notebook（不产出文件）-> 输出缺失即记为 FAIL，换下一个候选
  4. 需要联网（kernel 断网）      -> 日志出现 name resolution 即记为 FAIL

用法：
    python follow.py <comp> [--max-try 3] [--dry]
    comp ∈ casmi | s6e11 | ntl | sis | vqcc | santa
"""
import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

# 实时输出：让计划任务/管道里能即时看到进度，而不是等进程结束才刷出
try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:  # noqa: BLE001
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
# 跨平台：Windows 本地用 venv 里的 exe；Linux(GitHub Actions) 用 PATH 里的 kaggle
_VENV_KG = os.path.join(os.path.expanduser('~'), '.venvs', 'kaggle', 'Scripts', 'kaggle.exe')
KG = os.environ.get('KAGGLE_BIN') or (_VENV_KG if os.path.exists(_VENV_KG) else 'kaggle')
USER = 'hailonglv'
STATE = os.path.join(HERE, 'follow_state.json')

ENV = dict(os.environ)
for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
    ENV[k] = ''
ENV['NO_PROXY'] = '*'
ENV['PYTHONIOENCODING'] = 'utf-8'

# 云端自带 kapi.py（同目录）；本地旧路径作为 fallback
_HERE = os.path.dirname(os.path.abspath(__file__))
if os.path.exists(os.path.join(_HERE, 'kapi.py')):
    sys.path.insert(0, _HERE)
else:
    sys.path.insert(0, os.path.join(os.path.expanduser('~'), '.config', 'opencode',
                                    'skills', 'kaggle', 'scripts', 'live'))
import kapi  # noqa: E402
import freeze  # noqa: E402

def _load_comps():
    """从 competitions.json 加载比赛清单（配置驱动：加赛/退赛只改 JSON，不改代码）。"""
    cfg_path = os.path.join(_HERE, 'competitions.json')
    with open(cfg_path, encoding='utf-8') as f:
        data = json.load(f)
    out = {}
    for c in data.get('competitions', []):
        if not c.get('enabled', True):
            continue
        out[c['key']] = dict(
            slug=c['slug'], lower=c['lower'], file=c['file'],
            prefix=c['prefix'], check_output=c.get('check_output', True),
            min_gain=float(c.get('min_gain') or 0.0),
            max_per_day=c.get('max_per_day'),
            freeze_hours=float(c.get('freeze_hours', 48)),
            block_fusion=bool(c.get('block_fusion', False)),
            block_keywords=list(c.get('block_keywords') or []),
            follow_enabled=c.get('follow_enabled', True),
        )
    return out


COMPS = _load_comps()


def run(args, timeout=900):
    """老路径：每次起一个 kaggle CLI 进程（慢，~3-4s/次）。"""
    return subprocess.run([KG] + args, capture_output=True, text=True,
                          encoding='utf-8', errors='replace', env=ENV, timeout=timeout)


# 快慢路径开关：FOLLOW_FAST=0 用老 CLI，=1（默认）用同进程复用的 KaggleApi。
# 两者返回同一类 _Result 对象，下游解析逻辑完全一致，便于公平对比。
FAST = os.environ.get('FOLLOW_FAST', '1') != '0'
KF = None
if FAST:
    import kapi_fast as KF  # noqa: E402


def krun(args, timeout=900):
    """统一入口：按 FAST 开关路由到快路径或老 CLI。args 形如 ['kernels','status',...]。"""
    if not FAST:
        return run(args, timeout=timeout)
    try:
        if args[:2] == ['kernels', 'status']:
            return KF.status_result(args[2])
        if args[:2] == ['kernels', 'pull']:
            # args: ['kernels','pull',ref,'-p',path,'-m']
            ref, path = args[2], args[args.index('-p') + 1]
            return KF.kernels_pull_result(ref, path, metadata=True)
        if args[:2] == ['kernels', 'push']:
            path = args[args.index('-p') + 1]
            return KF.kernels_push(path)
        if args[:2] == ['kernels', 'output']:
            ref, path = args[2], args[args.index('-p') + 1]
            try:
                KF.kernels_output(ref, path)
                return KF._Result(stdout='output ok')
            except Exception as e:  # noqa: BLE001
                return KF._Result(stdout='', stderr=str(e), returncode=1)
        if args[:2] == ['competitions', 'submit']:
            # args: [...,'-c',slug,'-k',owner/slug,'-v','1','-f',fname,'-m',msg]
            slug = args[args.index('-c') + 1]
            kernel = args[args.index('-k') + 1]
            fname = args[args.index('-f') + 1]
            msg = args[args.index('-m') + 1]
            return KF.submit_result(slug, kernel, fname, msg)
    except Exception as e:  # noqa: BLE001 - 快路径异常则回退到 CLI，保证可靠性
        print('    快路径异常(%s)，回退 CLI' % type(e).__name__)
        return run(args, timeout=timeout)
    return run(args, timeout=timeout)  # 未识别的命令走老路径


def load_state():
    if os.path.exists(STATE):
        return json.load(open(STATE, encoding='utf-8'))
    return {}


def save_state(s):
    json.dump(s, open(STATE, 'w', encoding='utf-8'), indent=1)


def _retry(fn, tries=3, base_delay=3):
    """网络抖动重试。失败返回 None，绝不让单场把整轮拖崩。"""
    last = None
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(base_delay * (i + 1))
    print('    [网络] 重试 %d 次仍失败: %s' % (tries, last))
    return None


def _competition(slug):
    """取比赛元数据；网络失败返回 None（调用方必须处理）。"""
    c = _retry(lambda: kapi.competition(slug))
    if not c or not c.get('id'):
        return None
    return c


def our_best(slug):
    rows = _retry(lambda: kapi.leaderboard(slug))
    if not rows:
        return (None, None, 0)
    me = next((x for x in rows if (x.get('TeamName') or '').strip().lower() == 'dan mx'), None)
    return (float(me.get('Score')), int(me.get('Rank')), len(rows)) if me else (None, None, len(rows))


def today_sub_count(slug):
    """今天已提交次数。Kaggle 的每日额度按 UTC 零点重置，所以这里也必须用 UTC，
    否则北京时间 0:00-8:00 这段会把昨天的提交漏算，导致超额。"""
    import datetime
    now = datetime.datetime.utcnow()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    n = 0
    for x in (kapi.submissions(slug) or []):
        d = x.get('date') or ''
        try:
            dt = datetime.datetime.strptime(d[:19], '%Y-%m-%d %H:%M:%S')
        except Exception:  # noqa: BLE001
            continue
        if dt >= start:
            n += 1
    return n


def minutes_since_last_submission(slug):
    """距该场最近一次提交的分钟数（Kaggle 的 date 是 UTC）。"""
    import datetime
    subs = _retry(lambda: kapi.submissions(slug)) or []
    best = None
    for x in subs:
        d = x.get('date') or ''
        try:
            dt = datetime.datetime.strptime(d[:19], '%Y-%m-%d %H:%M:%S')
        except Exception:  # noqa: BLE001
            continue
        if best is None or dt > best:
            best = dt
    if best is None:
        return None
    return (datetime.datetime.utcnow() - best).total_seconds() / 60.0


def daily_cap(slug):
    """比赛允许的一天最大提交次数。"""
    c = _competition(slug)
    try:
        return int((c or {}).get('maxDailySubmissions') or 5)
    except Exception:  # noqa: BLE001
        return 5


def candidates(slug, lower, topn=8):
    """返回 (score, ref, nks)。nks 直接从 ListKernels 的 dataSources 数出来，
    不再逐个 pull metadata（每个省 ~1.4s）。已实测 dataSources 的
    KERNEL_VERSION 计数 == metadata 的 kernel_sources 数。"""
    c = _competition(slug)
    if not c:
        raise RuntimeError('比赛元数据获取失败（网络不可用）')
    ks = _retry(lambda: kapi.kernels(c['id'], pages=6, sort='SCORE_DESCENDING')) or []
    rows = []
    for k in ks:
        s = k.get('bestPublicScore')
        a = k.get('author') or {}
        if s is None:
            continue
        nks = sum(1 for d in (k.get('dataSources') or [])
                  if 'KERNEL_VERSION' in str((d.get('reference') or {}).get('sourceType', '')))
        rows.append((float(s), '%s/%s' % (a.get('userName', ''), k.get('currentUrlSlug', '')), nks))
    rows.sort(key=lambda x: x[0] if lower else -x[0])
    return rows[:topn]


def kernel_meta(ref):
    with tempfile.TemporaryDirectory() as td:
        try:
            r = krun(['kernels', 'pull', ref, '-p', td, '-m'], timeout=240)
        except Exception:
            return None
        p = os.path.join(td, 'kernel-metadata.json')
        if not os.path.exists(p):
            return None
        try:
            m = json.load(open(p, encoding='utf-8'))
        except Exception:
            return None
        return len(m.get('kernel_sources') or [])


def _score_local_output(comp, path):
    """SIS / Santa：用本地记分牌复算候选输出文件的真实分数。返回 (score, invalid) 或 None。"""
    try:
        if comp == 'santa':
            from frontier import load_puzzles, replay_program
            work = tempfile.mkdtemp(prefix='santa-follow-')
            puzzles = load_puzzles('santa-2026', work)
            if not puzzles:
                return None
            total = bad = 0
            with open(path, encoding='utf-8-sig', newline='') as f:
                r = csv.reader(f)
                if next(r, None) != ['id', 'program']:
                    return None
                for row in r:
                    if len(row) < 2:
                        continue
                    prog = json.loads(row[1])
                    total += len(prog)
                    pz = puzzles.get(row[0])
                    if pz is None or replay_program(pz, prog) is not None:
                        bad += 1
            return total, bad
        if comp == 'sis':
            import math
            from collections import defaultdict
            groups = defaultdict(list)
            with open(path, encoding='utf-8-sig', newline='') as f:
                r = csv.DictReader(f)
                if not r.fieldnames or 'n' not in r.fieldnames:
                    return None
                for row in r:
                    try:
                        n = int(row['n'])
                        groups[n].append((row.get('id', ''), row['square_id'], row['x'], row['y'], row['angle']))
                    except Exception:  # noqa: BLE001
                        continue
            if len(groups) != 1000:
                return None
            total = 0.0
            for n in range(1, 1001):
                rows = groups.get(n, [])
                if len(rows) != n:
                    return None
                xs = []
                ys = []
                for rr in rows:
                    cx, cy, a = float(rr[2]), float(rr[3]), float(rr[4])
                    c, s = math.cos(a) * 0.5, math.sin(a) * 0.5
                    xs.extend((cx + c - s, cx - c - s, cx + c + s, cx - c + s))
                    ys.extend((cy + s + c, cy - s + c, cy + s - c, cy - s - c))
                L = max(max(xs) - min(xs), max(ys) - min(ys))
                total += max(0.0, L / math.sqrt(n) - 1.0)
            return total, 0
    except Exception as e:  # noqa: BLE001
        print('    本地复算失败(%s): %s' % (comp, e))
    return None


def follow(comp, max_try=3, dry=False):
    cfg = COMPS[comp]
    slug, lower, fname = cfg['slug'], cfg['lower'], cfg['file']
    ok_freeze, why_freeze = freeze.can_submit_slug(slug)
    if not ok_freeze and not dry:
        print('[%s] %s，跳过提交（最终冻结窗口）' % (comp, why_freeze))
        return
    st = load_state()
    # tried: slug -> 试过的最好分数。兼容旧格式（list of slug，分数未知= None）。
    _raw = st.get(comp, {}).get('tried', [])
    tried = dict(_raw) if isinstance(_raw, dict) else {x: None for x in _raw}

    def worth(s, r):
        """是否值得试：没试过，或同 slug 但分数变好了（作者更新了同一 kernel）。"""
        if r not in tried:
            return True
        old = tried[r]
        if old is None:
            return True  # 老数据（list 迁移来，分数未知）：允许重试一次以拿到真实分数
        return (s < old) if lower else (s > old)
    ours, rank, teams = our_best(slug)
    print('[%s] 我们 %s  rank %s/%s' % (comp, ours, rank, teams))

    # 防重复烧额度：本地计划任务和云端可能几乎同时跑，谁先提交谁算数。
    # 45 分钟内该场已经有提交过，本轮直接跳过（读的是 Kaggle 真实提交时间，不依赖本地状态）。
    gap = minutes_since_last_submission(slug)
    if gap is not None and gap < 45:
        print('[%s] 最近一次提交在 %.0f 分钟前（<45），本轮跳过' % (comp, gap))
        return

    cands = candidates(slug, lower)
    print('[%s] 前沿前 %d: %s' % (comp, len(cands),
                                  [(round(s, 6), r.split('/')[-1][:28]) for s, r, _ in cands[:4]]))

    # 只考虑没试过的；nks 已从 ListKernels 直接拿到，无需 pull metadata
    # ours 为 None（云端 leaderboard 偶发拿不到自己分数）时：不盲提交。
    # CASMI 教训：读不到基线就跳过，绝不退化成"追逐前沿最优"。
    if ours is None:
        print('[%s] 读不到我方最佳分，跳过（不盲提交）' % comp)
        return
    # 2026-12-15 复盘 casmi：纯 fusion/后处理 kernel（读别人的 submission 再改写）私榜必崩，
    # 而且公开分提升小于噪声没有意义。这里只接受比我们好 min_gain 以上的候选；
    # 自包含（nks==0）的候选排在 fusion 之前（见下面的排序）。
    min_gain = float(cfg.get('min_gain') or 0.0)
    if not cfg.get('follow_enabled', True) and not dry:
        print('[%s] follow_enabled=false，跳过（由专用脚本管理本场）' % comp)
        return
    block_fusion = bool(cfg.get('block_fusion'))
    block_kw = [k.lower() for k in (cfg.get('block_keywords') or [])]

    def _blocked(ref, nks):
        if block_fusion and nks > 0:
            return True
        rl = ref.lower()
        return any(k in rl for k in block_kw)

    better = [(s, r, nks) for s, r, nks in cands
              if ((s < ours - min_gain) if lower else (s > ours + min_gain))
              and worth(s, r) and not _blocked(r, nks)]
    if min_gain:
        print('[%s] min_gain=%.6g（公开分提升小于它不算进步）' % (comp, min_gain))
    if block_fusion or block_kw:
        print('[%s] block_fusion=%s block_keywords=%s' % (comp, block_fusion, block_kw))
    # 自包含优先：nks==0 的排前面（casmi 教训 —— 公开 stack 融合私榜会掉 0.12~0.14）
    ordered = []
    for s, r, nks in better:
        ordered.append((0 if nks == 0 else 1, s, r, nks))
    ordered.sort(key=lambda t: (t[0], t[1] if lower else -t[1]))
    print('[%s] 可选候选 %d 个（自包含优先，其次按分数）' % (comp, len(ordered)))
    for pri, s, r, nks in ordered[:5]:
        print('    %-14s %-56s kernel_sources=%d%s' % (round(s, 6), r[:56], nks,
                                                      '' if nks == 0 else '  [fusion]'))

    if dry:
        return

    # 跨运行接力：先补提交上次没等到 COMPLETE 的 kernel
    pend = st.get(comp, {}).get('pending_submit', [])
    if pend:
        still = []
        for item in list(pend):
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                kslug, cs = item[0], item[1]
            else:
                kslug, cs = item, None
            q = krun(['kernels', 'status', '%s/%s' % (USER, kslug)], timeout=60)
            txt = (q.stdout or '') + (q.stderr or '')
            if 'COMPLETE' not in txt:
                still.append(item)
                continue
            if cs is not None and ours is not None:
                try:
                    cs = float(cs)
                except Exception:  # noqa: BLE001
                    cs = None
                if cs is not None and not ((cs < ours - min_gain) if lower else (cs > ours + min_gain)):
                    print('    待提交 %s 标称 %.6g 已不优于我方 %s + min_gain，丢弃' % (kslug, cs, ours))
                    continue
            if comp in ('santa', 'sis'):
                rdir = tempfile.mkdtemp(prefix='relay-score-')
                try:
                    krun(['kernels', 'output', '%s/%s' % (USER, kslug), '-p', rdir], timeout=600)
                except Exception as e:  # noqa: BLE001
                    print('    接力产出下载失败(%s)' % type(e).__name__)
                rf = os.path.join(rdir, fname)
                if not os.path.exists(rf):
                    print('    接力输出缺失，跳过')
                    continue
                res = _score_local_output(comp, rf)
                if res is None or (res[1] and res[1] > 0):
                    print('    接力本地复算失败/非法，跳过')
                    continue
                actual = res[0]
                if not ((actual < ours - min_gain) if lower else (actual > ours + min_gain)):
                    print('    接力真实分 %.6f 不优于 %.6f，跳过' % (actual, ours))
                    continue
                print('    接力真实分 %.6f 优于 %.6f' % (actual, ours))
            used = today_sub_count(slug)
            cap = daily_cap(slug)
            if used >= cap - 1:
                still.append(item)
                print('    [%s] 待提交 %s 达额度上限，留待下次' % (comp, kslug))
                continue
            print('    接力提交 %s' % kslug)
            q2 = krun(['competitions', 'submit', '-c', slug, '-k', '%s/%s' % (USER, kslug),
                       '-v', '1', '-f', fname, '-m', 'auto-follow relay'], timeout=300)
            out2 = (q2.stdout or '') + (q2.stderr or '')
            if 'Submission ref' in out2:
                print('    接力提交成功')
            elif '403' in out2 or 'Forbidden' in out2:
                print('    接力 403，停止处理本场待提交')
                still.extend([x for x in list(pend) if x is not item])
                break
            else:
                still.append(item)
                print('    接力提交失败:', out2.strip()[:100])
        st.setdefault(comp, {})['pending_submit'] = still
        save_state(st)

    if not ordered:
        return

    cap = daily_cap(slug)
    # 每场可单独限流：重型 GPU 场次（NTL/CASMI）重跑一次要 20-40 分钟，
    # 一天烧 4 次会占满 GPU 队列、拖慢其他场次，而且 fork 后经常降级。
    limit = min(cap - 1, int(cfg.get('max_per_day') or cap - 1))
    for pri, s, r, nks in ordered[:max_try]:
        # 每日额度守卫：高频跑时绝不超额。留 1 次余量给手动补提交。
        used = today_sub_count(slug)
        if used >= limit:
            print('    [%s] 今日已提交 %d/%d（本场上限 %d），跳过' % (comp, used, cap, limit))
            break
        new_slug = '%s-auto-%s' % (cfg['prefix'], re.sub(r'[^a-z0-9]+', '-', r.split('/')[-1].lower())[:28].strip('-'))
        kdir = os.path.join(HERE, 'kernel', new_slug)
        print('\n[%s] 试 %s (标称 %.6g)' % (comp, r, s))
        os.makedirs(kdir, exist_ok=True)
        p = krun(['kernels', 'pull', r, '-p', kdir, '-m'], timeout=300)
        if p.returncode != 0:
            print('    pull 失败:', (p.stderr or '')[-200:])
            tried[r] = s
            continue
        # 改 metadata
        mp = os.path.join(kdir, 'kernel-metadata.json')
        m = json.load(open(mp, encoding='utf-8'))
        m['id'] = '%s/%s' % (USER, new_slug)
        m['title'] = ' '.join(w.capitalize() for w in new_slug.split('-'))
        m['is_private'] = True
        m.pop('id_no', None)
        json.dump(m, open(mp, 'w', encoding='utf-8'), indent=2)
        # 补丁
        patched = 0
        for f in os.listdir(kdir):
            if f.endswith('.ipynb'):
                fp = os.path.join(kdir, f)
                src = open(fp, encoding='utf-8').read()
                n = src.count('WRITE_SUBMISSION = False')
                if n:
                    open(fp, 'w', encoding='utf-8').write(
                        src.replace('WRITE_SUBMISSION = False', 'WRITE_SUBMISSION = True'))
                    patched += n
        print('    补丁 %d 处，push...' % patched)
        p = krun(['kernels', 'push', '-p', kdir], timeout=900)
        blob = (p.stdout or '') + (p.stderr or '')
        # CLI 在 push 失败时仍可能返回 0，必须看输出文本
        if p.returncode != 0 or 'push error' in blob.lower():
            msg = blob.strip().splitlines()[-1] if blob.strip() else ''
            print('    push 失败:', msg[:160])
            tried[r] = s
            continue
        m2 = re.search(r'/code/[^/\s]+/([A-Za-z0-9\-]+)', blob)
        if m2:
            real = m2.group(1)
            if real != new_slug:
                print('    slug 实际为 %s' % real)
            new_slug = real
        # code competition：必须等 kernel COMPLETE 再提交。
        # 实测：QUEUED/RUNNING 时提交会被拒（400/403），重试窗口内 kernel 没跑完→全失败，
        # 于是"fork 了、跑了、但没提交"。改为等 COMPLETE（上限 ~20 分钟）。
        # 若超时仍未 COMPLETE，记入 pending_submit，下次运行接力提交（跨运行，不被单次 job 超时卡死）。
        if not cfg.get('check_output', True):
            submit_ok = False
            # 每场最多等 2 分钟（4×30s）。6 场共 ~12 分钟，稳在 job timeout 30 分钟内。
            # 重型 GPU kernel 排队几小时等不到 → 记 pending_submit，下次运行接力提交。
            for i in range(4):
                q = krun(['kernels', 'status', '%s/%s' % (USER, new_slug)], timeout=60)
                txt = (q.stdout or '') + (q.stderr or '')
                if 'COMPLETE' in txt:
                    submit_ok = True
                    print('    kernel COMPLETE，提交')
                    break
                if 'ERROR' in txt or 'CANCEL' in txt:
                    print('    kernel 运行失败:', txt.strip()[:120])
                    break
                if i and i % 10 == 0:
                    print('    等 kernel COMPLETE（%d 分钟）…' % (i * 30 // 60))
                time.sleep(30)
            if not submit_ok:
                # 记入待提交队列，下次运行优先检查
                pend = st.setdefault(comp, {}).setdefault('pending_submit', [])
                if not any((x[0] if isinstance(x, (list, tuple)) else x) == new_slug for x in pend):
                    pend.append([new_slug, s])
                st.setdefault(comp, {})['pending_submit'] = pend
                # 注意：tried 必须在 save_state 之前写，否则下一轮会重复 fork 同一个源
                tried[r] = s
                st.setdefault(comp, {})['tried'] = tried
                save_state(st)
                print('    2 分钟内未 COMPLETE，记入待提交（下次接力）')
                continue
        else:
            ok = False
            # 2026-12-09：原来等 90×20s≈30 分钟，两场连着等就吃满 45 分钟的 job 超时，
            # 整轮被 cancelled、汇总都没来得及写（实测 12-08 19:00 与 22:00 两轮都卡在 vqcc）。
            # 收到 24×20s≈8 分钟；没跑完的交给 pending_submit 下一轮接力。
            for i in range(24):
                q = krun(['kernels', 'status', '%s/%s' % (USER, new_slug)], timeout=120)
                txt = (q.stdout or '') + (q.stderr or '')
                if 'COMPLETE' in txt:
                    ok = True
                    break
                if 'ERROR' in txt or 'CANCEL' in txt:
                    print('    状态:', txt.strip()[:120])
                    break
                time.sleep(20)
            if not ok:
                print('    运行未成功')
                tried[r] = s
                continue
        # 产出预检：只有"要提交本地文件"的场景才有意义。我们现在一律用 -k
        # （kernel-ref）提交，文件下载纯属浪费——单个大产出能把 20 分钟预算吃光，
        # 这正是云端 job 超时的元凶之一。默认跳过，需要时用 FOLLOW_CHECK_OUTPUT=1 打开。
        out = os.path.join(kdir, '_out')
        fpath = os.path.join(out, fname)
        need_local = comp in ('santa', 'sis')
        if need_local or (cfg.get('check_output', True) and os.environ.get('FOLLOW_CHECK_OUTPUT') == '1'):
            try:
                if os.path.isdir(out):
                    shutil.rmtree(out)
            except Exception:  # noqa: BLE001
                pass
            try:
                krun(['kernels', 'output', '%s/%s' % (USER, new_slug), '-p', out], timeout=600)
            except Exception as e:  # noqa: BLE001
                print('    产出下载失败(%s)' % type(e).__name__)
            if not os.path.exists(fpath):
                if need_local:
                    print('    未取到产出文件，SIS/Santa 不盲提交，跳过')
                    tried[r] = s
                    st.setdefault(comp, {})['tried'] = tried
                    save_state(st)
                    continue
                print('    未取到产出文件，仍按 kernel-ref 提交')
            else:
                print('    产出 %s %.1f MB' % (fname, os.path.getsize(fpath) / 1024 / 1024))
                if need_local:
                    res = _score_local_output(comp, fpath)
                    if res is None:
                        print('    本地复算失败，跳过提交')
                        tried[r] = s
                        st.setdefault(comp, {})['tried'] = tried
                        save_state(st)
                        continue
                    actual, bad = res
                    print('    本地复算真实分 %.6f (invalid=%d)，榜单最佳 %s' % (actual, bad, ours))
                    if bad and bad > 0:
                        print('    候选输出有非法项，跳过提交')
                        tried[r] = s
                        st.setdefault(comp, {})['tried'] = tried
                        save_state(st)
                        continue
                    improved = (actual < ours - min_gain) if lower else (actual > ours + min_gain)
                    if not improved:
                        print('    真实分未超过我方最佳 + min_gain，跳过提交')
                        tried[r] = s
                        st.setdefault(comp, {})['tried'] = tried
                        save_state(st)
                        continue
                    print('    ✅ 本地复算确认改善：%s -> %.6f' % (ours, actual))
        else:
            print('    跳过产出预检，直接 kernel-ref 提交')
        q = None
        submitted = False
        forbidden = False
        # 云端实测：单次 submit 可能长时间无响应（300s×5 曾把整个 job 拖死）。
        # 改为 2 次 × 90s，失败就记入 pending_submit 交给下一轮接力。
        for attempt in range(2):
            q = krun(['competitions', 'submit', '-c', slug, '-k', '%s/%s' % (USER, new_slug),
                      '-v', '1', '-f', fname, '-m', 'auto-follow %s' % r], timeout=90)
            out = (q.stdout or '') + (q.stderr or '')
            if 'Submission ref' in out:
                submitted = True
                break
            if '403' in out or 'Forbidden' in out:
                forbidden = True
                print('    403 Forbidden：停止重试（额度/权限），不记入待提交')
                break
            # 400 竞态（版本刚 push 还没在提交服务注册）通常几秒内就好，短退避
            print('    第 %d 次提交未成功: %s' % (
                attempt + 1, out.strip().splitlines()[-1][:80] if out.strip() else '超时/无输出'))
            time.sleep(5 * (attempt + 1))
        out = ((q.stdout or '') + (q.stderr or '')) if q else ''
        print('    ', out.strip().splitlines()[-1][:120] if out.strip() else '无输出')
        if forbidden:
            break
        if submitted:
            tried[r] = s
            st.setdefault(comp, {})['tried'] = tried
        else:
            # 提交失败不要记为"已试"，否则这个候选永远丢失
            pend = st.setdefault(comp, {}).setdefault('pending_submit', [])
            if not any((x[0] if isinstance(x, (list, tuple)) else x) == new_slug for x in pend):
                pend.append([new_slug, s])
            print('    提交失败，记入待提交队列（下轮接力）')
        save_state(st)
        break


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('comp', choices=list(COMPS))
    ap.add_argument('--max-try', type=int, default=3)
    ap.add_argument('--dry', action='store_true')
    a = ap.parse_args()
    follow(a.comp, a.max_try, a.dry)

"""santa 本地优化器：对合并出来的程序做死代码消除（liveness），并用 referee 复验。

原理：
  * 按官方 referee 的语义模拟一遍，记录每条指令的两个输入来自哪条指令（producer）；
  * 从所有 target 反向走依赖，只保留真正被用到的指令（死代码 = 其输出既不是 target
    也没有被任何 live 指令读取）；
  * 删除后必须再跑一遍 `replay_program` 确认仍然合法（值域 / 整除 / 寄存器 / target 齐全）；
  * 重复直到不再变短。

用法:
  python optimize_santa.py [in.csv] [out.csv] [--submit-if-better]
  默认 in = submission_santa.csv, out = submission_santa_opt.csv
需要: KAGGLE_API_TOKEN（下载 puzzles.csv）、kaggle CLI（提交）
"""
import csv
import json
import os
import sys
import tempfile
import time
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from frontier import load_puzzles, replay_program, log  # noqa: E402
import kapi  # noqa: E402

SLUG = 'santa-2026'


def liveness_keep(puzzle, program):
    """返回保留下来的指令下标列表；程序本身非法时返回 None。"""
    starts = puzzle['starting_values']
    targets = puzzle['targets']
    nreg = puzzle['registers']
    regs = list(starts) + [None] * (nreg - len(starts))
    producer = [-1 - r if r < len(starts) else None for r in range(nreg)]
    dep_i = [None] * len(program)
    dep_j = [None] * len(program)
    val = [None] * len(program)
    for t, ins in enumerate(program):
        op, i, j, d = ins
        a, b = regs[i], regs[j]
        if op == '+':
            v = a + b
        elif op == '-':
            v = a - b
        elif op == '*':
            v = a * b
        elif op == '/' and b and a % b == 0:
            v = a // b
        else:
            return None
        dep_i[t], dep_j[t] = producer[i], producer[j]
        regs[d] = v
        producer[d] = t
        val[t] = v
    prod = defaultdict(list)
    for t, v in enumerate(val):
        prod[v].append(t)
    sset = set(starts)

    def mark(choice):
        live = set()
        stack = []
        for tg in targets:
            if tg in sset:
                continue
            plist = prod.get(tg) or []
            if not plist:
                return None
            if any(t in live for t in plist):
                continue
            stack.append(choice(plist))
        while stack:
            t = stack.pop()
            if t is None or t < 0 or t in live:
                continue
            live.add(t)
            for d in (dep_i[t], dep_j[t]):
                if d is not None and d >= 0 and d not in live:
                    stack.append(d)
        return live

    best = None
    for choice in (lambda p: p[-1], lambda p: p[0]):
        live = mark(choice)
        if live is not None and (best is None or len(live) < len(best)):
            best = live
    if best is None:
        return None
    return [t for t in range(len(program)) if t in best]


def optimize(program, puzzle):
    """反复做 liveness 死代码消除，返回更短且仍合法的程序。"""
    cur = program
    for _ in range(8):
        keep = liveness_keep(puzzle, cur)
        if keep is None or len(keep) >= len(cur):
            break
        cand = [cur[t] for t in keep]
        if replay_program(puzzle, cand) is not None:
            break
        cur = cand
    return cur


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    submit = '--submit-if-better' in sys.argv
    inp = args[0] if len(args) > 0 else os.path.join(HERE, 'submission_santa.csv')
    out = args[1] if len(args) > 1 else os.path.join(HERE, 'submission_santa_opt.csv')
    if not os.path.exists(inp):
        print('optimize_santa: input not found:', inp)
        return
    workdir = tempfile.mkdtemp(prefix='santa-opt-')
    puzzles = load_puzzles(SLUG, workdir)
    if not puzzles:
        print('optimize_santa: could not load puzzles.csv')
        return

    before = after = 0
    improved = 0
    rows = []
    with open(inp, encoding='utf-8-sig', newline='') as f:
        r = csv.reader(f)
        header = next(r, None)
        if header != ['id', 'program']:
            print('optimize_santa: unexpected header', header)
            return
        for row in r:
            if len(row) < 2:
                continue
            pid, raw = row[0], row[1]
            prog = json.loads(raw)
            before += len(prog)
            pz = puzzles.get(pid)
            new = optimize(prog, pz) if pz else prog
            after += len(new)
            if len(new) < len(prog):
                improved += 1
            rows.append((pid, json.dumps(new, separators=(',', ':'))))

    with open(out, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        w.writerow(['id', 'program'])
        for pid, txt in sorted(rows):
            w.writerow([pid, txt])

    saved = before - after
    print('optimize_santa: puzzles=%d improved=%d  steps %d -> %d  saved=%d (%.4f%%)'
          % (len(rows), improved, before, after, saved, 100.0 * saved / max(1, before)))
    try:
        with open(os.path.join(HERE, 'santa_opt_result.json'), 'w', encoding='utf-8') as f:
            json.dump({'before': before, 'after': after, 'saved': saved, 'improved': improved}, f, indent=2)
    except Exception:  # noqa: BLE001
        pass

    if submit and after < before:
        import freeze
        ok_freeze, why_freeze = freeze.can_submit_slug(SLUG)
        best = None
        try:
            for _ in range(3):
                lb = kapi.leaderboard(SLUG) or []
                me = next((x for x in lb if (x.get('TeamName') or '').strip().lower() == 'dan mx'), None)
                if me:
                    best = float(me.get('Score'))
                    break
                time.sleep(2)
        except Exception:  # noqa: BLE001
            best = None
        if not ok_freeze:
            print('optimize_santa: %s，跳过提交' % why_freeze)
        elif best is None:
            print('optimize_santa: 读不到我方最佳分，跳过提交（不盲提交）')
        elif not (after < best - 1e-9):
            print('optimize_santa: 优化结果 %d 不优于我方最佳 %s，跳过提交' % (after, best))
        else:
            r = kapi.cli(['competitions', 'submit', '-c', SLUG, '-f', out,
                          '-m', 'santa liveness opt: %d -> %d steps' % (before, after)], timeout=600)
            blob = ((getattr(r, 'stdout', '') or '') + (getattr(r, 'stderr', '') or '')).strip()
            ok = hasattr(r, 'stdout') and ('Submission ref' in blob or 'successfully' in blob.lower())
            print('optimize_santa: submit', 'OK' if ok else 'FAILED', blob.splitlines()[-1][:160] if blob else '')
    else:
        print('optimize_santa: not submitting (submit=%s, after<before=%s)' % (submit, after < before))


if __name__ == '__main__':
    main()

"""可量化的提交决策器：用我们自己的本地记分牌，从候选里挑出最好的一份。

设计原则（casmi 教训）：
  * 不看 Kaggle 公开分 —— 那是噪声（casmi 公开 0.532 → 私榜 0.370）。
  * 用能本地精确复算的信号：santa = referee 总步数；sis = 官方 metric 分。
  * 每次挑选都落一份决策记录 submit_decision_<key>.json，写清候选、分数、依据。

对没有本地精确记分牌的比赛（ntl / vqcc），只能退回 CV / holdout，
在这里明确标记为 "needs_cv"，不假装能量化。

用法:
  python pick_submit.py santa file1.csv file2.csv ...
  python pick_submit.py sis   file1.csv file2.csv ...
"""
import csv
import datetime
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def score_santa_file(path, puzzles):
    """用 referee 复算一份 santa submission：返回 (总步数, 非法条数)。越低越好。"""
    total = bad = 0
    from frontier import replay_program
    with open(path, encoding='utf-8-sig', newline='') as f:
        r = csv.reader(f)
        if next(r, None) != ['id', 'program']:
            return None, None
        for row in r:
            if len(row) < 2:
                continue
            pid, raw = row[0], row[1]
            prog = json.loads(raw)
            total += len(prog)
            pz = puzzles.get(pid)
            if pz is None or replay_program(pz, prog) is not None:
                bad += 1
    return total, bad


def score_sis_file(path):
    """用官方 metric 复算一份 sis submission：返回总分。越低越好。"""
    import pandas as pd
    import sis_metric
    df = pd.read_csv(path, dtype=str)
    sol = pd.DataFrame({'id': list(range(1000)), 'n': list(range(1, 1001))})
    return float(sis_metric.score(sol, df, 'id'))


def main():
    if len(sys.argv) < 3:
        print('usage: pick_submit.py <santa|sis> <candidate.csv> [more.csv ...]')
        return
    key, files = sys.argv[1], sys.argv[2:]

    decision = {
        'competition': key,
        'decided_at': datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'),
        'rule': 'local_exact_score (never trust public LB)',
        'candidates': [],
    }

    if key == 'santa':
        work = tempfile.mkdtemp(prefix='pick-santa-')
        from frontier import load_puzzles
        puzzles = load_puzzles('santa-2026', work)
        if not puzzles:
            print('pick_submit: cannot load santa puzzles')
            return
        for f in files:
            if not os.path.exists(f):
                decision['candidates'].append({'file': f, 'error': 'missing'})
                continue
            steps, bad = score_santa_file(f, puzzles)
            decision['candidates'].append({'file': f, 'score': steps, 'invalid': bad,
                                           'lower_is_better': True})
        valid = [c for c in decision['candidates'] if c.get('score') is not None and c.get('invalid') == 0]
        valid.sort(key=lambda c: c['score'])

    elif key == 'sis':
        for f in files:
            if not os.path.exists(f):
                decision['candidates'].append({'file': f, 'error': 'missing'})
                continue
            try:
                s = score_sis_file(f)
                decision['candidates'].append({'file': f, 'score': s, 'lower_is_better': True})
            except Exception as e:  # noqa: BLE001
                decision['candidates'].append({'file': f, 'error': str(e)[:120]})
        valid = [c for c in decision['candidates'] if c.get('score') is not None]
        valid.sort(key=lambda c: c['score'])

    else:
        decision['rule'] = 'needs_cv (no local exact scoreboard)'
        print('pick_submit: %s has no local exact scoreboard; use CV/holdout, not public LB' % key)
        with open(os.path.join(HERE, 'submit_decision_%s.json' % key), 'w', encoding='utf-8') as f:
            json.dump(decision, f, ensure_ascii=False, indent=2)
        return

    if valid:
        best = valid[0]
        decision['selected'] = best['file']
        decision['selected_score'] = best['score']
        decision['reason'] = 'lowest locally-recomputed score among valid candidates'
    else:
        decision['selected'] = None
        decision['reason'] = 'no valid candidate'

    out = os.path.join(HERE, 'submit_decision_%s.json' % key)
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(decision, f, ensure_ascii=False, indent=2)

    print('pick_submit[%s]:' % key)
    for c in decision['candidates']:
        print('   %-50s score=%s%s' % (c['file'], c.get('score'), '  INVALID=' + str(c['invalid']) if c.get('invalid') else ''))
    print('  SELECTED: %s  score=%s' % (decision.get('selected'), decision.get('selected_score')))
    print('  decision saved ->', out)


if __name__ == '__main__':
    main()

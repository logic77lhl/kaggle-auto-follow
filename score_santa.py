"""santa 本地记分牌：按官方 referee 复算一份 submission 的总步数并逐条校验。

用法: python score_santa.py [submission.csv]
默认读同目录的 submission_santa.csv；puzzles.csv 会通过 Kaggle CLI 下载（需要 KAGGLE_API_TOKEN）。

输出:
  total steps / 条数 / 非法条数（有非法时打印前几条原因）
—— 这就是"离线验证"：分数是确定性的，不需要看公开榜。
"""
import csv
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from frontier import load_puzzles, replay_program  # noqa: E402

SLUG = 'santa-2026'


def main():
    sub = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, 'submission_santa.csv')
    if not os.path.exists(sub):
        print('score_santa: no submission file:', sub)
        return
    workdir = tempfile.mkdtemp(prefix='santa-score-')
    puzzles = load_puzzles(SLUG, workdir)
    if not puzzles:
        print('score_santa: could not load puzzles.csv')
        return

    total = 0
    n = 0
    bad = []
    missing = []
    with open(sub, encoding='utf-8-sig', newline='') as f:
        r = csv.reader(f)
        header = next(r, None)
        if header != ['id', 'program']:
            print('score_santa: unexpected header', header)
            return
        for row in r:
            if len(row) < 2:
                continue
            pid, raw = row[0], row[1]
            n += 1
            prog = json.loads(raw)
            total += len(prog)
            pz = puzzles.get(pid)
            if pz is None:
                missing.append(pid)
                continue
            err = replay_program(pz, prog)
            if err is not None:
                bad.append((pid, err))
    print('score_santa: rows=%d  total_steps=%d  invalid=%d  missing_puzzle=%d  (puzzles=%d)'
          % (n, total, len(bad), len(missing), len(puzzles)))
    for pid, err in bad[:10]:
        print('  INVALID', pid, err)
    for pid in missing[:5]:
        print('  MISSING', pid)
    if n != len(puzzles):
        print('  WARNING: rows %d != puzzles %d' % (n, len(puzzles)))


if __name__ == '__main__':
    main()

"""导出某场比赛的完整提交历史（public/private 分数）到 CSV。

用途：比赛结束后复盘用 —— Kaggle 的"自动选择"按 public 分挑最好的两次提交，
但 private 分才决定最终名次，所以要把所有提交都拉出来看一遍。

用法: python dump_subs.py <slug> <out.csv>
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import kapi  # noqa: E402


def main():
    if len(sys.argv) < 3:
        print('usage: dump_subs.py <slug> <out.csv>')
        return
    slug, out = sys.argv[1], sys.argv[2]
    r = kapi.cli(['competitions', 'submissions', '-c', slug, '--csv'], timeout=300)
    if not hasattr(r, 'stdout'):
        print('dump_subs: no output for', slug)
        return
    text = r.stdout or ''
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        print('dump_subs: empty for', slug)
        return
    with open(out, 'w', encoding='utf-8', newline='') as f:
        f.write('\n'.join(lines) + '\n')
    print('dump_subs: %s -> %s (%d rows, header: %s)' % (slug, out, len(lines) - 1, lines[0][:160]))


if __name__ == '__main__':
    main()

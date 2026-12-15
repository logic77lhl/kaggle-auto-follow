"""导出某场比赛的完整提交历史（public/private 分数）到 CSV。

用途：比赛结束后复盘用 —— Kaggle 的"自动选择"按 public 分挑最好的两次提交，
但 private 分才决定最终名次，所以要把所有提交都拉出来看一遍。

注意：`kaggle competitions submissions` 是分页的（默认一页 50 条），必须翻完所有页，
否则像 casmi 这种交了 100+ 次的比赛只拿到最近 50 条。

用法: python dump_subs.py <slug> <out.csv>
"""
import csv
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import kapi  # noqa: E402


def fetch_page(slug, page, size=None):
    args = ['competitions', 'submissions', '-c', slug, '--csv', '--page', str(page)]
    if size:
        args += ['--page-size', str(size)]
    r = kapi.cli(args, timeout=300)
    if not hasattr(r, 'stdout') or getattr(r, 'returncode', 1) != 0:
        return None
    return r.stdout or ''


def parse(text):
    rows = []
    if not text:
        return rows
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return rows
    rdr = csv.DictReader(io.StringIO('\n'.join(lines)))
    for row in rdr:
        if row.get('ref'):
            rows.append(row)
    return rows


def main():
    if len(sys.argv) < 3:
        print('usage: dump_subs.py <slug> <out.csv>')
        return
    slug, out = sys.argv[1], sys.argv[2]

    all_rows = {}
    header = None
    page, size = 1, 200
    while page <= 20:
        text = fetch_page(slug, page, size)
        if text is None and size:
            # 旧版 CLI 可能不支持 --page-size，退回默认分页
            size = None
            page = 1
            text = fetch_page(slug, page, None)
            if text is None:
                print('dump_subs: CLI failed for', slug)
                return
        rows = parse(text)
        if header is None and rows:
            header = list(rows[0].keys())
        new = 0
        for r in rows:
            if r['ref'] not in all_rows:
                all_rows[r['ref']] = r
                new += 1
        print('dump_subs: page %d -> %d rows (%d new)' % (page, len(rows), new))
        if not rows or new == 0:
            break
        if size and len(rows) < size:
            break
        page += 1

    if not all_rows or not header:
        print('dump_subs: empty for', slug)
        return
    with open(out, 'w', encoding='utf-8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=header)
        w.writeheader()
        for r in all_rows.values():
            w.writerow(r)
    print('dump_subs: %s -> %s (%d rows)' % (slug, out, len(all_rows)))


if __name__ == '__main__':
    main()

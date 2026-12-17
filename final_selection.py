"""生成 FINAL_SELECTION.md：截止倒计时 + 冻结状态 + 各场候选池（按 public 排序，仅供参考）。

目的是防止 CASMI 式失误：截止前没人手动选 Final Submissions，平台按 public 自动选。
本脚本只读；由 workflow 的 dump-subs job 每 3 小时跑一次并提交报告。
"""
import csv
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import freeze  # noqa: E402


def load_cfg():
    with open(os.path.join(HERE, 'competitions.json'), encoding='utf-8') as f:
        return json.load(f)


def read_subs(key):
    p = os.path.join(HERE, 'submissions_%s.csv' % key)
    if not os.path.exists(p):
        return []
    out = []
    with open(p, encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            sc = r.get('publicScore')
            if sc in (None, '', 'None'):
                continue
            try:
                v = float(sc)
            except Exception:  # noqa: BLE001
                continue
            out.append(dict(ref=r.get('ref'), date=(r.get('date') or '')[:16],
                            score=v, status=r.get('status'), desc=(r.get('description') or '')[:80]))
    return out


def main():
    cfg = load_cfg()
    now = datetime.datetime.now(datetime.timezone.utc)
    lines = []
    lines.append('# FINAL SELECTION — 截止倒计时与候选池')
    lines.append('')
    lines.append('> 自动生成：%s UTC。**最终两席必须由人在 Kaggle 页面手动选中**；'
                 '平台 auto-select 按 public 选，CASMI 就是这样丢银牌的。' % now.strftime('%Y-%m-%d %H:%M'))
    lines.append('')
    lines.append('| 比赛 | 截止(UTC) | 剩余 | 状态 | 冻结窗口 | 当前最好(public) | 今日提交 | 手动选席 |')
    lines.append('|---|---|---:|---|---|---|---:|---|')
    warnings = []
    for c in cfg.get('competitions', []):
        key = c.get('key')
        st, hours = freeze.status(c, now)
        if st == 'ended' and not c.get('enabled', True):
            continue
        if st == 'ended':
            continue
        subs = read_subs(key)
        subs.sort(key=lambda x: x['score'], reverse=not c.get('lower', True))
        best = subs[0]['score'] if subs else None
        today = now.strftime('%Y-%m-%d')
        used_today = 0
        # date in CSV is UTC from Kaggle; compare date prefix
        try:
            p = os.path.join(HERE, 'submissions_%s.csv' % key)
            with open(p, encoding='utf-8-sig', newline='') as f:
                for r in csv.DictReader(f):
                    if (r.get('date') or '').startswith(today):
                        used_today += 1
        except Exception:  # noqa: BLE001
            pass
        rem = ('%.1f h' % hours) if hours is not None and hours < 48 else (
            ('%.1f 天' % (hours / 24.0)) if hours is not None else '?')
        fh = float(c.get('freeze_hours', freeze.DEFAULT_FREEZE_HOURS))
        lines.append('| **%s** | %s | %s | %s | %.0fh | %s | %d | %s |' % (
            key, c.get('deadline', '?'), rem, st, fh,
            ('%.6g' % best) if best is not None else '?', used_today,
            '1 席' if key == 'sis' else '2 席'))
        if st == 'frozen':
            warnings.append('[%s] 已进入冻结窗口（%.1fh 到截止）：自动提交已停止，请立刻手动选最终席位！' % (key, hours))
        elif hours is not None and hours <= 7 * 24:
            warnings.append('[%s] 距截止 %.1f 天：请在 48h 前手动选定 Final Submissions 并截图记录 ref。' % (key, hours / 24.0))
        elif hours is not None and hours <= 14 * 24:
            warnings.append('[%s] 距截止 %.1f 天：开始整理不同方法族的最终短名单。' % (key, hours / 24.0))
        lines.append('')
        lines.append('### %s — 候选池（按 public 分排序，前 8；仅作参考，不代表 private 强弱）' % key)
        lines.append('')
        if subs:
            lines.append('| # | ref | 日期(UTC) | public | 描述 |')
            lines.append('|---|---|---|---:|---|')
            for i, s in enumerate(subs[:8], 1):
                lines.append('| %d | %s | %s | %.6g | %s |' % (
                    i, s['ref'], s['date'], s['score'], s['desc'].replace('|', '/')))
        else:
            lines.append('（暂无 submissions_%s.csv 或没有分数）' % key)
        lines.append('')
        lines.append('选择检查：`[ ] 手动选 2 席  [ ] 不同方法族  [ ] 可复现/合规审计  [ ] 确认 COMPLETE 且已出分  [ ] 记录 ref`')
        lines.append('')
    if warnings:
        lines.insert(5, '## ⚠️ 需要人处理')
        lines.insert(6, '')
        for w in warnings:
            lines.insert(7, '- ' + w)
            print('::warning::' + w)
        lines.insert(7 + len(warnings), '')
    out = os.path.join(HERE, 'FINAL_SELECTION.md')
    with open(out, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    print('final_selection: wrote %s (%d comps)' % (out, len(cfg.get('competitions', []))))


if __name__ == '__main__':
    main()

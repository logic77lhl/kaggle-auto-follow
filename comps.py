"""比赛清单管理：加赛 / 退赛 / 查看，一条命令。

用法：
  python comps.py list
  python comps.py add https://www.kaggle.com/competitions/<slug>
  python comps.py add <slug> --lower --file submission.zip --prefix vqcc
  python comps.py remove <key>
  python comps.py enable|disable <key>

add 会自动推断：slug、方向（分数越低越好还是越高越好）、提交文件名、每日提交上限。
比赛结束不用管：follow_all 每天按 deadline 自动跳过。
"""
import argparse
import datetime
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(HERE, 'competitions.json')

for _k in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
    os.environ[_k] = ''
os.environ['NO_PROXY'] = '*'
os.environ['PYTHONIOENCODING'] = 'utf-8'

sys.path.insert(0, os.path.join(os.path.expanduser('~'), '.config', 'opencode',
                                'skills', 'kaggle', 'scripts', 'live'))


def load():
    with open(CFG, encoding='utf-8') as f:
        return json.load(f)


def save(data):
    with open(CFG, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def normalize(s):
    """接受完整 URL 或裸 slug。"""
    s = s.strip().rstrip('/')
    m = re.search(r'/competitions/([^/?#]+)', s)
    if m:
        return m.group(1)
    return s


_API = None


def _api():
    """认证一次的 KaggleApi（kapi.api 是别的 HTTP 辅助函数，不能用）。"""
    global _API
    if _API is None:
        from kaggle.api.kaggle_api_extended import KaggleApi
        _API = KaggleApi()
        _API.authenticate()
    return _API


def guess(api, slug):
    """返回 (lower, filename, deadline, daily_cap, teams)。方向用榜单首尾分数推断。"""
    import kapi
    c = kapi.competition(slug) or {}
    deadline = (c.get('deadline') or '')[:10]
    cap = c.get('maxDailySubmissions')
    teams = c.get('teamCount') or c.get('totalTeams')
    # 提交文件名：优先 sample_submission.*
    fname = 'submission.csv'
    try:
        names = [f.name for f in api.competition_list_files(slug)]
        for n in names:
            if n.lower().startswith('sample_submission'):
                fname = n
                break
    except Exception:  # noqa: BLE001
        pass
    # 方向：榜首 10 名 vs 榜尾 10 名的分数（榜单本身就是名次顺序）
    lower = True
    try:
        rows = kapi.leaderboard(slug)
        vals = [r['score'] for r in rows if r.get('score') is not None]
        if len(vals) >= 20:
            head = sum(vals[:10]) / 10.0
            tail = sum(vals[-10:]) / 10.0
            lower = head < tail
    except Exception:  # noqa: BLE001
        pass
    return lower, fname, deadline, cap, teams


def cmd_sync(a):
    """回填/刷新已有条目的 deadline、方向、文件名、队数。"""
    api = _api()
    data = load()
    for c in data['competitions']:
        try:
            lower, fname, deadline, cap, teams = guess(api, c['slug'])
        except Exception as e:  # noqa: BLE001
            print('%-8s 跳过（%s）' % (c['key'], type(e).__name__))
            continue
        if deadline:
            c['deadline'] = deadline
        if not c.get('file'):
            c['file'] = fname
        if a.direction:
            c['lower'] = lower
        print('%-8s deadline=%s 方向=%s 文件=%s 队数=%s' % (
            c['key'], deadline or '?', '越低' if c['lower'] else '越高', c['file'], teams))
    save(data)
    print('已回写 competitions.json')


def cmd_list(a):
    data = load()
    today = datetime.date.today()
    print('%-8s %-6s %-52s %-11s %-6s %s' %
          ('key', '状态', 'slug', '截止', '剩余', '方向/文件'))
    print('-' * 118)
    for c in data['competitions']:
        dl = c.get('deadline') or ''
        left = ''
        if dl:
            try:
                d = datetime.date.fromisoformat(dl[:10])
                left = '%d 天' % (d - today).days
            except Exception:  # noqa: BLE001
                left = '?'
        st = '启用' if c.get('enabled', True) else '暂停'
        print('%-8s %-6s %-52s %-11s %-6s %s/%s' % (
            c['key'], st, c['slug'], dl or '-', left or '-',
            '越低越好' if c['lower'] else '越高越好', c['file']))


def cmd_add(a):
    api = _api()
    slug = normalize(a.target)
    lower, fname, deadline, cap, teams = guess(api, slug)
    if a.lower is not None:
        lower = a.lower
    if a.file:
        fname = a.file
    key = a.key or re.split(r'[-_]', slug)[0].lower()[:8]
    data = load()
    if any(c['key'] == key for c in data['competitions']):
        print('key 已存在：%s（换个 --key 或先 remove）' % key)
        return
    entry = {'key': key, 'slug': slug, 'lower': lower, 'file': fname,
             'prefix': a.prefix or key, 'check_output': False, 'enabled': True}
    if deadline:
        entry['deadline'] = deadline
    if a.dry:
        print('将加入：', json.dumps(entry, ensure_ascii=False))
        return
    data['competitions'].append(entry)
    save(data)
    print('已加入 %s → %s' % (key, slug))
    print('  方向：%s  文件：%s  截止：%s  队数：%s  每日上限：%s' % (
        '越低越好' if lower else '越高越好', fname, deadline or '未知', teams, cap))
    print('  下一步：确认已 join 该比赛（否则提交会 403），然后等下一轮自动跟随。')


def cmd_remove(a):
    data = load()
    before = len(data['competitions'])
    data['competitions'] = [c for c in data['competitions'] if c['key'] != a.key]
    if len(data['competitions']) == before:
        print('没找到 key：%s' % a.key)
        return
    save(data)
    print('已移除 %s' % a.key)


def cmd_toggle(a, enabled):
    data = load()
    for c in data['competitions']:
        if c['key'] == a.key:
            c['enabled'] = enabled
            save(data)
            print('%s → %s' % (a.key, '启用' if enabled else '暂停'))
            return
    print('没找到 key：%s' % a.key)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('list').set_defaults(fn=cmd_list)
    p = sub.add_parser('sync')
    p.add_argument('--direction', action='store_true', help='同时按榜单首尾分数重判方向')
    p.set_defaults(fn=cmd_sync)
    p = sub.add_parser('add')
    p.add_argument('target', help='比赛 URL 或 slug')
    p.add_argument('--key')
    p.add_argument('--prefix')
    p.add_argument('--file')
    p.add_argument('--lower', dest='lower', action='store_true', default=None)
    p.add_argument('--higher', dest='lower', action='store_false')
    p.add_argument('--dry', action='store_true')
    p.set_defaults(fn=cmd_add)
    p = sub.add_parser('remove')
    p.add_argument('key')
    p.set_defaults(fn=cmd_remove)
    p = sub.add_parser('enable')
    p.add_argument('key')
    p.set_defaults(fn=lambda a: cmd_toggle(a, True))
    p = sub.add_parser('disable')
    p.add_argument('key')
    p.set_defaults(fn=lambda a: cmd_toggle(a, False))
    a = ap.parse_args()
    a.fn(a)


if __name__ == '__main__':
    main()

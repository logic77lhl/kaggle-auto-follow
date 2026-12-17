"""截止前冻结窗口：离 deadline 不足 freeze_hours 时，禁止任何自动提交。

CASMI 教训：最后时刻的自动提交/自动选择会把银牌区提交挤掉。
所有提交入口（follow.py / frontier.py / sis_merge.py / optimize_santa.py）都必须先过这里。
"""
import datetime
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(HERE, 'competitions.json')
DEFAULT_FREEZE_HOURS = 48.0


def load_cfg():
    with open(CFG, encoding='utf-8') as f:
        return json.load(f)


def deadline_utc(c):
    dl = c.get('deadline')
    if not dl:
        return None
    try:
        s = str(dl).strip()
        if len(s) == 10:
            return datetime.datetime.strptime(s, '%Y-%m-%d').replace(
                hour=23, minute=59, tzinfo=datetime.timezone.utc)
        return datetime.datetime.fromisoformat(s.replace('Z', '+00:00'))
    except Exception:  # noqa: BLE001
        return None


def status(c, now=None):
    """返回 (state, hours_to_deadline)；state ∈ open / frozen / ended / unknown。"""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    dl = deadline_utc(c)
    if dl is None:
        return 'unknown', None
    hours = (dl - now).total_seconds() / 3600.0
    freeze_h = float(c.get('freeze_hours', DEFAULT_FREEZE_HOURS))
    if hours <= 0:
        return 'ended', hours
    if hours <= freeze_h:
        return 'frozen', hours
    return 'open', hours


def comp_for_key(key, cfg=None):
    cfg = cfg or load_cfg()
    for c in cfg.get('competitions', []):
        if c.get('key') == key:
            return c
    return None


def comp_for_slug(slug, cfg=None):
    cfg = cfg or load_cfg()
    for c in cfg.get('competitions', []):
        if c.get('slug') == slug:
            return c
    return None


def can_submit_key(key, now=None):
    c = comp_for_key(key)
    if not c:
        return True, 'no config'
    st, hours = status(c, now)
    if st in ('frozen', 'ended'):
        return False, '%s (%.1fh to deadline)' % (st, hours if hours is not None else -1)
    return True, st


def can_submit_slug(slug, now=None):
    c = comp_for_slug(slug)
    if not c:
        return True, 'no config'
    st, hours = status(c, now)
    if st in ('frozen', 'ended'):
        return False, '%s (%.1fh to deadline)' % (st, hours if hours is not None else -1)
    return True, st

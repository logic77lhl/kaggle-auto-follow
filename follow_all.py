"""六场前沿自动跟随：一次跑完，写日志，最后打印汇总。

设计要点
--------
- 每场独立 try/except：一场挂了不影响其他场
- 只在该场出现"比我们好的候选"时才提交（follow.py 内部判断），
  配合 follow_state.json 不会重复烧额度
- 每天跑一次：CASMI / NTL / VQCC 都是 5 次/天，跑两次就可能超额
- 日志追加到 follow_log.txt，方便事后查为什么某场没动
"""
import datetime
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
LOCK = os.path.join(HERE, '.follow.lock')


def acquire_lock():
    """防止计划任务每小时触发时与仍在等待 COMPLETE 的上一次运行重叠。"""
    if os.path.exists(LOCK):
        try:
            age = time.time() - os.path.getmtime(LOCK)
        except Exception:  # noqa: BLE001
            age = 0
        # 锁超过 4 小时视为陈旧（进程崩溃遗留），强制接管
        if age < 4 * 3600:
            return False
    with open(LOCK, 'w', encoding='utf-8') as f:
        f.write(str(os.getpid()))
    return True


def release_lock():
    try:
        os.remove(LOCK)
    except Exception:  # noqa: BLE001
        pass
sys.path.insert(0, HERE)
# 云端用同目录的 kapi.py；本地旧 fallback（不存在也无害）
_local_kapi = os.path.join(os.path.expanduser('~'), '.config', 'opencode',
                           'skills', 'kaggle', 'scripts', 'live')
if os.path.isdir(_local_kapi):
    sys.path.insert(0, _local_kapi)

import kapi            # noqa: E402
from follow import COMPS, follow, load_state, save_state  # noqa: E402

LOG = os.path.join(HERE, 'follow_log.txt')
ORDER = list(COMPS.keys())  # 由 competitions.json 决定，加赛/退赛只改 JSON
MIN_GAP_MIN = 90  # 本地与云端共用状态：90 分钟内跑过就不再跑，避免两边同时 fork/提交


def last_run_age_min():
    try:
        st = load_state()
        v = (st.get('_meta') or {}).get('last_run')
        if not v:
            return None
        import datetime
        dt = datetime.datetime.fromisoformat(v.replace('Z', '+00:00'))
        now = datetime.datetime.now(datetime.timezone.utc)
        return (now - dt).total_seconds() / 60.0
    except Exception:  # noqa: BLE001
        return None


def mark_run():
    try:
        import datetime
        st = load_state()
        st.setdefault('_meta', {})['last_run'] = \
            datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        save_state(st)
    except Exception:  # noqa: BLE001
        pass


def competition_alive(slug):
    """自动检查比赛是否已结束（deadline 过了就跳过，无需手动改配置）。
    查不到 deadline 时保守返回 True（继续跟，避免误停）。"""
    try:
        c = kapi.competition(slug) or {}
        dl = c.get('deadline')
        if not dl:
            return True, '无deadline字段'
        import datetime
        # deadline 形如 2027-01-28T23:59:00Z
        dt = datetime.datetime.fromisoformat(dl.replace('Z', '+00:00'))
        now = datetime.datetime.now(dt.tzinfo)
        return now < dt, dl[:10]
    except Exception:  # noqa: BLE001
        return True, '检查失败-保守继续'


def network_ok():
    """开工前的网络预检：DNS 都解析不了就直接退出，避免六场各刷一遍 traceback。"""
    import socket
    for host in ('api.kaggle.com', 'www.kaggle.com'):
        try:
            socket.getaddrinfo(host, 443)
            return True
        except Exception:  # noqa: BLE001
            continue
    return False


def log(msg):
    line = '[%s] %s' % (datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), msg)
    print(line)
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write(line + '\n')


def summary():
    rows = []
    for c in ORDER:
        cfg = COMPS[c]
        try:
            lb = kapi.leaderboard(cfg['slug'])
            me = next((x for x in lb if (x.get('TeamName') or '').strip().lower() == 'dan mx'), None)
            if not me:
                continue
            m = len(lb)
            rk = int(me.get('Rank'))
            sc = float(me.get('Score'))
            lower = cfg['lower']

            def better(p):
                k = max(1, int(round(m * p)))
                v = float(lb[k - 1].get('Score'))
                return (sc < v) if lower else (sc > v)

            tier = '金' if better(0.02) else '银' if better(0.05) else '铜' if better(0.10) else '-'
            rows.append((c, str(me.get('Score')), rk, m, 100.0 * rk / m, tier))
        except Exception as e:  # noqa: BLE001
            rows.append((c, 'ERR', 0, 0, 0.0, str(e)[:20]))
    log('%-7s %-15s %-6s %-6s %-8s %s' % ('comp', 'ours', 'rank', 'teams', 'pct', 'tier'))
    for r in rows:
        log('%-7s %-15s %-6d %-6d %-8.2f%% %s' % r)


def main():
    log('=' * 70)
    if not acquire_lock():
        log('上次运行仍在进行（锁存在），本次跳过')
        return
    try:
        log('follow_all 开始')
        age = last_run_age_min()
        if age is not None and age < MIN_GAP_MIN and '--force' not in sys.argv:
            log('上次运行在 %.0f 分钟前（< %d），本次跳过（加 --force 可强制）'
                % (age, MIN_GAP_MIN))
            return
        mark_run()
        if not network_ok():
            log('网络不可用（DNS 解析失败），本次跳过，等下次触发')
            return
        for c in ORDER:
            try:
                alive, dl = competition_alive(COMPS[c]['slug'])
                if not alive:
                    log('--- %s --- 已结束(deadline %s)，跳过' % (c, dl))
                    continue
                log('--- %s --- (deadline %s)' % (c, dl))
                follow(c, max_try=2)
            except Exception:  # noqa: BLE001
                log('%s 失败：%s' % (c, traceback.format_exc()[-400:]))
        log('--- 汇总 ---')
        try:
            summary()
        except Exception:  # noqa: BLE001
            log('汇总失败：%s' % traceback.format_exc()[-300:])
        log('follow_all 结束')
    finally:
        release_lock()


if __name__ == '__main__':
    main()

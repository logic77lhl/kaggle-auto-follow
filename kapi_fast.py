"""kapi_fast.py — 同进程复用 KaggleApi，避免每个 CLI 命令 3-4s 的进程启动+TLS 握手开销。

设计：
- 一个进程内 import + authenticate 一次，后续所有操作复用同一 HTTP session
- 提供与 follow.py 里 subprocess CLI 调用等价的方法
- push/submit 走高层方法（内部还是 v1 API），保持与 CLI 完全一致的行为
"""
import os
import sys
import time

_API = None


def _clean_env():
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        os.environ[k] = ''
    os.environ['NO_PROXY'] = '*'
    os.environ['PYTHONIOENCODING'] = 'utf-8'


def get_api():
    global _API
    if _API is None:
        _clean_env()
        from kaggle.api.kaggle_api_extended import KaggleApi
        _API = KaggleApi()
        _API.authenticate()
    return _API


def status(ref):
    """返回 (状态字符串, 原始输出)。等价 `kaggle kernels status <ref>`。"""
    api = get_api()
    try:
        r = api.kernels_status(ref)
        txt = str(r)
    except Exception as e:  # noqa: BLE001
        txt = str(e)
    return txt


def kernels_pull(ref, path, metadata=False):
    api = get_api()
    return api.kernels_pull(ref, path=path, metadata=metadata, quiet=True)


class _Result:
    """模拟 subprocess.CompletedProcess，让 follow.py 的下游解析逻辑不用改。"""
    def __init__(self, stdout='', stderr='', returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def kernels_push(folder, timeout=None, no_run=False):
    """返回 _Result。成功时 stdout 里塞一个 /code/<user>/<slug> 供 slug 正则解析。"""
    api = get_api()
    try:
        r = api.kernels_push(folder, timeout=timeout, no_run=no_run)
        # ApiSaveKernelResponse 里找 id / slug / version
        blob = str(r)
        import re
        m = re.search(r"['\"]?id['\"]?\s*[:=]\s*['\"]([^'\"]+)['\"]", blob)
        ident = m.group(1) if m else ''
        # 从 metadata 读 slug 作为兜底
        if not ident:
            import json
            mp = os.path.join(folder, 'kernel-metadata.json')
            if os.path.exists(mp):
                ident = json.load(open(mp, encoding='utf-8')).get('id', '')
        url = 'https://www.kaggle.com/code/%s' % ident if ident else ''
        return _Result(stdout='Kernel version pushed. %s' % url)
    except Exception as e:  # noqa: BLE001
        return _Result(stdout='', stderr='Kernel push error: %s' % e, returncode=1)


def kernels_pull_result(ref, path, metadata=True):
    """返回 _Result（给 follow.py 的 pull 调用点用）。"""
    try:
        kernels_pull(ref, path, metadata=metadata)
        return _Result(stdout='pulled %s' % ref)
    except Exception as e:  # noqa: BLE001
        return _Result(stdout='', stderr=str(e), returncode=1)


def status_result(ref):
    """返回 _Result。stdout 是 status JSON（含 COMPLETE/RUNNING 关键字），兼容下游。"""
    return _Result(stdout=status(ref))


def submit_result(competition, kernel, file_name, message, version=None):
    """返回 _Result。成功时 stdout 含 'Submission ref'。"""
    try:
        r = submit_code(competition, kernel, file_name, message, version)
        ref = ''
        blob = str(r)
        import re
        m = re.search(r"['\"]?ref['\"]?\s*[:=]\s*['\"]?(\d+)", blob)
        if m:
            ref = m.group(1)
        return _Result(stdout='Submission ref: %s' % (ref or 'ok'))
    except Exception as e:  # noqa: BLE001
        return _Result(stdout='', stderr=str(e), returncode=1)


def kernels_output(ref, path):
    api = get_api()
    return api.kernels_output(ref, path=path)


def submit_code(competition, kernel, file_name, message, version=None):
    api = get_api()
    kw = dict(file_name=file_name, message=message, competition=competition, kernel=kernel)
    if version:
        kw['kernel_version'] = int(version)
    return api.competition_submit_code(**kw)


def leaderboard_rows(slug):
    """直接返回榜单行（复用 kapi 的成熟实现，避免重复造轮子）。"""
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, _here)
    import kapi
    return kapi.leaderboard(slug)

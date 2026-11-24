"""部署前安全审计：检查明文凭证、日志泄漏、workflow 权限。"""
import os, re
from pathlib import Path

D = Path(r"C:\Users\user\Documents\Default Project\kaggle-auto-follow")
PAT = re.compile(r"KGAT_[A-Za-z0-9]{8,}|sk-5d6[A-Za-z0-9]{8,}|(?:api_key|token|secret)\s*=\s*['\"][A-Za-z0-9_\-]{12,}", re.I)

print("=== 1. 明文凭证扫描（待推送文件）===")
found = False
for p in D.rglob("*"):
    if not p.is_file() or "__pycache__" in str(p) or p.suffix not in (".py", ".yml", ".json", ".gitignore"):
        continue
    try:
        text = p.read_text(encoding="utf-8")
    except Exception:
        continue
    for m in PAT.finditer(text):
        found = True
        print(f"  ⚠️ {p.name}: {m.group(0)[:30]}...")
print("  ✅ 无明文凭证" if not found else "  ❌ 发现明文凭证，必须先清除")

print("\n=== 2. workflow 关键配置 ===")
wf = (D / ".github/workflows/follow.yml").read_text(encoding="utf-8")
for line in wf.splitlines():
    if any(k in line for k in ("permissions", "timeout-minutes", "cron:", "KAGGLE_API_TOKEN", "name:")):
        print("  ", line.strip())

print("\n=== 3. 代码里会打印敏感信息的行 ===")
leak = False
for name in ("follow.py", "kapi.py", "kapi_fast.py"):
    p = D / name
    for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if re.search(r"print\(.*(token|api_key|authorization|headers|key)", line, re.I) and "def " not in line:
            leak = True
            print(f"  ⚠️ {name}:{i}: {line.strip()[:80]}")
print("  ✅ 无敏感信息打印" if not leak else "  ⚠️ 需人工确认上述行")

print("\n=== 4. 重复/并发保护现状 ===")
fa = (D / "follow_all.py").read_text(encoding="utf-8")
print("  文件锁 acquire_lock:", "✅" if "acquire_lock" in fa else "❌")
print("  陈旧锁超时(4h):", "✅" if "4 * 3600" in fa else "❌")
print("  tried 防重复提交:", "✅" if "tried" in (D / "follow.py").read_text(encoding="utf-8") else "❌")

print("\n=== 5. Token 权限（调用 API 验证，不打印 token）===")
import subprocess, os
env = dict(os.environ)
token = env.get("KAGGLE_API_TOKEN") or env.get("kaggle_api")
if token:
    env["KAGGLE_API_TOKEN"] = token
    r = subprocess.run(["C:\\Users\\user\\.venvs\\kaggle\\Scripts\\kaggle.exe", "competitions", "list", "--page-size", "1"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=120)
    print("  API 调用:", "✅ 成功（token 有效）" if r.returncode == 0 else f"❌ 失败: {(r.stderr or '')[:80]}")
else:
    print("  ❌ 环境变量 kaggle_api 未找到")

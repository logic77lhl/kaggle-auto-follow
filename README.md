# kaggle-auto-follow

Kaggle 六场比赛的**自动跟随工具**：扫公开前沿 → fork → 等完成 → 提交 → 记状态。
不需要本地硬件，不需要 AI，全程 Kaggle API + GitHub Actions。

---

## 三条命令

### 1. 看排名（约 5 秒）

```powershell
.\rank6.cmd                  # 分数 / 名次 / 队数 / 前200线 / 是否在内
.\rank6.cmd --frontier       # 再加：公开最高分、差距、跟了能否进前200
.\rank6.cmd --cache 60       # 1 分钟内复用缓存，瞬时返回
.\rank6.cmd --json           # 机器可读
```

桌面快捷方式：**Kaggle 排名**、**Kaggle 前沿**。

### 2. 管比赛清单（加赛 / 退赛）

```powershell
python comps.py list                     # 看所有比赛 + 截止 + 剩余天数
python comps.py add <比赛URL或slug>       # 自动推断方向/文件名/截止
python comps.py add <slug> --lower        # 手动指定越低越好
python comps.py add <slug> --dry          # 只看会加什么，不写入
python comps.py remove <key>              # 退赛
python comps.py disable <key>             # 临时暂停（保留配置）
python comps.py sync                      # 回填/刷新截止日期和方向
```

**比赛结束不用管**：`follow_all.py` 每轮按 deadline 自动跳过。
加完新比赛记得先去 Kaggle 网页点 **Join**，否则提交会 403。

### 3. 手动跑一轮跟随

```powershell
python follow_all.py         # 六场依次跟一遍，日志写 follow_log.txt
```

平时不用手动跑——见下面的自动调度。

---

## 自动调度

| 位置 | 频率 | 说明 |
|---|---|---|
| 本地 Windows 计划任务 `KaggleAutoFollow` | 每 2 小时 | 电脑开着就跑，错过会补跑 |
| GitHub Actions `.github/workflows/follow.yml` | 每天 3 次（UTC 1/9/17） | 关机也能跑，作为兜底 |

两边共享 `follow_state.json`（存在仓库里），本地跑之前会 `git pull` 同步，
避免重复提交同一个 kernel。

---

## 每轮自动做什么

```
扫六场前沿（按分数排序，取比我们好的）
  → fork 最好的候选（自包含优先）
  → 等 kernel COMPLETE（最多 2 分钟）
     · 等不到 → 记入 pending_submit，下一轮接力提交
  → 提交（-k kernel-ref，不本地上传）
  → 写 tried / pending 状态，commit 回仓库
```

保护机制：
- **每日额度守卫**：最多用 `cap - 1` 次，留 1 次给手动
- **提交重试**：2 次 × 90 秒，失败进 pending 队列（不会丢候选）
- **网络重试**：3 次退避 + 开工前 DNS 预检
- **文件锁**：防止两轮重叠

---

## 已知边界

- **跟随有天花板**：公开前沿对应的大约是前 200~400 名。前 200 名普遍是私有工作。
- **CASMI / Santa 已贴顶**：公开最高分 = 我们能拿到的最高分，再跟也不会更好。
- **S6E11 2026-11-30 截止**，剩 4 天。

---

## 出问题看哪里

| 现象 | 看这里 |
|---|---|
| 本地某轮没跑 | `follow_task.log`、`follow_log.txt` |
| 云端某轮没跑 | GitHub → Actions → 运行记录 |
| 名次没变 | `.\rank6.cmd --frontier` 看是否还有更好的公开 kernel |
| 某场一直不提交 | 查该场 `tried` 是否把好源误标为已试（`comps.py list` 看配置） |

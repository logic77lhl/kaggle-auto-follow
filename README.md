# kaggle-auto-follow

Kaggle 六场比赛的**自动跟踪工具**。核心思想一句话：

> **不自己写模型，让公开前沿替我跑；我负责「跟得上、提得准、烧得少」。**

具体做法两条路并行，按比赛性质自动选择：

```
┌─ A. kernel 跟随（follow.py / follow_all.py）
│     扫公开 kernel 前沿 → fork → 等 COMPLETE → 提交
│     适用：kernel 里真在算（CASMI / NTL / VQCC / s6e11 / squares-in-squares）
│
└─ B. 数据集直提（frontier.py / frontiers.json）   ← 2026-11-29 新增
      下载 frontier 数据集 → 逐 puzzle 取最短程序合并 → 直接提交
      适用：kernel 只是"导出器"，分数 = 数据集里成品的总步数（santa-2026）
```

为什么要有 B：Santa 2026 的公开 kernel 里一行优化代码都没有（读数据集、原样写出），
分数完全由数据集决定；fork 它只会得到 fork 那一刻的旧数据集，
而且每轮新建 kernel 不累积，所以永远停在同一个分数（实测 21 小时前与 11 分钟前精确相同 127201）。
改直提后 127201 → 126637 → 126632（排名 989 → 296）。

---

## 三条命令

### 1. 看排名（约 5 秒）

```powershell
.\rank6.cmd                  # 分数 / 名次 / 队数 / 前200线 / 是否在内
.\rank6.cmd --frontier       # 再加：公开最高分、差距、跟了能否进前200
.\rank6.cmd --cache 60       # 1 分钟内复用缓存，瞬时返回
.\rank6.cmd --json           # 机器可读
```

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

### 3. 手动跑一轮

```powershell
python follow_all.py            # kernel 跟随：六场依次跟一遍
python frontier.py --dry        # 数据集直提：只合并报数，不提交
python frontier.py              # 数据集直提：真提交
python frontier.py --probe      # 只打印每场头部 kernel 挂了哪些数据集
```

平时不用手动跑——见下面的自动调度。

---

## 自动调度（触发源只有一个）

| 位置 | 频率 | 说明 |
|---|---|---|
| **cron-job.org** → `workflow_dispatch` | **每 3 小时**（2026-11-29 改） | 唯一触发源，配置见 `EXTERNAL-CRON-SETUP.md` |
| GitHub 自带 `schedule` | 已停用 | best-effort，实测常延迟数小时，2026-11-29 注释掉避免双触发 |

Actions 里两个并行 job，互不影响：

| job | 干什么 | 输出 |
|---|---|---|
| `follow` | kernel 跟随（六场） | 提交 kernel-ref；状态回写 `follow_state.json` |
| `frontier` | 数据集直提（santa） | 合并 30+ 个前沿数据集，直接提交 CSV；日志只在 run 里 |

手动调试时（Actions → Run workflow）：

| input | 值 | 用途 |
|---|---|---|
| `mode` | `submit`（默认）/ `dry` / `skip` | frontier：提交 / 只合并报数 / 跳过 |
| `follow` | `run`（默认）/ `skip` | 是否跑 kernel 跟随 |

---

## frontier 怎么发现"当前最优前沿"

三层来源，缺一不可：

1. **静态清单** `frontiers.json` —— 21 个已知前沿数据集；
2. **kernel 扫描** —— 该场前 15 个公开 kernel（按分数方向排序）引用的 `/datasets/`，自动并入；
3. **关键词搜索** —— `kaggle datasets list -s "santa 2026"` / `"elf calculator programs"`，最新 40 个。

合并规则：

- 逐 puzzle（`scored_0001` ~ `scored_1000`）取**步数最少**的一份；
- 自动排除"练习题数据集"（id 集合超出正式赛 1000 题，比如 9.7k 练习集）；
- 结果必然**不劣于任何一个单独数据集**，实测比公开 kernel 第一名还少 1 步。

边界：拿不到没公开的解（#1 是 123648，差约 3000 步，属于私有工作）；
也只比"被搜到/被 kernel 引用"的数据集好，名字里没关键词的冷门前沿会漏。

---

## 每场目前的状态（2026-11-29）

| 比赛 | 最好成绩 | 策略 | 备注 |
|---|---|---|---|
| santa-2026 | 126,632（rank 296） | **frontier 数据集直提** | 公开前沿是 126,632；跟得上更新 |
| squares-in-squares | 22.09（越低越好） | kernel 跟随 | 可升级成「按 n 组合并」（待做） |
| enveda CASMI26 | 0.455+（越高越好） | kernel 跟随 | 头部 kernel 真训练，直提不适用 |
| name-that-llm | 0.651（越高越好） | kernel 跟随 | LoRA，拼 GPU，自动化空间小 |
| google-vqcc | 0.978（越高越好） | kernel 跟随 | 后处理链，半可行（待做） |
| playground-s6e11 | 0.425+（越高越好） | kernel 跟随 | **2026-11-30 截止**，只剩 1 天 |

---

## 每轮 frontier 自动做什么

```
拉取 frontiers.json 里的数据集 + 自动发现的新数据集
  → 逐个下载 → 校验表头/1000 条/单格 ≤128KiB
  → 逐 puzzle 取最短程序合并（本地直接算出总步数）
  → 严格优于我们当前最好成绩才提交
  → 提交后回读新分数（只接受时间戳之后的新记录）
```

保护机制：

- **每日额度守卫**：最多用 `cap - 1` 次（santa 上限 100，完全用不满）
- **15 分钟去重**：同一场 15 分钟内不重复提交
- **同结果去重**：合并结果和 6 小时前完全一样就不重复交
- **ID 集合过滤**：自动踢掉练习题集（9718 条 vs 正式赛 1000 条）
- **失败重试**：网络 3 次退避 + 开工前 DNS 预检

---

## 出问题看哪里

| 现象 | 看这里 |
|---|---|
| 某轮没跑 | GitHub → Actions → 运行记录 |
| frontier 合并异常 | run 日志里 `[santa]` 前缀的行（哪个数据集解析失败/排除） |
| 名次没变 | `.\rank6.cmd --frontier` 看公开前沿是否有更好的 |
| 某场一直不提交 | 查 `frontier_state.json` 里该场 `last_total` / `last_score` |
| cron 没触发 | cron-job.org 任务历史（建议开 "Save responses in job history"） |

---

## 想继续往下做

1. **santa**：把 cron 从 3 小时提到 1 小时（允许 100 次/天，完全够用），进一步缩小滞后；
2. **squares-in-squares**：提交按 n（1..1000）分组、各组独立评分，可以按同样思路做「按 n 取最优」的合并，预期能超过当前公开最好 22.0883；需要先写合法性校验；
3. **vqcc**：把 2~3 个后处理 kernel 串起来迭代（它们从 `/kaggle/input` 读 zip 改写）；
4. **casmi / ntl / s6e11**：性质是真训练，直提不适用，维持现状。

# 外部心跳配置（cron-job.org → GitHub Actions）

**目的**：GitHub 自带的 schedule 是 best-effort（实测会延迟 2 小时、甚至整天不触发）。
用外部服务每 2 小时 POST 一次 `workflow_dispatch`，让跟随器**稳定**跑起来。

**目标结果**：GitHub Actions 每 2 小时出现一次 `workflow_dispatch` 运行，日志里有真实提交。

---

## 第 0 步：确认参数（照抄，不用改）

| 项 | 值 |
|---|---|
| 仓库 | `logic77lhl/kaggle-auto-follow` |
| 分支 | `master` |
| workflow 文件 | `follow.yml` |

---

## 第 1 步：创建 fine-grained PAT

1. 打开 <https://github.com/settings/personal-access-tokens/new>
2. 填写：

| 字段 | 填什么 |
|---|---|
| **Token name** | `kaggle-follow-heartbeat` |
| **Expiration** | 1 year（到期前 GitHub 会提醒） |
| **Resource owner** | `logic77lhl` |
| **Repository access** | 选 **Only select repositories** → 只勾 `kaggle-auto-follow` |

3. 展开 **Permissions** → **Repository permissions**，只改这一项：

| 权限 | 设为 |
|---|---|
| **Actions** | **Read and write** |

> `Metadata` 会自动变成 Read-only，这是正常的，不用动。
> 其他权限全部保持 **No access**。

4. 点 **Generate token**
5. 复制得到的 `github_pat_...`

> ⚠️ 这个 token 只显示一次。**不要发给我，不要贴到聊天里**，直接粘到 cron-job.org。

---

## 第 2 步：注册 / 登录 cron-job.org

1. 打开 <https://cron-job.org> → **Sign up**（免费）
2. 邮箱验证后登录 → 进入 **Console** <https://console.cron-job.org/>

免费额度足够：50 个任务、最小间隔 1 分钟。

---

## 第 3 步：创建任务

Console → 右上 **CREATE CRONJOB**，按下表填：

### 3.1 基本信息

| 字段 | 填什么 |
|---|---|
| **Title** | `kaggle-follow-heartbeat` |
| **URL** | `https://api.github.com/repos/logic77lhl/kaggle-auto-follow/actions/workflows/follow.yml/dispatches` |
| **Enable job** | ✅ 勾上 |
| **Request method** | **POST**（默认是 GET，必须改） |

### 3.2 Headers（点 "SHOW ADVANCED" / "Headers" 逐条加）

| Key | Value |
|---|---|
| `Authorization` | `Bearer github_pat_你的token`（注意 Bearer 后面有一个空格） |
| `Accept` | `application/vnd.github+json` |
| `Content-Type` | `application/json` |
| `X-GitHub-Api-Version` | `2022-11-28` |

### 3.3 Request body

选 **Raw / JSON**，粘贴：

```json
{"ref":"master"}
```

### 3.4 频率（Schedule）

| 字段 | 填什么 |
|---|---|
| **Execution schedule** | **Every 2 hours**（或 Custom → 每 2 小时） |
| 分钟偏移 | 如果能选，填 **17**（错开整点，避开 GitHub 高峰） |

### 3.5 保存

点 **CREATE / SAVE**。

---

## 第 4 步：立刻测试（关键一步）

在任务列表里点 **TEST RUN**（或 "Run now"）。

**必须看到 HTTP 状态码 204。** 204 = 成功，GitHub 已接受派发。

对照表：

| 返回码 | 含义 | 怎么办 |
|---|---|---|
| **204** | ✅ 成功 | 继续第 5 步 |
| `401` | token 无效/过期 | 重新复制 token，检查 `Bearer ` 前缀和空格 |
| `403` | 权限不足 | PAT 的 **Actions** 必须是 **Read and write** |
| `404` | 仓库或 workflow 路径错 | 检查 URL 拼写、分支名 `master` |
| `422` | body/ref 错 | body 必须是 `{"ref":"master"}` |

---

## 第 5 步：验证真的跑起来了

等 1–2 分钟，然后打开：

<https://github.com/logic77lhl/kaggle-auto-follow/actions>

应该出现一条 **workflow_dispatch** 运行，触发者是 `logic77lhl`（不是 GitHub 的 schedule）。

点进去看日志，正常应该看到：

```
follow_all 开始
--- casmi --- (deadline 2026-12-14)
...
follow_all 结束
Successfully rebased and updated refs/heads/master
```

再确认状态回写：仓库最新 commit 会出现 `chore: auto follow state [skip ci]`。

---

## 安全须知

- token **只**放在 cron-job.org 的 Header 里，不要写进仓库、不要发给我
- 权限只给了这一个仓库的 Actions，泄漏也只能触发 workflow，碰不到别的仓库
- 1 年后过期，GitHub 会提前邮件提醒；到期后重新生成一个替换 Header 即可
- 如果怀疑泄漏：<https://github.com/settings/personal-access-tokens> 一键 Revoke，再建新的

---

## 配完之后

告诉我一声「配好了」，我会从这边核验：

```powershell
gh run list -R logic77lhl/kaggle-auto-follow --limit 10
```

看 `workflow_dispatch` 是否每 2 小时稳定出现。如果间隔不对或没出现，我再帮你调。

---

## 备用方案（如果 cron-job.org 用不了）

任何能发 HTTP POST 的定时服务都行（UptimeRobot 的 heartbeat、EasyCron、自己的 VPS）。
只要满足：**POST + 上面那 4 个 Header + body `{"ref":"master"}`**。

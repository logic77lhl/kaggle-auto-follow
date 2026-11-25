# 外部心跳配置手册（cron-job.org 定时触发 GitHub Actions）

> 为什么需要：GitHub 免费私有仓库的 scheduled workflow 从 2026-11-02 起不自动触发（官方已知限制）。
> 解法：用外部定时器 cron-job.org 定时 POST 触发 workflow_dispatch。免费、无需服务器。
> 配好之后：GitHub 自己的 schedule 坏不坏都无所谓，cron-job.org 准点替我们敲门。

---

## 第一步：生成 fine-grained PAT（GitHub 网页）

1. 打开 GitHub，右上头像 → **Settings**
2. 左侧最底部 → **Developer settings**
3. **Personal access tokens** → **Fine-grained tokens** → 右上 **Generate new token**
4. 填写：
   - **Token name**: `kaggle-follow-cron`（随便起）
   - **Expiration**: 选 **1 year**（一年后需重新生成并更新 cron-job.org）
   - **Repository access**: 选 **Only select repositories** → 勾选 `logic77lhl/kaggle-auto-follow`
   - **Permissions** → 展开 **Repository permissions** → 找到 **Actions** → 设为 **Read and write**
   - 其它权限全部保持 **No access**（最小权限）
5. 点 **Generate token**
6. **立刻复制** token（形如 `github_pat_xxxx`，只显示这一次，关掉就没了）

---

## 第二步：cron-job.org 建定时任务

1. 打开 https://cron-job.org → **Sign up** 免费注册（不需要信用卡），验证邮箱后进 Dashboard
2. 点 **CREATE CRONJOB**
3. 填写：

| 字段 | 填什么 |
|---|---|
| **Title** | `Kaggle Auto-Follow` |
| **URL** | `https://api.github.com/repos/logic77lhl/kaggle-auto-follow/actions/workflows/follow.yml/dispatches` |
| **Enable job** | 勾选 ✅ |
| **Save responses in job history** | 勾选 ✅（方便看每次结果） |

4. **Schedule（执行时间）**
   - 优先用 cron 表达式（Advanced / 自定义）：`17 1,9,17 * * *`
     （UTC 01:17 / 09:17 / 17:17 = 北京 09:17 / 17:17 / 次日 01:17）
   - **重要**：cron-job.org 的时区在账户设置里，**设成 UTC**（和表达式一致）。若设成北京时间，表达式要改成 `17 9,17,1 * * *` 之类——统一用 UTC 最不容易错。
   - 如果界面不支持一天多个时间点，就建 3 个 job，各设一个时间（免费无限 job）。

5. **Request method**: 选 **POST**

6. **Headers**（加 3 条）：
   ```
   Authorization: Bearer github_pat_你的token
   Accept: application/vnd.github+json
   Content-Type: application/json
   ```

7. **Request body**（原样填，注意是 JSON）：
   ```json
   {"ref":"master"}
   ```

8. 点 **SAVE** 保存

---

## 第三步：验证（关键，别跳过）

1. 在 cron-job.org 该 job 页面点 **Execute now**（立即测试）
2. 看返回状态：
   - **204 No Content** = ✅ **成功**（GitHub workflow_dispatch 成功就返回 204，不是 200，别以为失败）
   - 401 = token 错/没带
   - 403 = token 权限不足（Actions 没给 write）
   - 404 = 仓库名/workflow 文件名/分支名不对（注意是私有仓，认证不对时 GitHub 故意返回 404）
   - 422 = body 里 ref 不对或分支不存在
3. 同时去 GitHub 仓库 **Actions** 页看，应该立刻出现一次 `workflow_dispatch` 运行

---

## 配好之后

- **比赛变动（加赛/退赛/改配置）**：只改 `competitions.json` 然后 `git push`，**不用碰 cron-job.org**
- **只有这些才需要改 cron-job.org**：
  - 改触发频率（比如一天 3 次 → 5 次）
  - 仓库名 / `follow.yml` 文件名 / `master` 分支名变了
  - PAT 一年后过期（重新生成，更新 header）
- **cron-job.org 只管"几点敲门"，门里有什么比赛它不管** —— 完全解耦

---

## 常见问题

**Q: cron-job.org 免费版够吗？**
够。免费无限 job、每分钟最多 1 次（我们一天 3 次）、支持自定义 POST/header/body、有执行历史和失败邮件通知。

**Q: token 放 cron-job.org 安全吗？**
用的是 fine-grained PAT，只对这一个仓库有 Actions:write，其它仓库/权限都没有。即使泄露，影响面也仅限"能触发这个仓库的 workflow"。一年轮换一次。

**Q: GitHub 的 schedule 要不要删掉？**
不用删。留着无害——哪天 GitHub 修好了它会多触发几次，但 `daily_cap` 守卫会挡住超额提交。cron-job.org 是主力。

---
id: platform-env-limit-transient-retry-and-tls-flag
name: 平台开环境报 environment_limit 但配额为 0：瞬时槽位，取证后原样重试；别漏 nc_ssl 标志
description: 平台 start_environment 报 agent_environment_limit 但 whoami 显示 active_environments=0 时，是瞬时/陈旧槽位而非配额满：取证后原样重试一次即可；并注意 access_url 的 nc_ssl/TLS 标志与 requires_running_target_for_submit 的过期约束。
tags: [pwn, misc, harvested]
stage: search
domain: [pwn, misc]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 平台开环境报 environment_limit 但配额为 0：瞬时槽位，取证后原样重试；别漏 nc_ssl 标志

## 触发信号
- 平台工具 `start_challenge_environment` 返回业务错误 `code=agent_environment_limit`，文案是「This Agent already runs its maximum number of environments」。
- 但同一时刻 `whoami` 显示 `active_environments=0`、`max_environments=1` —— **配额明明没满**。
- 对该题 `get_environment` 返回 `status=none, access_ready=false`（本题确实没有环境），`delete_environment` 返回 `NOT_FOUND`（无环境可删）。
- 团队开始怀疑「token 不对」「需要换账号」「配额被别的题占了」，准备去翻其他 practice ground 找残留环境。

## 步骤
1. **先把三个事实并列写下来，别急着归因**：
   - `whoami.quotas.active_environments = 0`（配额未满）
   - `get_environment(challenge) = status:none`（本题无环境）
   - `start_challenge_environment` → `agent_environment_limit`（却报满）
   三者互相矛盾 ⇒ 这是**平台侧瞬时/陈旧槽位**，不是配额真的满，也不是 token 权限问题。
2. **不要换 token、不要换账号、不要遍历其他 practice ground 找「残留环境」**。`delete_environment` 返回 `NOT_FOUND` 已经证明没有可清理的对象，继续找只会空转。
3. **直接重试一次 `start_challenge_environment`**（同一 challenge_id / practice_ground_id，参数不变）。本次实测：首次报 `agent_environment_limit`，重试即成功，返回 `environment_id` + `status=starting`。
4. **轮询 `get_environment` 直到 `status=running` 且 `access_ready=true`**，然后从返回体里取三样东西交给下游：
   - `access_type`（`tcp` / `http`）
   - `access_url`（`host:port`）
   - `nc_ssl` / TLS 标志 —— **这一项极易漏看**：`nc_ssl=true` 时裸 `nc host port` 会直接失败或挂住，必须用 `nc --ssl` 或 `openssl s_client -connect host:port`。
   同时记下 `expires_at`（本次约 60 分钟）。
5. **注意 `requires_running_target_for_submit=true`**：这类题提交 flag 时靶机必须在运行中。取到 flag 后要在 `expires_at` 之前提交，过期需重新开环境（地址可能变化）。
6. 把「首次报错 → 重试成功」这一事实写进 `log_note`（kind=finding），避免下游节点重复踩同一个瞬时错误。

## 证据
- `whoami`：`active_environments=0`，`max_environments=1`，notes 200/题、30/分钟。
- `get_environment`（首次）：`{"environment": {"access_ready": false, "status": "none"}}`。
- `start_challenge_environment`（首次）：`[平台错误] code=agent_environment_limit message=This Agent already runs its maximum number of environments.`
- `delete_environment`：`NOT_FOUND`（该题本无环境可删）。
- `start_challenge_environment`（重试）：成功，返回 `environment_id`，`status=starting`；随后 `get_environment` → `status=running, access_ready=true`，`access_type=tcp`，`nc_ssl=true`，`expires_at` 约 60 分钟后。

## 坑
- **`agent_environment_limit` 不等于配额满**：判据是「报错文案 vs `whoami` 的 `active_environments`」是否自相矛盾。矛盾 ⇒ 瞬时错误，重试；一致（active == max）⇒ 才需要清理或换 token。
- **别把「重试」当成无脑重复**：同一请求连续 2 次以上会被判定为无效重复。正确做法是「首次失败 → 读一次 `whoami`/`get_environment` 取证 → 再重试一次」，中间必须有新的证据读取。
- **`nc_ssl=true` 是最容易漏的字段**：拿到 `host:port` 就直接 `nc` 会连不上，误判成「靶机没起来」或「地址错了」，进而回头重开环境浪费配额。
- **`status=none` 是「还没开」，不是「开失败」**：题目描述里靶机地址显示「无」是正常的，地址只在 `start` 之后由 `get_environment` 下发。
- **`requires_running_target_for_submit=true` 时环境过期 = flag 作废**：先确认剩余时间，再决定是先取 flag 还是先续期（`extend_environment`）。

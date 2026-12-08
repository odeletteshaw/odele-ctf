---
id: gate-error-text-is-the-answer-not-real-domain
name: 门控题：报错文案里的域名就是答案，别用「真实域名」覆盖它
description: 请求头门控题里，Referer/UA 的期望值就是报错文案里原样打印的字符串；用外部知识里的「真实域名」覆盖它会导致第 1 层永远不过，并被误归因为中间件剥离 XFF / 必须 SSRF。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 门控题：报错文案里的域名就是答案，别用「真实域名」覆盖它

## 触发信号

- 页面报错文案里**直接点名了一个域名**：`It doesn't come from 'https://xxx.example'`、`must be accessed from https://xxx`。
- 同时你从题目名/靶场域名/历史题解里「知道」另一个域名（如 `www.xxx.com`），两者不一致。
- 于是纠结该用哪个，或按「真实域名」去填，结果第 1 层始终不过。

## 步骤

1. **把报错文案里的字符串原样抄下来当答案**，包括协议、大小写、是否带 `www`。报错文案是服务端自己打印的期望值，比任何外部知识可靠。
2. **严格按「报错原文」构造**，不要做任何「规范化」：
   - 保留 `https://` 前缀（不要只写裸域名）；
   - 保留大小写（`Sycsecret` ≠ `sycsecret`）；
   - 不要自作主张加/去 `www`；
   - 不要加尾部 `/`（除非报错里有）。
3. **用「文案是否变化」验证是否通过**，而不是用「我觉得这个域名更合理」：
   - 文案从第 1 层变成第 2 层 → 该值正确；
   - 文案仍是第 1 层 → 该值错误，换回报错原文。
4. **把「外部知识里的域名」当干扰项处理**：靶场域名（`*.buuoj.cn`、`*.dasctf.com`）是**平台地址**，不是题目要求的 Referer；历史题解里的域名可能对应**另一个部署**。两者都不能覆盖报错原文。
5. 同理适用于 User-Agent 层：报错写 `Please use "Syclover" browser` → UA 必须**精确等于** `Syclover`。实测 `Syclover/1.0`、`Mozilla/5.0 Syclover`、`syclover`（小写）**全部失败**，说明是严格相等比较而非子串匹配。

## 证据

- `Referer: https://<报错原文域名>` → 文案变为 `Please use "Syclover" browser`（第 1 层通过）。
- `Referer: https://www.<另一域名>.com` → 文案**退回** `It doesn't come from 'https://<报错原文域名>'`（第 1 层失败）。
- 同样失败：`https://www.<另一域名>.com/`、`http://www.<另一域名>.com`。
- UA 层：`Syclover` 通过；`Syclover/1.0`、`Mozilla/5.0 Syclover`、`syclover` 均停在第 2 层文案。

## 坑

- **最贵的坑：拿「真实域名」覆盖报错原文**。本次执行中，多个节点因为「知道」题目原始域名是 `www.Sycsecret.com`，反复用它去打，每次都退回第 1 层，却把失败归因于「中间件剥离 XFF」「必须 SSRF」，白白消耗了整轮预算。**报错文案里的域名才是这个部署的答案。**
- **别把靶场域名当 Referer**。`*.buuoj.cn` / `*.dasctf.com` 是访问入口，不是校验值；但注意——如果报错文案里**恰好**写的就是靶场域名，那它就是要填的值（本次即如此）。判据永远是「报错原文」，不是「域名像不像靶场」。
- **别用子串思维猜 UA**。加版本号、加 `Mozilla/5.0` 前缀都会失败；严格相等时多一个字符都不行。
- **每层只改一个变量**，否则文案变化无法归因到具体哪个头。
- 报错文案变化是**唯一**可信的通过信号；「响应长度变了」也可用（见 snippet 截断卡），但「我觉得应该过了」不算。

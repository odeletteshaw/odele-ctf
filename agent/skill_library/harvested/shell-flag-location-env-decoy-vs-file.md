---
id: shell-flag-location-env-decoy-vs-file
name: 靶机 shell 里 flag 位置分诊：环境变量可能是假值，先 ls -la / 再按尺寸核对文件
description: 拿到靶机 shell 后不要只 echo $FLAG：环境变量常被设成 not_flag 之类假值，真 flag 在 /flag 文件；用 ls -la / 定位、用字节数与 cat 输出长度互证。
tags: [pwn, misc, harvested]
stage: search
domain: [pwn, misc]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 靶机 shell 里 flag 位置分诊：环境变量可能是假值，先 ls -la / 再按尺寸核对文件

## 触发信号
- 已经拿到靶机 shell（`id` 回显 `uid=1000(ctf)` 之类），但 `echo $FLAG` 返回 `not_flag`、`fake_flag`、空串，或返回一个明显不像随机串的值。
- 团队里出现「环境变量就是 flag 吧」「平台说 flag 在环境里」的推断，准备直接提交那个假值。
- 二进制里 `strings | grep -i flag` 为空，说明 flag 不是编译进程序的常量。

## 步骤
1. **一条命令同时做三件事**（省往返，交互式 shell 每次发送都有超时风险）：
   ```
   id; echo "ENV=$FLAG"; ls -la /; cat /flag; echo; echo DONE
   ```
   用 `;` 而不是 `&&`：某条命令失败（如 `/flag` 不存在）不会中断后续命令；末尾 `echo DONE` 作为「输出完整」的哨兵。
2. **读 `ls -la /` 的尺寸列**，找根目录下的小文件（几十字节、`root:root`、`-rw-r--r--`）。靶机的真 flag 文件几乎总是这种形态：`-rw-r--r-- 1 root root 43 ... flag`。
3. **用尺寸做交叉验证**：`cat /flag` 输出的字符数（含换行）应与 `ls` 的字节数吻合。本次实测 `ls` 报 43 字节，`cat` 输出 42 字符 + 换行 = 43，两者一致 → 证明读到的是完整文件而非被截断/被过滤。
4. **环境变量只当线索，不当答案**：`$FLAG` 有值但形如 `not_flag`/`fake`/`test` 时，判定为诱饵，继续找文件。真 flag 的判据是「平台前缀 + 花括号内随机串」（如 UUID 形态的 8-4-4-4-12），`not_flag` 没有花括号结构，一眼可排除。
5. **兜底枚举**（`/flag` 不存在时）：`ls -la /flag* /root/flag* /home/*/flag* 2>/dev/null; find / -maxdepth 3 -name '*flag*' 2>/dev/null`。`/root` 常 `Permission denied`，但 `/flag` 一般 644 全局可读，**不需要提权**。
6. **确认附件即靶机二进制**（顺手做，成本为零）：`ls -la /pwn` 的字节数与本地附件一致（本次 16608 = 16608）→ 静态分析结论可直接用于远程。

## 证据
- `echo "FLAG=$FLAG"` → `FLAG=not_flag`（无花括号、无随机串，判定诱饵）。
- `ls -la /` → `-rw-r--r-- 1 root root 43 ... flag`。
- `cat /flag` → 42 字符 + 换行 = 43 字节，与 `ls` 尺寸吻合。
- `ls -la /pwn` → `-rwxr-x--- 1 root ctf 16608`，与本地附件 16608 字节一致。
- 反证：若真 flag 在环境变量里，`ls -la /` 不会出现 43 字节的 `flag` 文件；两者同时存在时，文件才是权威来源。

## 坑
- **别把 `$FLAG` 当唯一来源**：出题人常故意把环境变量设成 `not_flag` 来筛掉「只 echo 环境变量」的解法；提交假值会浪费一次 attempt（部分平台有尝试次数限制）。
- **别用 `&&` 串命令**：`cat /flag && echo ok` 在 `/flag` 不存在时整条链断掉，你会误判「shell 没响应」。
- **别在拿到 shell 后立刻去提权**：`/root` 不可读是常态，但 flag 文件通常 644 放在 `/`，提权是多余动作。
- **别只发一条 `cat /flag` 就结束**：没有 `ls` 的尺寸证据，无法证明读到的是完整文件；也没有 `id` 证明 shell 真实（有些题是模拟 shell）。
- **交互式 shell 每次发送都可能超时/丢回显**：把「探测 + 读取 + 哨兵」压进一条命令，减少往返次数；若某次返回空，先重发同一条而不是换思路（本次复核节点连续多次空回显，但侦察节点同一 payload 一次成功，说明是投递侧抖动而非靶机故障）。

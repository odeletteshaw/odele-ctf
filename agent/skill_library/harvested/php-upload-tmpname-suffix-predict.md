---
id: php-upload-tmpname-suffix-predict
name: PHP 上传临时文件名预测：后缀是 full32 % 62，不是 RAND_RANGE 也不是默认 mt_rand()
description: LFI+mt_rand 题里预测 /tmp/phpXXXXXX 后缀：必须用 mt_rand(0,0xffffffff)%62 配 62 字符集，另三种常见写法全错；附种子搜索的沙箱超时与负下界坑。
tags: [web, crypto, harvested]
stage: search
domain: [web, crypto]
phase: expert
source: harvested
imported_at: 2026-12-02
---

# PHP 上传临时文件名预测：后缀是 full32 % 62，不是 RAND_RANGE 也不是默认 mt_rand()

## 触发信号
- 题面出现「文件包含」「是不是真的随机」，并给出 `php_mt_seed` 链接 → LFI + 上传临时文件路径预测。
- 应用有上传点（任意文件即可，内容不重要），同时有 `include`/`require` 可控参数。
- 需要猜 `/tmp/phpXXXXXX` 的 6 位后缀才能包含到刚上传的临时文件。

## 核心事实（本地 PHP 8.5.12 实测，务必自己复验）
PHP 上传临时文件名 = `php` + 6 个字符，字符集**62 个、大小写敏感、顺序固定**：
```
0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ
```
（`0-9` 在前，然后小写，然后大写。只枚举 `[a-z0-9]` 或 `[0-9a-f]` 是第一个大坑。）

**后缀的取值算法**：`php_open_temporary_file()` 用 `php_mt_rand_range(0,61)`，而实测等价于
**`mt_rand(0, 0xffffffff) % 62`**（即先取完整 32 位输出，再对 62 取模）。

四种「看起来都合理」的写法给出**四个不同结果**，只有一种对（seed=1234567）：
| 写法 | 结果 |
|---|---|
| `mt_rand() % 62`（默认值，已右移 1 位） | `phpLXwDSV` ✗ |
| `(int)(mt_rand()*62/2147483648)`（RAND_RANGE on default） | `phpes0m1V` ✗ |
| `(int)(mt_rand(0,0xffffffff)*62/4294967296)`（RAND_RANGE on full32） | `phpes0m1V` ✗ |
| **`mt_rand(0,0xffffffff) % 62`** | **`phpxV2gLQ`** ✓ |

交叉验证：`mt_rand(0,61)` 与 `mt_rand(0,0xffffffff)%62` 连续 20 次抽样**完全一致**（YES），
而 `mt_rand()%62` 与 `RAND_RANGE(full32)` 均不一致。所以直接用 `mt_rand(0,61)` 建模也是对的。

## 步骤
1. **先本地复验语义**（别凭记忆，PHP 版本差异大）：
   ```php
   <?php
   $cs="0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ";
   mt_srand(1234567);
   $s=""; for($i=0;$i<6;$i++) $s.=$cs[mt_rand(0,0xffffffff)%62];
   echo "php$s\n";   // 期望 phpxV2gLQ
   ```
2. **拿一个已观测的 mt_rand 输出**（页面回显的随机数/文件名/token），按 `mt_rand()` 的 `>>1` 语义处理低位歧义（见「PHP mt_rand 种子恢复」卡）。
3. **搜种子**：写 C 实现 `init_genrand → twist → temper`，对每个候选 seed 生成 6 个 `temper(mt[i])`，比对 `CS[r%62]`。实测吞吐 **~6.6M seeds/s**（clang -O3）。
4. **限定种子窗口**：种子多为 `time()`，用「观测时刻 ± 窗口」搜索。实测 ±1 小时 = 0.02s，±1 天 = 0.33s，完全够用。
5. **回放自证**：用真实 PHP `mt_srand(seed)` 重放 6 次，确认后缀逐字符相等，再拼 `/tmp/phpXXXXXX`。
6. **抢时间窗**：临时文件在**整个脚本执行期间存在**，`php_request_shutdown` 时才 `unlink`。所以让上传请求「不结束」（大 body 慢速发送 / 服务端 sleep），同时并发发包含请求，比盲猜竞态稳得多。

## 证据
```
PHP 8.5.12:
  mt_srand(1234567) -> mt_rand(0,0xffffffff) = 1018032531,1997911679,32849524,1557424454,85170501,3999700962
  full32 % 62 == mt_rand(0,61) ? YES
  default % 62 == mt_rand(0,61) ? NO
  RAND_RANGE(full32) == mt_rand(0,61) ? NO
  seed=1234567 -> phpxV2gLQ ; seed=74565 -> phpcEXz8w ; seed=42 -> phpOHKeEN
C 暴力器: 窗口 [1234000,1235000] -> SEED=1234567 (0.005s)
         窗口 ±86400 -> SEED=1234567 (0.33s)
临时文件生命周期: exists_during=YES readable_during=YES / exists_after_unlink=NO
```

## 坑
- **别用默认 `mt_rand()%62`**：默认值已右移 1 位，低位丢失，后缀必然错。这是本题最容易卡死的地方——种子搜对了、后缀算错了，包含永远 404。
- **别用 RAND_RANGE 公式**：`(n*(max-min+1))/(RAND_MAX+1)` 在这里**不成立**，实测与 `mt_rand(0,61)` 不符。直接用 `%62`。
- **字符集是 62 个且大小写混合**：漏掉大写字母会让搜索空间错位，永远搜不到。
- **全 2^32 扫描会被沙箱杀掉**：实测 `rc=-24`（SIGXCPU）在 15s 处，**stdout 为空**——看起来像「没找到」，其实是**被杀了**。看到「跑满 15s 且无输出」先怀疑超时，别下「种子空间太大」的结论。改用时间窗口或分片。
- **负下界会静默返回 NONE**：`strtoull("-1357433")` 回绕成巨大值，导致 `lo > hi`、循环一次都不跑、瞬间打印 `NONE`。窗口搜索时把 `lo` 钳到 0。
- **`upload_tmp_dir` 默认空** → 回退 `sys_get_temp_dir()`（Linux 通常 `/tmp`）。若容器改过该配置，`/tmp/php*` 会包含失败；有 `phpinfo` 就先读这一行。
- **不同进程的 mt_rand 状态不共享**：若另有一个 TCP 端口给随机数，先确认它与 Web 是同一进程，否则观测值对 Web 侧无用。

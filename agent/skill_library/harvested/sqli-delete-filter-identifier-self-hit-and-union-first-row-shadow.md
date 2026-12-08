---
id: sqli-delete-filter-identifier-self-hit-and-union-first-row-shadow
name: 删除型 SQLi 过滤：列名/标识符自身含被删子串（password→passwd）与 union 首行遮蔽
description: 删除型关键字过滤下，目标列名/表名自身含被删子串会被静默改写（password→passwd 报 Unknown column）；且原查询先返回一行时 PHP 只取首行，union 行被遮蔽，需用不存在的用户名让首行为空。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 删除型 SQLi 过滤：列名/标识符自身含被删子串（password→passwd）与 union 首行遮蔽

## 触发信号
- 已确认过滤是「删除型」（`str_replace`/`preg_replace` 把关键字删掉，而非拦截），双写 `oorr`/`ununionion`/`seselectlect` 已能还原。
- 但 dump 数据时出现两类「看起来像绕过失败」的现象：
  1. 报错 `Unknown column 'passwd' in 'field list'`（或 `Table 'xxx.flflagag' doesn't exist` 这类名字被改写的报错）——你明明写的是 `password`。
  2. union 查询语法正确、无报错，但页面回显的仍是**原查询那一行**（如 `Hello admin！`），union 的结果完全不出现。

## 根因
1. **标识符自身命中过滤规则**：过滤规则是大小写不敏感的子串删除，`or` 规则会把 `passw`+`or`+`d` 里的 `or` 吃掉 → `passwd`。同理 `information_schema`→`infmation_schema`、`order`→`der`、`from`/`where` 若在规则里也要双写。**过滤不区分「关键字」与「标识符/列名」**，任何含被删子串的字符串都会被改写。
2. **首行遮蔽**：`SELECT ... WHERE username='<inj>' and password='...'` 在注入前先匹配到真实行（如 admin），PHP 用 `fetch_row()`/`fetch_assoc()` 只取**第一行**。union 追加的行排在后面，永远不被读取。语法没错、数据也在，就是看不到。

## 步骤
1. **先做「标识符自检」**：把要用的每个列名/表名/函数名过一遍过滤规则，凡是含 `or`/`and`/`union`/`select`/`from`/`where` 等被删子串的，一律双写后再用：
   - `password` → `passwoorrd`
   - `information_schema` → `infoorrmation_schema`
   - `order by` → 改用 `group by`，或写 `oorrder by`
   - 表名/库名同理（`b4bsql` 这类不含关键字的可原样用）。
2. **用报错文本反推被改写后的名字**：`Unknown column 'passwd'` 直接告诉你服务器实际收到的标识符，据此决定双写位置，不要盲试。
3. **让首行为空**：把注入点的用户名换成一个**必然不存在的值**（如 `zzz'`），使原查询返回 0 行，union 行成为第一行：
   ```
   zzz' ununionion seselectlect 1,group_concat(...),3 frfromom <db>.<table>#
   ```
   若仍被遮蔽，可加 `limit 0,1` 或把 union 结果放在第 1 列（回显位）并确认回显位编号。
4. **一次只改一个变量**：先修标识符（消除 Unknown column），再修首行遮蔽（换不存在用户名）。两个问题同时存在时，报错消失但数据仍不出现，容易误判成「union 被二次拦截」。

## 证据
- 写 `password` 时 dump 报 `Unknown column 'passwd'`；改成 `passwoorrd` 后同一 payload 正常返回数据 → 证明是过滤改写标识符，不是列不存在。
- 用 `admin'` 作前缀时 union 行不出现（回显仍是 admin 行）；换成 `zzz'` 后立刻回显 `group_concat` 结果 → 证明是首行遮蔽。
- 侦察阶段 `flflagag` 报 `Table 'geek.flflagag' doesn't exist` 说明 `flag` 本身不在黑名单，但**任何**含被删子串的名字都会被改写，需逐个核对。

## 坑
- **别把 `Unknown column` 当成「列名猜错」**：先看报错里的名字是不是你发送名字的「被删版」，是则双写，不要换列名去猜。
- **别把「union 无回显」当成 union 被 ban**：语法正确 + 无报错 + 回显原行 = 首行遮蔽，换不存在用户名即可，不要转去报错注入或盲注。
- **双写要成对**：`passwoorrd` 删一次 `or` 得 `password`；写成 `passworrd` 会得到 `passwrd`。双写必须让被删子串出现两次且相邻。
- **`group_concat` 默认 1024 字节上限**，大表 dump 前先 `select @@group_concat_max_len` 或分批 `limit`。
- 回显位要先用 `ununionion seselectlect 1,2,3` 定位（哪个数字出现在 `Hello`/`password is` 位置），再决定把 `group_concat` 放第几列。

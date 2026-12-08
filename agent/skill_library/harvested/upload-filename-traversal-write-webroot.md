---
id: upload-filename-traversal-write-webroot
name: 上传文件名 ../ 穿越写 web 根：回显 basename 但落盘用原始名，直接 GET 读回
description: 上传点回显 uploads/<basename> 但 move_uploaded_file 用的是原始 filename，传 ../x.txt 即写到 web 根，随后 GET /x.txt 直接读回；同时用「回显路径 vs 实际落盘路径」差异判定穿越是否生效。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-04
---

# 上传文件名 ../ 穿越写 web 根：回显 basename 但落盘用原始名，直接 GET 读回

## 触发信号
- 上传成功回显形如 `upload success,file in uploads/<name>`，但**紧接着 GET `/uploads/<name>` 一律 404**（连 `.txt` 也 404）——说明回显的路径不是文件真实落点，或该目录不被 web 服务。
- 上传目录 `/uploads/` 返回 **403**（目录存在、禁列），而 `/uploads/<刚传的文件>` 404 → 文件不在那里。
- 服务端是 PHP + Apache，`move_uploaded_file($_FILES['file']['tmp_name'], 'uploads/'.$name)` 这类「前缀 + 用户文件名」拼接。
- 题面/报错提示某个固定文件名（如 `testfile.txt`）在 web 根，且脚本里有 `unlink('testfile.txt')` 之类**相对路径**删除。

## 步骤
1. **先做基线**：传一个普通名 `a.txt`，立刻 GET `/uploads/a.txt`。若 404，别急着上竞态——先怀疑「落盘路径 ≠ 回显路径」。
2. **用穿越名试探**：multipart 的 `filename` 直接写 `../a.txt`（不要 URL 编码，multipart 里是原始字节）。
   - 回显仍是 `uploads/a.txt`（因为回显常对名字做了 `basename()` 或只是字符串拼接展示）→ **回显不可信**，必须用 GET 验证真实落点。
3. **按 web 根逐个 GET 验证**：`GET /a.txt`、`GET /a.txt%20`、`GET /uploads/a.txt`。命中 200 且内容 = 上传内容 → 穿越生效，文件落在 web 根。
4. **升级为读目标文件**：把 filename 换成目标文件名本身（如 `../testfile.txt`），内容随便（`hello`）。若服务端随后 `unlink('testfile.txt')` 用的是**相对 CWD** 的路径而 CWD 不是 web 根，删除会失败（响应里出现 `Warning: unlink(testfile.txt): No such file or directory ... on line N`），web 根下的文件**存活**。
5. **直接 GET 目标**：`GET /testfile.txt` → 200 返回内容（flag）。
6. 若目标文件本来就有内容且不想覆盖，可先 `GET /testfile.txt` 试读；覆盖只是为了让「写 → 读」链路自证。

## 证据
- 基线：`POST filename=a.txt` → `upload success,file in uploads/a.txt`；`GET /uploads/a.txt` → 404（Apache 404 页）。
- 穿越：`POST filename=../testfile.txt` → 回显 `upload success,file in uploads/testfile.txt`（回显被 basename 化），但 `GET /testfile.txt` → **200 + 内容**，`GET /uploads/testfile.txt` → 404。
- 删除失败佐证：`.php` 分支响应含 `Warning: unlink(testfile.txt): No such file or directory in /var/www/html/upload_file.php on line 17` —— 说明脚本删的是 CWD 相对路径，与 web 根下的真实文件不是同一个 inode。

## 坑
- **回显路径是陷阱**：`uploads/<basename>` 只是展示，`move_uploaded_file` 的第二个参数若直接拼原始 `$_FILES['file']['name']`，`../` 会生效。别因为回显「看起来被清洗了」就放弃穿越。
- **别一上来就做竞态**：题面文案（"you are too slow, please continue to upload php"）会把人引向 TOCTOU 抢执行；但若上传文件**任何扩展名都 404**，窗口根本不存在，先证伪「文件是否落盘/落在哪」再谈竞态。
- **`unlink` 的相对路径 ≠ web 根**：PHP-FPM/Apache 的 CWD 常是脚本目录，但若脚本被 include 或 CWD 被改，`unlink('testfile.txt')` 会失败并打 Warning——这个 Warning 本身就是「文件没被删」的强证据，看到它就该直接 GET 目标文件。
- **multipart filename 不要 URL 编码**：`%2e%2e%2f` 会被当成字面文件名；要发原始 `../`。用 `http_request` 的 `files[].filename` 字段即可。
- **`basename()` 与 `pathinfo()` 的差异**：若服务端用 `basename()` 清洗，穿越会失效；此时改试 `filename="..%2ftestfile.txt"`（若中间层解码）或 `filename="....//testfile.txt"`（部分实现只删一次 `../`）。

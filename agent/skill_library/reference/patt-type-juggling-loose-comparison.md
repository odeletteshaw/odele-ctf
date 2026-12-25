---
id: patt-type-juggling-loose-comparison
name: Type Juggling — Loose Comparison
description: * **Loose** comparison: using `== or !=` : both variables have "the same value".
tags: [web, payloadsallthethings, type-juggling, php-loose-comparison, magic-hash]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:Type Juggling/README.md
---

## Loose Comparison

> PHP type juggling vulnerabilities arise when loose comparison (== or !=) is employed instead of strict comparison (=== or !==) in an area where the attacker can control one of the variables being compared. This vulnerability can result in the application returning an unintended answer to the true or false statement, and can lead to severe authorization and/or authentication bugs.

* **Loose** comparison: using `== or !=` : both variables have "the same value".
* **Strict** comparison: using `=== or !==` : both variables have "the same type and the same value".

### True Statements

| Statement                       | Output                           |
| ------------------------------- | :------------------------------: |
| `'0010e2'   == '1e3'`           | true                             |
| `'0xABCdef' == ' 0xABCdef'`     | true (PHP 5.0) / false (PHP 7.0) |
| `'0xABCdef' == '     0xABCdef'` | true (PHP 5.0) / false (PHP 7.0) |
| `'0x01'     == 1`               | true (PHP 5.0) / false (PHP 7.0) |
| `'0x1234Ab' == '1193131'`       | true (PHP 5.0) / false (PHP 7.0) |
| `'123'  == 123`                 | true                             |
| `'123a' == 123`                 | true                             |
| `'abc'  == 0`                   | true                             |
| `'' == 0 == false == NULL`      | true                             |
| `'' == 0`                       | true                             |
| `0  == false`                   | true                             |
| `false == NULL`                 | true                             |
| `NULL == ''`                    | true                             |

> PHP8 won't try to cast string into numbers anymore, thanks to the Saner string to number comparisons RFC, meaning that collision with hashes starting with 0e and the likes are finally a thing of the past! The Consistent type errors for internal functions RFC will prevent things like `0 == strcmp($_GET['username'], $password)` bypasses, since strcmp won't return null and spit a warning any longer, but will throw a proper exception instead.


Loose Type comparisons occurs in many languages:

* [MariaDB](https://github.com/Hakumarachi/Loose-Compare-Tables/tree/master/results/Mariadb)
* [MySQL](https://github.com/Hakumarachi/Loose-Compare-Tables/tree/master/results/Mysql)
* [NodeJS](https://github.com/Hakumarachi/Loose-Compare-Tables/tree/master/results/NodeJS)
* [PHP](https://github.com/Hakumarachi/Loose-Compare-Tables/tree/master/results/PHP)
* [Perl](https://github.com/Hakumarachi/Loose-Compare-Tables/tree/master/results/Perl)
* [Postgres](https://github.com/Hakumarachi/Loose-Compare-Tables/tree/master/results/Postgres)
* [Python](https://github.com/Hakumarachi/Loose-Compare-Tables/tree/master/results/Python)
* [SQLite](https://github.com/Hakumarachi/Loose-Compare-Tables/tree/master/results/SQLite/2.6.0)

### NULL Statements

| Function | Statement             | Output |
| -------- | --------------------- | :----: |
| sha1     | `var_dump(sha1([]));` | NULL   |
| md5      | `var_dump(md5([]));`  | NULL   |

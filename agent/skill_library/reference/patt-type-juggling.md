---
id: patt-type-juggling
name: Type Juggling
description: PHP is a loosely typed language, which means it tries to predict the programmer's intent and automatically converts variables to different types whenever it see
tags: [web, payloadsallthethings, type-juggling, php-loose-comparison, magic-hash]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:Type Juggling/README.md
---

# Type Juggling

> PHP is a loosely typed language, which means it tries to predict the programmer's intent and automatically converts variables to different types whenever it seems necessary. For example, a string containing only numbers can be treated as an integer or a float. However, this automatic conversion (or type juggling) can lead to unexpected results, especially when comparing variables using the '==' operator, which only checks for value equality (loose comparison), not type and value equality (strict comparison).

## Summary

* [Loose Comparison](#loose-comparison)
    * [True Statements](#true-statements)
    * [NULL Statements](#null-statements)
    * [Loose Comparison](#loose-comparison)
* [Magic Hashes](#magic-hashes)
* [Methodology](#methodology)
* [Labs](#labs)
* [References](#references)

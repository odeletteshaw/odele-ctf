---
id: patt-insecure-randomness-mt_rand
name: Insecure Randomness — mt_rand
description: Breaking mt_rand() with two output values and no bruteforce.
tags: [web, payloadsallthethings, randomness, prng, predictable-random]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:Insecure Randomness/README.md
---

## mt_rand

Breaking mt_rand() with two output values and no bruteforce.

* [ambionics/mt_rand-reverse](https://github.com/ambionics/mt_rand-reverse) - Script to recover mt_rand()'s seed with only two outputs and without any bruteforce.

```ps1
./display_mt_rand.php 12345678 123
712530069 674417379

./reverse_mt_rand.py 712530069 674417379 123 1
```

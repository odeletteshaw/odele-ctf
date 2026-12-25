---
id: patt-insecure-randomness-methodology
name: Insecure Randomness — Methodology
description: Insecure randomness arises when the source of randomness or the method of generating random values is not sufficiently unpredictable. This can lead to predictab
tags: [web, payloadsallthethings, randomness, prng, predictable-random]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:Insecure Randomness/README.md
---

## Methodology

Insecure randomness arises when the source of randomness or the method of generating random values is not sufficiently unpredictable. This can lead to predictable outputs, which can be exploited by attackers. Below, we examine common methods that are prone to insecure randomness, including time-based seeds, GUIDs, UUIDs, MongoDB ObjectIds, and the `uniqid()` function.

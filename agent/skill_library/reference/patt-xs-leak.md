---
id: patt-xs-leak
name: XS-Leak
description: Cross-Site Leaks (XS-Leaks) are side-channel vulnerabilities allowing attackers to infer sensitive information from a target origin without reading the response
tags: [web, payloadsallthethings, xs-leak, xsleak, side-channel]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:XS-Leak/README.md
---

# XS-Leak

> Cross-Site Leaks (XS-Leaks) are side-channel vulnerabilities allowing attackers to infer sensitive information from a target origin without reading the response body. They exploit browser behaviors, timing differences, and observable side effects rather than traditional XSS data exfiltration.

## Summary

* [Tools](#tools)
* [Methodology](#methodology)
    * [Attack Primitives](#attack-primitives)
    * [XS-Search](#xs-search)
* [Cross-site Oracles](#cross-site-oracles)
    * [Timing Attacks](#timing-attacks)
    * [Frame Counting](#frame-counting)
    * [Cache Probing](#cache-probing)
    * [Known Oracles](#known-oracles)
* [Labs](#labs)
* [References](#references)

## Tools

* [RUB-NDS/xsinator.com](https://github.com/RUB-NDS/xsinator.com) - XS-Leak Browser Test Suite.
* [RUB-NDS/AutoLeak](https://github.com/RUB-NDS/AutoLeak) - Find XS-Leaks in the browser by diffing DOM-Graphs in two states.

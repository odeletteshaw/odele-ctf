---
id: patt-web-cache-deception-detecting-web-cache-deception
name: Web Cache Deception — Detecting Web Cache Deception
description: 1. Detecting delimiter discrepancies: `/path/<dynamic-resource>;<static-resource>`
tags: [web, payloadsallthethings, web-cache, cache-deception, wcd]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:Web Cache Deception/README.md
---

## Detecting Web Cache Deception

1. Detecting delimiter discrepancies: `/path/<dynamic-resource>;<static-resource>`
   * For example: `/settings/profile;script.js`
   * If the origin server uses `;` as a delimiter but the cache isn't
   * The cache interprets the path as: `/settings/profile;script.js`
   * The origin server interprets the path as: `/settings/profile`
   * For more delimiter characters: see [Web cache deception lab delimiter list](https://portswigger.net/web-security/web-cache-deception/wcd-lab-delimiter-list)
2. Detecting normalization: `/wcd/..%2fprofile`
   * If the origin server resolved the path traversal sequence but the cache isn't
   * The cache interprets the path as: `/wcd/..%2fprofile`
   * The origin server interprets the path as: `/profile`

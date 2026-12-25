---
id: patt-xs-leak-methodology
name: XS-Leak — Methodology
description: Unlike classic CORS or XSS attacks, XS-Leaks rely on observable browser behavior:
tags: [web, payloadsallthethings, xs-leak, xsleak, side-channel]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:XS-Leak/README.md
---

## Methodology

### Attack Primitives

Unlike classic CORS or XSS attacks, XS-Leaks rely on observable browser behavior:

| Primitive   | Leaks                      |
| ----------- | -------------------------- |
| Timing      | Resource size / complexity |
| Frame count | Content differences        |
| Errors      | Access control decisions   |
| Cache       | Previous visits            |
| Navigation  | Auth state                 |
| Rendering   | Text length                |

### XS-Search

XS-Search attacks abuse Query-Based Search Systems to leak user information. By measuring the side effects of a search query (e.g., response time, frame count, or error events), an attacker can infer whether a search returned results or not. This boolean oracle can be used to brute-force sensitive data character by character.

**Examples**:

* Opening 50 tabs and use the timing difference from an iframe CSP violation in the search results page to bruteforce the flag character by character.

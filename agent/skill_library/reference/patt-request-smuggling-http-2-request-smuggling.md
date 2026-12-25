---
id: patt-request-smuggling-http-2-request-smuggling
name: Request Smuggling — HTTP/2 Request Smuggling
description: HTTP/2 request smuggling can occur if a machine converts your HTTP/2 request to HTTP/1.1, and you can smuggle an invalid content-length header, transfer-encodin
tags: [web, payloadsallthethings, request-smuggling, http-request-smuggling, cl-te, te-cl]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:Request Smuggling/README.md
---

## HTTP/2 Request Smuggling

HTTP/2 request smuggling can occur if a machine converts your HTTP/2 request to HTTP/1.1, and you can smuggle an invalid content-length header, transfer-encoding header or new lines (CRLF) into the translated request. HTTP/2 request smuggling can also occur in a GET request, if you can hide an HTTP/1.1 request inside an HTTP/2 header

```ps1
:method GET
:path /
:authority www.example.com
header ignored\r\n\r\nGET / HTTP/1.1\r\nHost: www.example.com
```

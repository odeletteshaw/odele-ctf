---
id: patt-headless-browser-headless-commands
name: Headless Browser — Headless Commands
description: Example of headless browsers commands:
tags: [web, payloadsallthethings, headless, puppeteer, phantomjs]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:Headless Browser/README.md
---

## Headless Commands

Example of headless browsers commands:

* Google Chrome

    ```ps1
    google-chrome --headless[=(new|old)] --print-to-pdf https://www.google.com
    ```

* Mozilla Firefox

    ```ps1
    firefox --screenshot https://www.google.com
    ```

* Microsoft Edge

    ```ps1
    "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" --headless --disable-gpu --window-size=1280,720 --screenshot="C:\tmp\screen.png" "https://google.com"
    ```

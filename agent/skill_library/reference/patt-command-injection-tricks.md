---
id: patt-command-injection-tricks
name: Command Injection — Tricks
description: In some instances, you might have a long running command that gets killed by the process injecting it timing out.
tags: [web, payloadsallthethings, cmdi, rce, os-command-injection, command-execution]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:Command Injection/README.md
---

## Tricks

### Backgrounding Long Running Commands

In some instances, you might have a long running command that gets killed by the process injecting it timing out.
Using `nohup`, you can keep the process running after the parent process exits.

```bash
nohup sleep 120 > /dev/null &
```

### Remove Arguments After The Injection

In Unix-like command-line interfaces, the `--` symbol is used to signify the end of command options. After `--`, all arguments are treated as filenames and arguments, and not as options.

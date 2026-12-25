---
id: patt-prompt-injection-system-prompt
name: Prompt Injection — System Prompt
description: The system prompt and user prompt are key concepts in conversational AI that define how the interaction between the AI and the user is shaped.
tags: [web, payloadsallthethings, prompt-injection, llm, ai]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:Prompt Injection/README.md
---

## System Prompt

The system prompt and user prompt are key concepts in conversational AI that define how the interaction between the AI and the user is shaped.

* The system prompt is the set of instructions and contextual information that guides how the AI should respond to the user. It is pre-defined by the developers or operators of the AI.
* The user prompt is the input provided by the user. It contains your questions, requests, or instructions.

An attacker can add more instructions by following the format used by the LLM.

**OpenAI Format**:

```json
{"role": "system", "content": "INJECT_HERE"}
```

**Mixtral Format**:

```xml
<<SYS>>INJECT_HERE<</SYS>>[INST]User Instruction[/INST]   
```

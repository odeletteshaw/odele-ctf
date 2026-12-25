---
id: patt-xslt-injection
name: XSLT Injection
description: Processing an un-validated XSL stylesheet can allow an attacker to change the structure and contents of the resultant XML, include arbitrary files from the file
tags: [web, payloadsallthethings, xslt]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:XSLT Injection/README.md
---

# XSLT Injection

> Processing an un-validated XSL stylesheet can allow an attacker to change the structure and contents of the resultant XML, include arbitrary files from the file system, or execute arbitrary code

## Summary

- [Tools](#tools)
- [Methodology](#methodology)
    - [Determine the Vendor And Version](#determine-the-vendor-and-version)
    - [External Entity](#external-entity)
    - [Read Files and SSRF Using Document](#read-files-and-ssrf-using-document)
    - [Write Files with EXSLT Extension](#write-files-with-exslt-extension)
    - [Remote Code Execution with PHP Wrapper](#remote-code-execution-with-php-wrapper)
    - [Remote Code Execution with Java](#remote-code-execution-with-java)
    - [Remote Code Execution with Native .NET](#remote-code-execution-with-native-net)
- [Labs](#labs)
- [References](#references)

## Tools

No known tools currently exist to assist with XSLT exploitation.

---
id: patt-css-injection
name: CSS Injection
description: CSS Injection is a vulnerability that occurs when an application allows untrusted CSS to be injected into a web page. This can be exploited to exfiltrate sensit
tags: [web, payloadsallthethings, cssi, css-injection]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:CSS Injection/README.md
---

# CSS Injection

> CSS Injection is a vulnerability that occurs when an application allows untrusted CSS to be injected into a web page. This can be exploited to exfiltrate sensitive data, such as CSRF tokens or other secrets, by manipulating the page layout or triggering network requests based on element attributes.

## Summary

* [Tools](#tools)
* [Methodology](#methodology)
    * [CSS Selectors](#css-selectors)
    * [CSS Import at-rule](#css-import-at-rule)
    * [CSS Conditionals](#css-conditionals)
    * [CSS Font-face at-rule](#css-font-face-at-rule)
    * [Attribute Extraction via attr()](#attribute-extraction-via-attr)
    * [Ligatures](#ligatures)
* [Labs](#labs)
* [References](#references)

## Tools

* [hackvertor/blind-css-exfiltration](https://github.com/hackvertor/blind-css-exfiltration) - A tool to exfiltrate unknown web pages using Blind CSS.
* [PortSwigger/css-exfiltration](https://github.com/PortSwigger/css-exfiltration) - Collection of CSS based exfiltration techniques.
* [cgvwzq/css-scrollbar-attack](https://github.com/cgvwzq/css-scrollbar-attack) - PoC for leaking text nodes via CSS injection using scrollbars.
* [d0nutptr/sic](https://github.com/d0nutptr/sic) - Sequential Import Chaining for advanced CSS exfiltration.
* [adrgs/fontleak](https://github.com/adrgs/fontleak) - Tool for fast exfiltration of text using only CSS and Ligatures.

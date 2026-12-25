---
id: patt-xss-injection
name: Cross Site Scripting
description: Cross-site scripting (XSS) is a type of computer security vulnerability typically found in web applications. XSS enables attackers to inject client-side scripts
tags: [web, payloadsallthethings, xss, script-injection]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:XSS Injection/README.md
---

# Cross Site Scripting

> Cross-site scripting (XSS) is a type of computer security vulnerability typically found in web applications. XSS enables attackers to inject client-side scripts into web pages viewed by other users.

## Summary

- [Methodology](#methodology)
- [Proof of Concept](#proof-of-concept)
    - [Data Grabber](#data-grabber)
    - [CORS](#cors)
    - [UI Redressing](#ui-redressing)
    - [Javascript Keylogger](#javascript-keylogger)
    - [Other Ways](#other-ways)
- [Identify an XSS Endpoint](#identify-an-xss-endpoint)
    - [Tools](#tools)
- [XSS in HTML/Applications](#xss-in-htmlapplications)
    - [Common Payloads](#common-payloads)
    - [XSS using HTML5 tags](#xss-using-html5-tags)
    - [XSS using a Remote JS](#xss-using-a-remote-js)
    - [XSS in Hidden Input](#xss-in-hidden-input)
    - [XSS in Uppercase Output](#xss-in-uppercase-output)
    - [DOM Based XSS](#dom-based-xss)
    - [XSS in JS Context](#xss-in-js-context)
- [XSS in Wrappers for URI](#xss-in-wrappers-for-uri)
    - [Wrapper javascript:](#wrapper-javascript)
    - [Wrapper data:](#wrapper-data)
    - [Wrapper vbscript:](#wrapper-vbscript)
- [XSS in Files](#xss-in-files)
    - [XSS in XML](#xss-in-xml)
    - [XSS in SVG](#xss-in-svg)
    - [XSS in Markdown](#xss-in-markdown)
    - [XSS in CSS](#xss-in-css)
- [XSS in PostMessage](#xss-in-postmessage)
- [Blind XSS](#blind-xss)
    - [XSS Hunter](#xss-hunter)
    - [Other Blind XSS tools](#other-blind-xss-tools)
    - [Blind XSS endpoint](#blind-xss-endpoint)
    - [Tips](#tips)
- [Mutated XSS](#mutated-xss)
- [Labs](#labs)
- [References](#references)

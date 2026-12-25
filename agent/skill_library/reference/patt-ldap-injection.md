---
id: patt-ldap-injection
name: LDAP Injection
description: LDAP Injection is an attack used to exploit web based applications that construct LDAP statements based on user input. When an application fails to properly san
tags: [web, payloadsallthethings, ldap, ldapi]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:LDAP Injection/README.md
---

# LDAP Injection

> LDAP Injection is an attack used to exploit web based applications that construct LDAP statements based on user input. When an application fails to properly sanitize user input, it's possible to modify LDAP statements using a local proxy.

## Summary

* [Methodology](#methodology)
    * [Authentication Bypass](#authentication-bypass)
    * [Blind Exploitation](#blind-exploitation)
* [Defaults Attributes](#defaults-attributes)
* [Exploiting userPassword Attribute](#exploiting-userpassword-attribute)
* [Scripts](#scripts)
    * [Discover Valid LDAP Fields](#discover-valid-ldap-fields)
    * [Special Blind LDAP Injection](#special-blind-ldap-injection)
* [Labs](#labs)
* [References](#references)

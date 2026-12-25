---
id: patt-encoding-transformations-unicode
name: Encoding Transformations — Unicode
description: Unicode is a universal character encoding standard used to represent text from virtually every writing system in the world. Each character (letters, numbers, sy
tags: [web, payloadsallthethings, encoding, double-encoding]
stage: search
domain: [web]
phase: expert
source: payloadsallthethings:Encoding Transformations/README.md
---

## Unicode

Unicode is a universal character encoding standard used to represent text from virtually every writing system in the world. Each character (letters, numbers, symbols, emojis) is assigned a unique code point (for example, U+0041 for "A"). Unicode encoding formats like UTF-8 and UTF-16 specify how these code points are stored as bytes.

### Unicode Normalization

Unicode normalization is the process of converting Unicode text into a standardized, consistent form so that equivalent characters are represented the same way in memory.

[Unicode Normalization reference table](https://appcheck-ng.com/wp-content/uploads/unicode_normalization.html)

* **NFC** (Normalization Form Canonical Composition): Combines decomposed sequences into precomposed characters where possible.
* **NFD** (Normalization Form Canonical Decomposition): Breaks characters into their decomposed forms (base + combining marks).
* **NFKC** (Normalization Form Compatibility Composition): Like NFC, but also replaces characters with compatibility equivalents (may change appearance/format).
* **NFKD** (Normalization Form Compatibility Decomposition): Like NFD, but also decomposes compatibility characters.

| Character     | Payload               | After Normalization   |
| ------------- | --------------------- | --------------------- |
| `‥` (U+2025)  | `‥/‥/‥/etc/passwd`    | `../../../etc/passwd` |
| `︰` (U+FE30) | `︰/︰/︰/etc/passwd` | `../../../etc/passwd` |
| `＇` (U+FF07) | `＇ or ＇1＇=＇1`     | `' or '1'='1`         |
| `＂` (U+FF02) | `＂ or ＂1＂=＂1`     | `" or "1"="1`         |
| `﹣` (U+FE63) | `admin'﹣﹣`          | `admin'--`            |
| `。` (U+3002) | `domain。com`         | `domain.com`          |
| `／` (U+FF0F) | `／／domain.com`      | `//domain.com`        |
| `＜` (U+FF1C) | `＜img src=a＞`       | `<img src=a/>`        |
| `﹛` (U+FE5B) | `﹛﹛3+3﹜﹜`         | `{{3+3}}`             |
| `［` (U+FF3B) | `［［5+5］］`         | `[[5+5]]`             |
| `＆` (U+FF06) | `＆＆whoami`          | `&&whoami`            |
| `ｐ` (U+FF50) | `shell.ｐʰｐ`         | `shell.php`           |
| `ʰ` (U+02B0)  | `shell.ｐʰｐ`         | `shell.php`           |
| `ª` (U+00AA)  | `ªdmin`               | `admin`               |

```py
import unicodedata
string = "ᴾᵃʸˡᵒᵃᵈˢ𝓐𝓵𝓵𝕋𝕙𝕖𝒯𝒽𝒾𝓃ℊ𝓈"
print ('NFC: ' + unicodedata.normalize('NFC', string))
print ('NFD: ' + unicodedata.normalize('NFD', string))
print ('NFKC: ' + unicodedata.normalize('NFKC', string))
print ('NFKD: ' + unicodedata.normalize('NFKD', string))
```

### Punycode

Punycode is a way to represent Unicode characters (including non-ASCII letters, symbols, and scripts) using only the limited set of ASCII characters (letters, digits, and hyphens).

It's mainly used in the Domain Name System (DNS), which traditionally supports only ASCII. Punycode allows internationalized domain names (IDNs), so that domain names can include characters from many languages by converting them into a safe ASCII form.

| Visible in Browser (IDN support) | Actual ASCII (Punycode) |
| -------------------------------- | ----------------------- |
| раypal.com                       | xn--ypal-43d9g.com      |
| paypal.com                       | paypal.com              |

In MySQL, similar character are treated as equal. This behavior can be abused in Password Reset, Forgot Password, and OAuth Provider sections.

```sql
SELECT 'a' = 'ᵃ';
+-------------+
| 'a' = 'ᵃ'   |
+-------------+
|           1 |
+-------------+
```

This trick works the SQL query uses `COLLATE utf8mb4_0900_as_cs`.

```sql
SELECT 'a' = 'ᵃ' COLLATE utf8mb4_0900_as_cs;
+----------------------------------------+
| 'a' = 'ᵃ' COLLATE utf8mb4_0900_as_cs   |
+----------------------------------------+
|                                      0 |
+----------------------------------------+
```

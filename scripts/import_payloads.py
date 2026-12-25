"""Import PayloadsAllTheThings web payload references into the flat skill library.

Each vuln-type README.md (plus its per-engine / per-language sub-files) becomes a
reference card under `agent/skill_library/reference/`, tagged `web` (so the web
expert / web recon roles bind them via `tag:web`) + `payloadsallthethings` + the
vuln's abbreviation aliases. `stage: search` keeps them out of the already-saturated
index and retrieves them on demand via `search_role_skill`.

A top-level README longer than `SPLIT_THRESHOLD` is split into a thin overview card
(lead + Summary/Tools/detection sections) plus one card per `##` payload section, so
each technique is independently retrievable instead of being buried past a fixed
prefix slice of one giant file.

Usage:
    python scripts/import_payloads.py --source ~/ctf-base/PayloadsAllTheThings [--dry-run]
"""

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIBRARY = ROOT / "agent" / "skill_library"
REFERENCE = LIBRARY / "reference"

# Directories that are not web-payload references (post-exploitation playbooks,
# socials, and the vuln-page template) — excluded wholesale.
SKIP_DIRS = {"_LEARNING_AND_SOCIALS", "_template_vuln", "Methodology and Resources"}
# Root-level meta files (not vuln references).
SKIP_ROOT = {"README.md", "CONTRIBUTING.md", "DISCLAIMER.md", "LICENSE"}

# Category-level abbreviation / synonym aliases for the vuln-type directories. These
# are appended as tags so a search for the standard acronym ("ssti", "ssrf", "csrf",
# "jwt", "idor", "xxe", …) hits the card even though the directory spells the full
# name out — the skill search matches ASCII tokens on word boundaries, so "ssti"
# would otherwise not match "Server Side Template Injection". They apply to *every*
# card under the directory (the README and its per-engine / per-language sub-files).
#
# Engine / language / CVE-specific keywords live in FILE_ALIASES below: putting
# "jinja2" here would tag every SSTI sub-file with it and flatten the ranking between
# the Jinja2 and (say) the Elixir card.
ALIASES: dict[str, list[str]] = {
    "SQL Injection": ["sqli", "sql-injection"],
    "NoSQL Injection": ["nosql", "nosqli", "mongodb"],
    "Server Side Template Injection": ["ssti"],
    "Server Side Request Forgery": ["ssrf"],
    "Cross-Site Request Forgery": ["csrf", "xsrf"],
    "Cross-Site Scripting": ["xss", "script-injection"],
    "XSS Injection": ["xss", "script-injection"],
    "XXE Injection": ["xxe", "xml-external-entity"],
    "Command Injection": ["cmdi", "rce", "os-command-injection", "command-execution"],
    "Server Side Include Injection": ["ssi"],
    "LDAP Injection": ["ldap", "ldapi"],
    "XPATH Injection": ["xpath"],
    "XSLT Injection": ["xslt"],
    "JSON Web Token": ["jwt", "jws", "jwe", "jwk"],
    "Insecure Deserialization": ["deserialization"],
    "Insecure Direct Object References": ["idor"],
    "File Inclusion": ["lfi", "rfi", "php-wrapper", "file-inclusion"],
    "Directory Traversal": ["path-traversal", "directory-traversal", "dotdot", "traversal"],
    "Client Side Path Traversal": ["path-traversal", "cspt", "traversal"],
    "CRLF Injection": ["crlf", "http-response-splitting"],
    "CSS Injection": ["cssi", "css-injection"],
    "CSV Injection": ["csvi", "csv-injection", "formula-injection"],
    "GraphQL Injection": ["graphql", "graphql-introspection"],
    "HTTP Parameter Pollution": ["hpp", "parameter-pollution"],
    "Request Smuggling": ["request-smuggling", "http-request-smuggling", "cl-te", "te-cl"],
    "Mass Assignment": ["mass-assignment", "parameter-binding"],
    "Prototype Pollution": ["prototype-pollution", "proto-pollution"],
    "Open Redirect": ["open-redirect", "redirect"],
    "OAuth Misconfiguration": ["oauth", "oauth2", "openid"],
    "SAML Injection": ["saml", "xml-signature-wrapping"],
    "Type Juggling": ["type-juggling", "php-loose-comparison", "magic-hash"],
    "Race Condition": ["race-condition", "toc", "toctou"],
    "Upload Insecure Files": ["file-upload", "upload", "webshell"],
    "Regular Expression": ["regex", "redos", "regular-expression"],
    "API Key Leaks": ["api-key", "secret-leak", "credentials"],
    "Account Takeover": ["account-takeover", "ato", "password-reset"],
    "Business Logic Errors": ["business-logic", "logic-flaw"],
    "Brute Force Rate Limit": ["brute-force", "rate-limit", "otp-bypass"],
    "Clickjacking": ["clickjacking", "ui-redress"],
    "CORS Misconfiguration": ["cors", "cross-origin-resource-sharing"],
    "DOM Clobbering": ["dom-clobbering", "dom-xss"],
    "DNS Rebinding": ["dns-rebinding", "dns"],
    "Denial of Service": ["dos", "denial-of-service"],
    "Dependency Confusion": ["dependency-confusion", "supply-chain"],
    "Encoding Transformations": ["encoding", "double-encoding"],
    "External Variable Modification": ["evm", "register-globals"],
    "Google Web Toolkit": ["gwt", "google-web-toolkit"],
    "Headless Browser": ["headless", "puppeteer", "phantomjs"],
    "Hidden Parameters": ["hidden-parameters", "parameter-discovery", "hpp"],
    "Insecure Management Interface": ["management-interface", "admin-panel"],
    "Insecure Randomness": ["randomness", "prng", "predictable-random"],
    "Insecure Source Code Management": ["scm", "git-leak", "svn-leak", "ds-store"],
    "Java RMI": ["rmi", "java-rmi", "jrmp"],
    "LaTeX Injection": ["latex", "latex-injection"],
    "ORM Leak": ["orm", "orm-leak", "sqlalchemy"],
    "Prompt Injection": ["prompt-injection", "llm", "ai"],
    "Reverse Proxy Misconfigurations": ["reverse-proxy", "proxy-misconfiguration"],
    "Tabnabbing": ["tabnabbing", "reverse-tabnabbing"],
    "Virtual Hosts": ["virtual-host", "vhost", "host-header"],
    "Web Cache Deception": ["web-cache", "cache-deception", "wcd"],
    "Web Sockets": ["websocket", "ws"],
    "XS-Leak": ["xs-leak", "xsleak", "side-channel"],
    "Zip Slip": ["zip-slip", "archive", "traversal"],
    "CVE Exploits": ["cve"],
}

# Per-file aliases for keywords that belong to a specific engine / language / CVE,
# not to the whole directory. Keyed by (directory name, file stem).
FILE_ALIASES: dict[tuple[str, str], list[str]] = {
    ("Server Side Template Injection", "Python"): ["jinja2", "mako", "django"],
    ("Server Side Template Injection", "PHP"): ["twig", "smarty", "blade"],
    ("Server Side Template Injection", "Java"): ["freemarker", "velocity"],
    ("Server Side Template Injection", "JavaScript"): ["pug", "ejs", "nunjucks", "handlebars"],
    ("Server Side Template Injection", "Ruby"): ["erb", "slim", "haml"],
    ("Server Side Template Injection", "Elixir"): ["eex", "phoenix"],
    ("Server Side Template Injection", "ASP"): ["razor"],
    ("Insecure Deserialization", "Python"): ["pickle", "yaml", "marshal"],
    ("Insecure Deserialization", "PHP"): ["unserialize", "phar"],
    ("Insecure Deserialization", "Java"): ["ysoserial"],
    ("Insecure Deserialization", "Node"): ["node-serialize"],
    ("Insecure Deserialization", "DotNET"): ["binaryformatter", "viewstate"],
    ("Server Side Request Forgery", "SSRF-Advanced-Exploitation"): ["gopher", "ssrf-bypass"],
    ("Server Side Request Forgery", "SSRF-Cloud-Instances"): ["metadata", "cloud-metadata"],
    ("CVE Exploits", "Log4Shell"): ["log4j", "log4shell"],
    ("CVE Exploits", "React2Shell"): ["react2shell"],
    ("File Inclusion", "LFI-to-RCE"): ["lfi-to-rce"],
    ("File Inclusion", "Wrappers"): ["php-wrapper", "php-filter"],
    ("XSS Injection", "4 - CSP Bypass"): ["csp"],
    ("XSS Injection", "5 - XSS in Angular"): ["angular", "angularjs"],
    ("Account Takeover", "mfa-bypass"): ["mfa-bypass", "2fa"],
    ("API Key Leaks", "IIS-Machine-Keys"): ["iis", "machinekey", "viewstate"],
    ("SQL Injection", "MySQL Injection"): ["mysql"],
    ("SQL Injection", "MSSQL Injection"): ["mssql", "sqlserver"],
    ("SQL Injection", "PostgreSQL Injection"): ["postgres", "postgresql"],
    ("SQL Injection", "SQLite Injection"): ["sqlite"],
    ("SQL Injection", "OracleSQL Injection"): ["oracle"],
}

TEXT_EXT = {".md"}
MAX_BYTES = 200_000

# A top-level README longer than this is split into a thin overview card + one card
# per `##` payload section, so `search_role_skill` can retrieve a focused slice
# instead of the fixed prefix of one giant file (which would otherwise cut the deep
# payloads out of reach). Sub-files stay whole — they are already focused.
SPLIT_THRESHOLD = 6000
# Detection / context sections — folded into the overview card, not split out.
META_SECTION_RE = re.compile(
    r"^(summary|tools?|entry\s*point\s*detection|dbms\s*identification|requirements|"
    r"jwt\s*format|detection)$", re.I)
# Link-only / boilerplate sections — dropped entirely.
SKIP_SECTION_RE = re.compile(
    r"^(labs?|references?|credits?|authors?|acknowledgements?|challenge)$", re.I)


def slug(text: str) -> str:
    text = re.sub(r"[^\w一-鿿.-]+", "-", text.strip().lower())
    return re.sub(r"-+", "-", text).strip("-.") or "skill"


def strip_frontmatter(text: str) -> str:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4:].lstrip("\n")
    return text


def title_of(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def desc_of(text: str) -> str:
    """One-line summary: prefer the blockquote tagline, else first prose paragraph."""
    lines = text.splitlines()
    for line in lines:
        s = line.strip()
        if s.startswith(">"):
            tagline = s.lstrip(">").strip()
            if tagline:
                return tagline[:160]
    for line in lines:
        s = line.strip()
        if not s or s.startswith(("#", "```", "|", "!", "[", ">")):
            continue
        if re.match(r"^- ", s):
            continue  # TOC entry like "- [Tools](#tools)"
        return s[:160]
    return ""


def strip_images(text: str) -> str:
    """Drop `![...](...)` image lines — the files live in the source repo, not here."""
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("!"))


def collect(source: Path) -> list[tuple[Path, str]]:
    """Yield (path, top_dir) for every .md to import, in stable order."""
    out: list[tuple[Path, str]] = []
    for top in sorted(source.iterdir()):
        if not top.is_dir() or top.name in SKIP_DIRS or top.name.startswith("."):
            continue
        for path in sorted(top.rglob("*.md")):
            if path.suffix.lower() not in TEXT_EXT:
                continue
            out.append((path, top.name))
    return out


def aliases_for(top_dir: str, path: Path) -> list[str]:
    tags = list(ALIASES.get(top_dir, []))
    tags += FILE_ALIASES.get((top_dir, path.stem), [])
    # de-dup, keep order
    return list(dict.fromkeys(tags))


def card_id(path: Path, source: Path) -> str:
    rel = path.relative_to(source)
    parts = rel.parts
    if parts[-1] == "README.md":
        key = Path(*parts[:-1]) if len(parts) > 1 else Path(parts[0])
    else:
        key = rel.with_suffix("")
    return "patt-" + slug(str(key))


def split_sections(body: str) -> tuple[str, list[tuple[str, str]]]:
    """Split a markdown body at `## ` headings. Returns (lead, [(title, content), …]).

    `### ` (level-3) headings stay inside their parent section — e.g. SQL Injection's
    "Blind Injection" section keeps its "Boolean / Time Based" subsections together."""
    lead: list[str] = []
    sections: list[tuple[str, str]] = []
    cur_title: str | None = None
    cur: list[str] = []
    for line in body.splitlines():
        if line.startswith("## "):
            if cur_title is not None:
                sections.append((cur_title, "\n".join(cur).strip()))
            cur_title = line[3:].strip()
            cur = []
        elif cur_title is None:
            lead.append(line)
        else:
            cur.append(line)
    if cur_title is not None:
        sections.append((cur_title, "\n".join(cur).strip()))
    return "\n".join(lead).strip(), sections


def desc_of_section(title: str, content: str) -> str:
    """First prose line of a section (skipping code fences / tables / TOC)."""
    for line in content.splitlines():
        s = line.strip()
        if not s or s.startswith(("#", "```", "|", "!", "[", ">")):
            continue
        if re.match(r"^- ", s):
            continue
        return s[:160]
    return title


def render_card(skill_id: str, name: str, desc: str, tags: list[str], body: str,
                source_rel: str) -> str:
    return (
        "---\n"
        f"id: {skill_id}\n"
        f"name: {name}\n"
        f"description: {desc}\n"
        f"tags: [{', '.join(tags)}]\n"
        "stage: search\n"
        "domain: [web]\n"
        "phase: expert\n"
        f"source: payloadsallthethings:{source_rel}\n"
        "---\n\n"
        + body.strip() + "\n"
    )


def unique_id(base: str, used: set[str]) -> str:
    skill_id = base
    i = 2
    while skill_id in used:
        skill_id = f"{base}-{i}"
        i += 1
    used.add(skill_id)
    return skill_id


def cards_for(path: Path, source: Path, top_dir: str,
              used: set[str]) -> list[tuple[str, str]]:
    """Return [(id, rendered_markdown), …] for one source file.

    A top-level README over SPLIT_THRESHOLD becomes a thin overview card (lead +
    Summary/Tools/detection sections) plus one card per payload section, so each
    technique is independently retrievable.
    """
    if path.stat().st_size > MAX_BYTES:
        print(f"  ! skip large file: {path}")
        return []
    try:
        raw = path.read_text(errors="replace")
    except OSError as e:
        print(f"  ! skip {path}: {e}")
        return []

    body = strip_images(strip_frontmatter(raw))
    title = title_of(body, path.stem)
    desc = desc_of(body) or path.stem
    base_tags = ["web", "payloadsallthethings"] + aliases_for(top_dir, path)
    rel = str(path.relative_to(source))
    base_id = card_id(path, source)

    is_top_readme = path.name == "README.md" and path.parent.name == top_dir
    if not (is_top_readme and len(body) > SPLIT_THRESHOLD):
        sid = unique_id(base_id, used)
        return [(sid, render_card(sid, title, desc, base_tags, body, rel))]

    lead, sections = split_sections(body)
    overview_parts = [lead] if lead else []
    section_cards: list[tuple[str, str]] = []
    for sec_title, sec_content in sections:
        if SKIP_SECTION_RE.match(sec_title):
            continue
        if META_SECTION_RE.match(sec_title):
            overview_parts.append(f"## {sec_title}\n\n{sec_content}")
            continue
        sec_id = unique_id("patt-" + slug(f"{top_dir}/{sec_title}"), used)
        sec_name = f"{top_dir} — {sec_title}"
        sec_desc = desc_of_section(sec_title, sec_content)
        sec_body = f"## {sec_title}\n\n{sec_content}"
        section_cards.append(
            (sec_id, render_card(sec_id, sec_name, sec_desc, base_tags, sec_body, rel)))

    overview_body = "\n\n".join(overview_parts).strip() or body
    sid = unique_id(base_id, used)
    cards = [(sid, render_card(sid, title, desc, base_tags, overview_body, rel))]
    return cards + section_cards


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="Path to the PayloadsAllTheThings clone")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    source = Path(args.source).expanduser()
    if not source.is_dir():
        parser.error(f"missing source dir: {source}")
    files = collect(source)
    print(f"source: {source} ({len(files)} candidate files)")
    REFERENCE.mkdir(parents=True, exist_ok=True)
    if not args.dry_run:
        for stale in sorted(REFERENCE.glob("patt-*.md")):
            stale.unlink()
            print(f"  - removed stale {stale.name}")
    used: set[str] = set()
    written = 0
    for path, top_dir in files:
        for sid, text in cards_for(path, source, top_dir, used):
            dest = REFERENCE / f"{sid}.md"
            print(f"  + {path.relative_to(source)} -> {dest.relative_to(ROOT)}")
            if not args.dry_run:
                dest.write_text(text, encoding="utf-8")
            written += 1
    print(f"imported {written} card(s){' (dry run)' if args.dry_run else ''}")


if __name__ == "__main__":
    main()

"""Offline libc offset database + matcher for pwn ret2libc (no network).

Self-contained (stdlib only) so it can be copied into a pwn task's workdir and imported by
`run_python` code (the sandbox pre-adds the workdir to sys.path). Match a leaked GOT address
(`read`/`write`/`puts`) to a libc build offline, then read `system` / `str_bin_sh` offsets to
finish a ret2libc chain.

Offsets are relative to the libc base, which is page-aligned under ASLR. To identify a build,
leak **two** symbols (e.g. write + read) and match both low-12-bits + shared page-aligned base
— a single symbol's low 12 bits collides across builds.

Add a build by appending to LIBCS: id/arch/distro + read/write/puts/system/str_bin_sh offsets.
"""
from __future__ import annotations

LIBCS: list[dict] = [
    {
        "id": "libc6-i386_2.27-3ubuntu1",
        "arch": "i386",
        "distro": "Ubuntu 18.04",
        "symbols": {
            "read": 0xE5620, "write": 0xE56F0, "puts": 0x67360,
            "system": 0x3CD10, "str_bin_sh": 0x17B8CF,
        },
    },
    {
        "id": "libc6_2.23-0ubuntu11_amd64",
        "arch": "amd64",
        "distro": "Ubuntu 16.04",
        "symbols": {
            "read": 0xF7250, "write": 0xF72B0, "puts": 0x6F690,
            "system": 0x45390, "str_bin_sh": 0x18CD57,
        },
    },
    {
        "id": "libc6_2.27-3ubuntu1.5_amd64",
        "arch": "amd64",
        "distro": "Ubuntu 18.04",
        "symbols": {
            "read": 0x110020, "write": 0x1100F0, "puts": 0x80970,
            "system": 0x4F420, "str_bin_sh": 0x1B3D88,
        },
    },
    {
        "id": "libc6_2.27-3ubuntu1.3_amd64",
        "arch": "amd64",
        "distro": "Ubuntu 18.04",
        "symbols": {
            "read": 0x110140, "write": 0x110210, "puts": 0x80AA0,
            "system": 0x4F550, "str_bin_sh": 0x1B3E1A,
        },
    },
    {
        "id": "libc6_2.35-0ubuntu3.1_amd64",
        "arch": "amd64",
        "distro": "Ubuntu 22.04",
        "symbols": {
            "read": 0x114980, "write": 0x114A20, "puts": 0x80ED0,
            "system": 0x50D60, "str_bin_sh": 0x1D8698,
        },
    },
]


def lookup(leaks: dict | None = None, **kw) -> list[dict]:
    """Match leaked symbol addresses to a libc build.

    `leaks` maps a symbol name (`read`/`write`/`puts`) to its leaked absolute address, e.g.
    `lookup(write=0xf7ecc6f0, read=0xf7ecc660)`. Returns a list of matches (usually 0 or 1),
    each with `id`/`arch`/`distro`, the computed `base`, and the resolved `system` and
    `str_bin_sh` absolute addresses. Every returned match passes: each leaked symbol's low
    12 bits equal its offset's low 12 bits, all leaks agree on one base, and base is
    page-aligned (`base & 0xfff == 0`).
    """
    if leaks is None:
        leaks = dict(kw)
    elif isinstance(leaks, dict):
        leaks = {**leaks, **kw}
    else:
        raise TypeError("lookup() takes a dict or symbol=addr kwargs")

    matches: list[dict] = []
    for libc in LIBCS:
        syms: dict = libc["symbols"]
        names = list(leaks)
        if not names or any(n not in syms for n in names):
            continue
        if any((leaks[n] & 0xFFF) != (syms[n] & 0xFFF) for n in names):
            continue
        bases = [leaks[n] - syms[n] for n in names]
        base = bases[0]
        if any(b != base for b in bases) or (base & 0xFFF):
            continue
        matches.append({
            "id": libc["id"],
            "arch": libc["arch"],
            "distro": libc["distro"],
            "base": base,
            "system": base + syms.get("system", 0),
            "str_bin_sh": base + syms.get("str_bin_sh", 0),
            "offsets": dict(syms),
        })
    return matches


def find(leaks: dict | None = None, **kw) -> dict | None:
    """Return the single best match, or None if ambiguous/not found."""
    ms = lookup(leaks, **kw)
    return ms[0] if len(ms) == 1 else None


def render(leaks: dict | None = None, **kw) -> str:
    """Human-readable result for a leaked symbol set."""
    ms = lookup(leaks, **kw)
    if not ms:
        return "no libc match for " + repr(dict(kw) if kw else leaks)
    out = []
    for m in ms:
        out.append(
            f"{m['id']} ({m['arch']}, {m['distro']})\n"
            f"  base      = {m['base']:#x}\n"
            f"  system    = {m['system']:#x}\n"
            f"  str_bin_sh= {m['str_bin_sh']:#x}"
        )
    return "\n".join(out)

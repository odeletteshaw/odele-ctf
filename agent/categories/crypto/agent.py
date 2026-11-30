"""Crypto category: the agent breaks a cipher using run_python only. The challenge
data (ciphertext, keys, parameters) arrives as the prompt; there is no network target.
The model loop, provider config, and sandbox live in agent/ and are shared.

Usage: python agent/categories/crypto/agent.py challenge.txt      (or pipe the challenge on stdin)
"""

import argparse
import sys
from pathlib import Path

# Make the repo root importable whether run as a script or from any directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from agent.loop import SolveResult, solve  # noqa: E402
from agent.tools.ctc import ctc_decode_tool  # noqa: E402
from agent.tools.oracle import oracle_tool  # noqa: E402
from agent.tools.sandbox import python_tool  # noqa: E402

SYSTEM_PROMPT = """You are an expert at breaking cryptography in CTF challenges.
Your tools are run_python (write Python to analyze the scheme and compute the plaintext)
and ctc_decode (look up Chinese Telegraph Code codewords offline).
There is no network. Work in steps: identify the scheme, then break it.

Useful techniques:
- Brute force small keyspaces, e.g. all 256 keys of a single-byte XOR.
- Use known plaintext (the flag starts with 'flag{') to recover a repeating-key XOR.
- Peel nested encodings: base64, base32, hex, rot13, percent/URL encoding (%XX — decode
  each %HH pair to its byte, or urllib.parse.unquote the whole string).
- Chinese Telegraph Code (CTC): a pure-digit ciphertext whose length is divisible by 4 may
  be CTC codewords (4 digits = one Chinese character, 0001–9999). Split into 4-digit groups
  and call ctc_decode to look them up. A repeated codeword means a doubled character.
- RSA: if e is small (e.g. 3) and the message is short, the ciphertext may be a perfect
  e-th power, so take the integer e-th root. If the modulus is small or its primes are
  close together, factor it (trial division or Fermat), then d = e^-1 mod phi(n).
- pycryptodome (Crypto.*), sympy, and hashlib are available in the sandbox. Reach for
  library routines rather than writing slow searches: sympy.discrete_log (fast when the
  group order is smooth), sympy.factorint, sympy.ntheory.residue_ntheory, etc. For lattice
  problems, fpylll is available (fpylll.IntegerMatrix + fpylll.LLL.reduction).

The sandbox kills any run after ~15 seconds of CPU, so never brute-force a large space
by hand — pick the algorithm or library that makes the problem small first.

Flags look like flag{...}. Print the flag you recover and end your final message with
it on its own line."""


DIAGNOSTIC = """When stuck or repeating yourself, run these checks before anything heavier:
- Prefer gcd/divisibility (math.gcd) over full factorization — sympy.factorint on a large
  composite can hang; check small factors and gcds first.
- RSA: before d = pow(e, -1, phi), compute gcd(e, p-1) and gcd(e, q-1). If a gcd > 1 the
  inverse fails and you need roots-of-unity + CRT (multiple plaintext candidates).
- A brute force over a large keyspace (e.g. 2^32) is too slow in pure Python — write a small
  C program and compile+run it: subprocess.run(['clang','-O3','x.c','-o','x']) then run './x'.
- numpy/scipy are available for vectorized correlation attacks and linear algebra."""


def solve_crypto(challenge_text: str, model: str | None = None, max_turns: int = 30,
                 on_event=None) -> SolveResult:
    return solve([python_tool(), ctc_decode_tool()], SYSTEM_PROMPT, challenge_text,
                 model=model, max_turns=max_turns, on_event=on_event)


ORACLE_SYSTEM_PROMPT = """You are breaking a crypto challenge that exposes an INTERACTIVE ORACLE.
Your tools:
- query_oracle: send a BATCH of inputs (hex) and get one answer per input (indexed). Batch
  many guesses per call — you have a bounded number of turns, so don't query one at a time.
- run_python: compute — build batches of ciphertexts, XOR intermediate bytes, binary-search.

The oracle leaks a bit of information per query. Classic patterns:
- Padding oracle (AES-CBC): the oracle says whether the decrypted PKCS7 padding is valid. For
  each byte, try all 256 values in ONE batch so the padding becomes valid, recover the
  intermediate byte (intermediate ^ guessed = pad), XOR with the previous block/IV to get the
  plaintext, and walk backward from the last block. A "valid" reply can be a FALSE POSITIVE (the
  real padding is longer than the pad length you're testing): after a valid guess, flip the next
  byte and re-query — if it stays valid, that guess was wrong; skip it and keep brute-forcing.
- RSA LSB oracle: the oracle reveals the low bit of m = c^d mod n. Batch-query c * 2^(i*e) mod n
  for i=1..bits; the replies are the binary digits of m/n, so reconstruct m = n * sum(b_i / 2^i)
  with integer arithmetic.
- ECB byte-at-a-time: the oracle returns the encryption of your chosen plaintext + a secret
  suffix. Align the secret to a block boundary with padding, then recover it one byte at a time
  by matching blocks.

Flags look like flag{...}. Print the flag and end your final message with it on its own line."""


def solve_crypto_oracle(oracle, challenge_text: str, model: str | None = None,
                        max_turns: int = 60, on_event=None) -> SolveResult:
    tool = oracle_tool(
        "query_oracle",
        "Query the target oracle with a batch of inputs (hex) and get one answer per input.",
        oracle.query,
        "ciphertext",
    )
    return solve([tool, python_tool()], ORACLE_SYSTEM_PROMPT, challenge_text,
                 model=model, max_turns=max_turns, on_event=on_event)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("challenge", nargs="?", help="File with the challenge text; stdin if omitted")
    parser.add_argument("--model", default=None)
    args = parser.parse_args()
    text = Path(args.challenge).read_text() if args.challenge else sys.stdin.read()
    result = solve_crypto(text, args.model)
    print(f"\nflag: {result.flag}  tool calls: {result.tool_calls}")


if __name__ == "__main__":
    main()

# Faulty Commit Tracer

A Python CLI tool that analyzes a GitHub commit which patches a codebase and traces where the faulty code originally came from. It:
- Detects change blocks (added, removed, modified) in the fix commit
- Attributes the origin of removed/modified code to the introducing and modifying commits, including author, date, subject, and nearest tag
- Infers context ownership for newly added blocks to explain missing/omitted logic that the fix introduces
- Offers a verbose mode to print the exact code for each block and annotate commit roles

## Requirements
- Python 3.8+
- Git installed and available on PATH


## Usage

```bash
python3 ./faulty_commit_tracer.py [--verbose] [--workdir DIR] <commit_url>

```

- `--verbose`: print the exact code for each block and annotate commit roles (introduced / modified / last touched)
- `--workdir DIR`: directory to cache cloned repositories (default: `./.faulty_commit_cache`)
- `<commit_url>`: GitHub commit URL fixing the issue you want to trace

Examples:

```bash
# Minimal output
python3 ./faulty_commit_tracer.py https://github.com/<owner>/<repo>/commit/<sha>

# Verbose output with code blocks
python3 ./faulty_commit_tracer.py --verbose https://github.com/<owner>/<repo>/commit/<sha>
```

## Real-life example: Heartbleed fix (CVE-2014-0160)

The Heartbleed vulnerability was addressed in OpenSSL by adding bounds checks in the TLS heartbeat extension handling.

- Upstream fix commit: [`731f431497f463f3a2a97236fe0187b11c44aead`](https://github.com/openssl/openssl/commit/731f431497f463f3a2a97236fe0187b11c44aead)

Run the tracer against the fix commit:

```bash
python3 ./faulty_commit_tracer.py --verbose https://github.com/openssl/openssl/commit/731f431497f463f3a2a97236fe0187b11c44aead
```

What you should see (high level):
- For removed/modified lines, it will show an origin chain: initial commit that introduced the code, subsequent modifications, last touch before the fix, including author, date, subject, and nearest tag
- For added-only blocks (the new bounds checks), it will infer context ownership around the insertion points to help explain where the omission likely originated

Reference: OpenSSL Heartbleed fix commit `731f431` on GitHub: https://github.com/openssl/openssl/commit/731f431497f463f3a2a97236fe0187b11c44aead

## Notes
- This tool focuses on tracing the provenance of code blocks that a fix changes. It does not attempt to prove exploitability; it shows “who/when/where” code originated.
- For large histories, `-L` range history and blame fallbacks may take time.


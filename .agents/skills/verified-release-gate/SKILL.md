---
name: verified-release-gate
description: >-
  Run the full pytest/Playwright test suite, perform an adversarial code & security review,
  update .agents/MEMORY.md, and commit & push verified edits to GitHub.
---

# Verified Release Gate

Follow these steps after every code edit in `tonevault-crosslist`:

1. **Run Full Test Suite**:
   - Execute `.venv/bin/pytest -v` (covering `unit`, `integration`, and `e2e` Playwright tests).
   - Confirm 100% pass rate with zero skipped assertions.

2. **Perform Adversarial Review**:
   - Inspect `git diff` and `git status` for:
     - Accidental staging of `*.db*`, `.venv/`, `generated_materials/`, or credentials.
     - Race conditions or fencing-token regressions in `paxos_consensus.py`.
     - Bypassed confirmation gates in `inventory_ops.py` or `marketplaces.py`.
     - Disabled TLS checks (`CERT_NONE`) or unhandled upstream HTTP errors in `marketplace_auth.py` / `live_sync.py`.
     - Console errors, 404s, or Shadow DOM breakage in `static/`.

3. **Update Working Memory**:
   - Record key architectural/behavioral changes in `.agents/MEMORY.md`.

4. **Commit & Push**:
   - Stage tracked changes (`git add ...`), commit with a descriptive message, and push to `origin main`.

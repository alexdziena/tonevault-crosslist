# ToneVault Crosslist — Project Identity & Rules

This repository (`tonevault-crosslist`) maintains an **isolated project identity and working memory** separate from all other Antigravity conversations and workspaces.

## 1. Isolated Working Memory
- Read `.agents/MEMORY.md` at the start of work in this repository to restore verified project context, invariants, and architecture.
- Update `.agents/MEMORY.md` after every successful verified edit. Never import or mix working memory from unrelated projects or conversations.

## 2. Mandatory Edit Verification, Adversarial Review & GitHub Push Workflow
For **every** code or configuration edit in this repository:
1. **Full Test Gate**: Run `.venv/bin/pytest -v` (covering unit tests, live REST API integration tests, and Playwright Chrome E2E tests) and verify **all** tests pass with zero skipped or relaxed assertions.
2. **Adversarial Review**: Before committing, review `git diff` adversarially for:
   - Overselling / race conditions in `paxos_consensus.py` (locking, fencing token monotonicity, 60-min TTL expiration).
   - Credential / token leakage (never log or return raw `access_token`, `api_secret`, or `*.db*` files; verify `.gitignore` coverage).
   - Destructive safety gates (`inventory_ops.py` double confirmation for multi-SKU / category / all-inventory wipes; order history preservation via `ON DELETE SET NULL` + snapshots).
   - Live marketplace API failure handling (Reverb/eBay/Etsy timeouts, HTTP 401/403/404, strict TLS verification via `_get_ssl_context()`).
   - Browser console errors, 404s, or Material Web Shadow DOM regressions.
3. **Update Memory & Push**: Update `.agents/MEMORY.md`, commit with a clear message, and push to `origin/main` (`https://github.com/alexdziena/tonevault-crosslist`).

## 3. Security & Privacy Boundaries
- Never commit `*.db*` (`gear_crosslist.db`), `.venv/`, `generated_materials/`, or `*transcript*.txt`.
- Never add conversations between the user and an agent (including chat logs or `*transcript*.txt` files) to any public or shared resource (public GitHub repositories, shared Google Drives or shared folders, public links, etc.) unless the user explicitly asks to do so **and** confirms after an explicit "Are you sure?" check. Store private transcripts only in verified owner-only private destinations (e.g., a private Google Drive folder).
- Never disable TLS certificate verification (`ssl.CERT_NONE`) or bypass marketplace authentication/anti-bot controls.

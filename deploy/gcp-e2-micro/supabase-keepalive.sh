#!/usr/bin/env bash
set -euo pipefail

# Periodic Supabase keep-alive ping to prevent Free-tier 7-day inactivity pausing.
# Invoked every 3 days by tonevault-supabase-ping.timer.

ENV_FILE="/etc/tonevault/env"
if [[ -r "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

SUPABASE_URL="${SUPABASE_URL:-}"
SUPABASE_ANON_KEY="${SUPABASE_ANON_KEY:-}"

if [[ -z "$SUPABASE_URL" || -z "$SUPABASE_ANON_KEY" ]]; then
  echo "[supabase-keepalive] SUPABASE_URL/SUPABASE_ANON_KEY not set; skipping ping."
  exit 0
fi

BASE_URL="${SUPABASE_URL%/}"

auth_code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 15 \
  -H "apikey: ${SUPABASE_ANON_KEY}" \
  "${BASE_URL}/auth/v1/health")"

rest_code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 15 \
  -H "apikey: ${SUPABASE_ANON_KEY}" \
  -H "Authorization: Bearer ${SUPABASE_ANON_KEY}" \
  "${BASE_URL}/rest/v1/")"

echo "[supabase-keepalive] Pinged ${BASE_URL} (auth=${auth_code}, rest=${rest_code})"

if [[ "$auth_code" -lt 200 || "$auth_code" -ge 400 ]]; then
  echo "[supabase-keepalive] Auth health check returned unexpected HTTP ${auth_code}" >&2
  exit 1
fi

#!/usr/bin/env bash
set -euo pipefail

# Lightweight polling auto-deploy script for SellEverything / ToneVault on GCP e2-micro.
# Checks origin/main every 60s via tonevault-autodeploy.timer and runs update.sh ONLY
# when a new fast-forward commit exists on origin/main.
#
# Environment overrides (used by automated tests):
#   APP_DIR       - git checkout path (default: /opt/tonevault)
#   UPDATE_SCRIPT - deploy script path (default: $APP_DIR/deploy/gcp-e2-micro/update.sh)
#   LOCK_FILE     - flock path (default: /run/tonevault-deploy.lock)
#   RUN_AS_USER   - git user (default: tonevault; empty string runs git as current user)
#   GIT_REMOTE    - remote name (default: origin)
#   GIT_BRANCH    - branch name (default: main)

APP_DIR="${APP_DIR:-/opt/tonevault}"
UPDATE_SCRIPT="${UPDATE_SCRIPT:-$APP_DIR/deploy/gcp-e2-micro/update.sh}"
LOCK_FILE="${LOCK_FILE:-/run/tonevault-deploy.lock}"
RUN_AS_USER="${RUN_AS_USER-tonevault}"
GIT_REMOTE="${GIT_REMOTE:-origin}"
GIT_BRANCH="${GIT_BRANCH:-main}"

if [[ ! -d "$APP_DIR/.git" ]]; then
  echo "auto-deploy: $APP_DIR is not a git checkout; skipping." >&2
  exit 0
fi

# Prevent overlapping timer ticks or collisions with a manual update.sh run.
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  exit 0
fi

run_git() {
  if [[ -n "$RUN_AS_USER" ]]; then
    sudo -u "$RUN_AS_USER" env GIT_TERMINAL_PROMPT=0 git -C "$APP_DIR" "$@"
  else
    env GIT_TERMINAL_PROMPT=0 git -C "$APP_DIR" "$@"
  fi
}

# Quiet fetch; if GitHub or network is temporarily unreachable, fail softly on this tick.
if ! run_git fetch --quiet "$GIT_REMOTE" "$GIT_BRANCH"; then
  echo "auto-deploy: git fetch $GIT_REMOTE/$GIT_BRANCH failed; will retry on next tick." >&2
  exit 0
fi

LOCAL_SHA="$(run_git rev-parse HEAD)"
REMOTE_SHA="$(run_git rev-parse "${GIT_REMOTE}/${GIT_BRANCH}")"

if [[ "$LOCAL_SHA" == "$REMOTE_SHA" ]]; then
  exit 0
fi

if ! run_git merge-base --is-ancestor "$LOCAL_SHA" "$REMOTE_SHA"; then
  echo "auto-deploy: refusing non-fast-forward deploy (HEAD=${LOCAL_SHA:0:7} is not an ancestor of ${GIT_REMOTE}/${GIT_BRANCH}=${REMOTE_SHA:0:7})." >&2
  exit 1
fi

echo "auto-deploy: new commit on ${GIT_REMOTE}/${GIT_BRANCH} (${LOCAL_SHA:0:7} -> ${REMOTE_SHA:0:7}); running update.sh"
TONEVAULT_DEPLOY_LOCK_HELD=1 bash "$UPDATE_SCRIPT"

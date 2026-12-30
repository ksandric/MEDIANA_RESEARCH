#!/usr/bin/env bash
# Pulls new commits and restarts the site; run every minute by mediana-update.timer.
#
# A commit counts as deployed only once the site answers on it (its hash is kept in $STATE_FILE).
# Anything that fails before that leaves a failed mediana-update.service and is retried next minute.
set -e

APP_DIR="${APP_DIR:-/opt/mediana}"
SITE_CHECK_URL="http://127.0.0.1:8080/"
STATE_FILE=".git/mediana-deployed"  # inside .git, so the hard reset leaves it alone

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"
}

# The site gets up to 20 seconds to start answering
site_answers() {
    for _ in $(seq 20); do
        if curl -fsS -o /dev/null --max-time 5 "$SITE_CHECK_URL" 2>/dev/null; then
            return 0
        fi
        sleep 1
    done
    return 1
}

# In a function, so bash reads the whole script before the reset replaces it
main() {
    cd "$APP_DIR"

    # Allow git operations in this directory
    git config --global --add safe.directory "$APP_DIR" 2>/dev/null || true

    BRANCH="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo 'main')"
    if [ "$BRANCH" = "HEAD" ] || [ -z "$BRANCH" ]; then
        BRANCH="main"
    fi

    # Fetch latest commits from GitHub
    git fetch origin "$BRANCH" --quiet

    LOCAL="$(git rev-parse HEAD)"
    REMOTE="$(git rev-parse "origin/$BRANCH")"

    # First run with a state file: a site that answers is running the current commit
    if [ ! -s "$STATE_FILE" ] && site_answers; then
        echo "$LOCAL" > "$STATE_FILE"
    fi
    DEPLOYED="$(cat "$STATE_FILE" 2>/dev/null || true)"

    if [ "$LOCAL" = "$REMOTE" ] && [ "$DEPLOYED" = "$REMOTE" ]; then
        return 0
    fi
    log "Deploying $BRANCH (${DEPLOYED:-unknown} -> $REMOTE)..."

    # The new version in a folder of its own, to try it out before it replaces the old one
    NEW_COPY="$(mktemp -d)"
    trap 'rm -rf "$NEW_COPY"' EXIT
    git archive "$REMOTE" | tar -x -C "$NEW_COPY"

    # Packages first, while the old code is still in place: if pip fails, nothing has changed yet
    if ! git diff --quiet "$LOCAL" "$REMOTE" -- requirements.txt; then
        log "requirements.txt changed. Installing dependencies..."
        if ! python3 -m pip install -r "$NEW_COPY/requirements.txt" --quiet; then
            log "pip failed: the site stays on the old version, next try in a minute."
            return 1
        fi
    fi

    # Open every page of the new version; the site keeps running the old one if any of them is broken
    if [ -f "$NEW_COPY/check_site.py" ] && ! (cd "$NEW_COPY" && timeout 120 python3 check_site.py); then
        log "The new version failed the check: the site stays on the old one, next try in a minute."
        return 1
    fi

    # Hard reset ensures clean sync even if local files were touched
    git reset --hard "$REMOTE"

    log "Restarting mediana.service..."
    systemctl restart mediana
    if ! site_answers; then
        log "The site does not answer after the restart, next try in a minute."
        return 1
    fi
    echo "$REMOTE" > "$STATE_FILE"
    log "Restart complete, the site answers."

    # Tell Bing (IndexNow) which pages changed: indexnow.py compares them itself; a failure must not break the update
    if git diff --name-only "${DEPLOYED:-$LOCAL}" "$REMOTE" | grep -Eq "^(static/|drafts/|run_site\.py|research\.py)"; then
        python3 indexnow.py || log "IndexNow ping failed."
    fi
}

main
exit

#!/bin/bash
# Copies the directory site's Resend key into this repository's Actions
# secrets, so the daily run can email the team when it fails. The key goes
# from the server straight to GitHub and is never printed.
#
# CTFG_SERVER (user@host) and CTFG_SERVER_ENV_FILE (the env file on that
# server holding RESEND_API_KEY) come from the environment or from .env at the
# repository root (see .env.example).
set -euo pipefail
dotenv=${CTFG_DOTENV:-"$(cd "$(dirname "$0")/.." && pwd)/.env"}
# Only these two keys are read from .env, so a GITHUB_TOKEN kept there for the
# scorer never replaces gh's own login.
dotenv_value() {
  [ -f "$dotenv" ] || return 0
  { grep -E "^$1=" "$dotenv" || true; } | tail -1 | cut -d= -f2- | sed -e 's/^["'"'"']//' -e 's/["'"'"']$//'
}
CTFG_SERVER=${CTFG_SERVER:-$(dotenv_value CTFG_SERVER)}
CTFG_SERVER_ENV_FILE=${CTFG_SERVER_ENV_FILE:-$(dotenv_value CTFG_SERVER_ENV_FILE)}
: "${CTFG_SERVER:?set CTFG_SERVER in .env (see .env.example)}"
: "${CTFG_SERVER_ENV_FILE:?set CTFG_SERVER_ENV_FILE in .env (see .env.example)}"
key=$(ssh "$CTFG_SERVER" "grep '^RESEND_API_KEY=' $(printf %q "$CTFG_SERVER_ENV_FILE") || true" \
  | head -1 | cut -d= -f2- | sed 's/[[:space:]]#.*$//' | tr -d "\"'\r[:space:]")
case "$key" in
  re_*) ;;
  *) echo "No usable RESEND_API_KEY found on the server; nothing was set." >&2; exit 1 ;;
esac
printf %s "$key" \
  | gh secret set RESEND_API_KEY -R Civic-Tech-Field-Guide/ctfg-liveliness-algo
gh secret list -R Civic-Tech-Field-Guide/ctfg-liveliness-algo | grep RESEND

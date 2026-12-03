#!/usr/bin/env bash
#
# Post-edit check for the coding-agent loop, run by the PostToolUse hook in
# .claude/settings.json after Write/Edit.
#
#   Block tier   (exit 2, message on STDERR): format, autofix, then unfixable lint.
#   Surface tier (exit 0, JSON additionalContext): ty, informational.
#
# For a PostToolUse hook, plain stdout on exit 0 goes to the debug log only. Exit 2
# feeds STDERR to the agent, and exit 0 must print JSON {hookSpecificOutput.additionalContext}
# to reach it. Only Python files in this repository are checked.
set -uo pipefail
f="${1:-}"
[ -n "$f" ] || exit 0
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root" || exit 0

case "$f" in
  "$root"/*) rel="${f#"$root/"}" ;;
  /*)        exit 0 ;;
  ./*)       rel="${f#./}" ;;
  *)         rel="$f" ;;
esac
[ -f "$rel" ] || exit 0

case "$rel" in
  *.py) ;;
  *) exit 0 ;;
esac

uvx ruff@0.17.6 format -- "$rel" >/dev/null 2>&1
uvx ruff@0.17.6 check --fix -- "$rel" >/dev/null 2>&1
if ! remaining="$(uvx ruff@0.17.6 check --output-format concise -- "$rel" 2>&1)"; then
  { echo "BLOCKED: unfixable lint in $rel:"; echo "$remaining"; } >&2
  exit 2
fi

surface_out="$(uv run ty check "$rel" 2>&1 || true)"
if [ -n "${surface_out//[[:space:]]/}" ] && [ "$surface_out" != "All checks passed!" ]; then
  jq -n --arg ctx "--- surface checks (non-blocking) ---
$surface_out" \
    '{hookSpecificOutput: {hookEventName: "PostToolUse", additionalContext: $ctx}}'
fi
exit 0

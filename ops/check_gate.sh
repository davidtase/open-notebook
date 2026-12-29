#!/usr/bin/env bash
# Stop hook: the session can't end its turn while ops/check_repo.py fails.
# Exit 0 = may stop. Exit 2 = sent back with the failures on stderr. The 4th failure in a row lets it
# stop and warns the user, so a check that can never pass does not trap the session.
# .run/check_gate.last records the latest run. Wired in .claude/settings.json (user-only file).
# Adapted from davidtase/job-search-template .claude/hooks/on-stop.sh (MIT, see
# docs/7-DEVELOPMENT/THIRD_PARTY_NOTICES.md).
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/..}" || exit 2
mkdir -p .run
tries=.run/check_gate.tries

if out=$(timeout 60 python3 ops/check_repo.py 2>&1 < /dev/null); then
  rm -f "$tries"
  echo "$(date -Is) ok" > .run/check_gate.last
  exit 0
fi

echo "$(date -Is) fail" > .run/check_gate.last
echo try >> "$tries"
if [ "$(wc -l < "$tries")" -gt 3 ]; then
  rm -f "$tries"
  echo '{"systemMessage": "ops/check_repo.py still fails after 3 tries: run it to see what is wrong"}'
  exit 0
fi

{
  echo "ops/check_repo.py failed:"
  tail -c 6000 <<< "$out"
  echo "Fix the cause. If a check is wrong, tell the user instead of working around it."
} >&2
exit 2

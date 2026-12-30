#!/bin/sh
# All tests, in groups that run at the same time. Each group starts a MySQL of its own.
cd "$(dirname "$0")/.." || exit 1
out=$(mktemp -d); failed=0; pids=""
for group in accounts settings rooms migrations keeper page; do
    .venv/bin/python -m pytest -q -p no:cacheprovider "tests/test_$group.py" > "$out/$group" 2>&1 &
    pids="$pids $!"
done
(cd web && npx vitest run --reporter=dot && npx tsc --noEmit && echo "web page: all passed") > "$out/web" 2>&1 &
pids="$pids $!"
for pid in $pids; do wait "$pid" || failed=1; done
for group in "$out"/*; do echo "== $(basename "$group"): $(tail -1 "$group")"; grep -E '^(FAILED|ERROR)' "$group"; done
[ $failed = 0 ] || echo "details in $out"
exit $failed

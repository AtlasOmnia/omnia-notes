#!/bin/sh
# Runs the Desktop node:test suites against direct dev dependencies.
# Deps: NOTES_TEST_DEPS, else <repo>/harness/node_modules from `npm ci --ignore-scripts` in harness/.
# HOME and TMPDIR point at a private temp dir removed on exit; nothing is written to the tree.
# Any skipped or todo test fails the run so missing dependencies cannot pass silently.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
DEPS=${NOTES_TEST_DEPS:-$ROOT/harness/node_modules}
if [ ! -d "$DEPS" ]; then
  echo "harness/run.sh: no test dependencies at $DEPS; run 'npm ci --ignore-scripts' in harness/ or set NOTES_TEST_DEPS" >&2
  exit 2
fi
DEPS=$(CDPATH= cd -- "$DEPS" && pwd)
WORK=$(mktemp -d "${TMPDIR:-/tmp}/hn-test.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
trap 'exit 130' INT TERM
mkdir "$WORK/home" "$WORK/tmp"
export TZ=America/New_York HOME="$WORK/home" TMPDIR="$WORK/tmp" NOTES_TEST_DEPS="$DEPS"
cd "$ROOT"
status=0
node --experimental-vm-modules --test \
  --test-reporter=spec --test-reporter-destination=stdout \
  --test-reporter=tap --test-reporter-destination="$WORK/results.tap" "$@" || status=$?
if [ "$status" -ne 0 ]; then exit "$status"; fi
if ! grep -Eq '^# tests [1-9]' "$WORK/results.tap"; then
  echo "harness/run.sh: no tests ran" >&2
  exit 1
fi
if grep -Eq '^# (skipped|todo) [1-9]' "$WORK/results.tap"; then
  grep -E '# (SKIP|TODO)' "$WORK/results.tap" >&2 || true
  echo "harness/run.sh: skipped or todo tests are failures here" >&2
  exit 1
fi

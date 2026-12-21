#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/../.." && pwd)
node=$(mise -C "$root" which node)
npm=$(mise -C "$root" which npm)
export PATH="$(dirname "$node"):$PATH"
fixture=$(mktemp -d)
trap 'rm -rf "$fixture"' EXIT HUP INT TERM
pin=$(sed -n 's/^SIGNER_TOOL_COMMIT=//p' "$root/Makefile")
signer="$fixture/signer"
mkdir -p "$signer"
git -C "$signer" init -q
git -C "$signer" remote add origin https://github.com/base/task-signing-tool.git
git -C "$signer" fetch -q --depth=1 origin "$pin"
git -C "$signer" reset -q --hard FETCH_HEAD
cd "$signer"
"$npm" ci --ignore-scripts --no-audit --no-fund
"$npm" run build
cd "$root"
STANDBY_SIGNER_HOME="$signer" python3 -B -m unittest scripts.tests.test_standby_validation -v

#!/bin/bash
# Everything about this app that can be checked without Xcode.
#
#   bash vori-ios/Tests/run.sh
#
# It was written on a machine with no Xcode.app, so `xcodebuild` was never an
# option and these three checks are all the safety net there is:
#
#   1. every Swift file parses (`swiftc -parse`, Command Line Tools only)
#   2. the portable half type-checks and its logic passes real tests
#   3. the JavaScript injected into the web view parses and behaves
#
# What it does NOT do is type-check anything that imports UIKit, WebKit,
# AVFoundation or MediaPlayer — that needs the iOS SDK. Xcode is the first
# thing that will ever have compiled those files.
set -u
cd "$(dirname "$0")/.."
failures=0

echo "── swift: parse ───────────────────────────────────────────"
for file in Sources/*.swift; do
  if output=$(swiftc -parse "$file" 2>&1) && [ -z "$output" ]; then
    echo "ok   $file"
  else
    echo "FAIL $file"
    echo "$output" | head -20
    failures=$((failures + 1))
  fi
done

echo
echo "── swift: the pairing parser, compiled and run ────────────"
work=$(mktemp -d)
cp Tests/PairingTests.swift "$work/main.swift"
if swiftc -o "$work/pairing" Sources/Diagnostics.swift Sources/Pairing.swift "$work/main.swift" 2>"$work/err"; then
  "$work/pairing" || failures=$((failures + 1))
else
  echo "FAIL could not compile the pairing tests"
  head -20 "$work/err"
  failures=$((failures + 1))
fi
rm -rf "$work"

echo
echo "── swift: the liveness rule, compiled and run ─────────────"
work=$(mktemp -d)
cp Tests/CaptureHealthTests.swift "$work/main.swift"
if swiftc -o "$work/health" Sources/CaptureHealth.swift "$work/main.swift" 2>"$work/err"; then
  "$work/health" || failures=$((failures + 1))
else
  echo "FAIL could not compile the capture-health tests"
  head -20 "$work/err"
  failures=$((failures + 1))
fi
rm -rf "$work"

echo
echo "── swift: the route-coalescing window, compiled and run ───"
work=$(mktemp -d)
cp Tests/RouteCoalescingTests.swift "$work/main.swift"
if swiftc -o "$work/coalescing" Sources/RouteCoalescing.swift "$work/main.swift" 2>"$work/err"; then
  "$work/coalescing" || failures=$((failures + 1))
else
  echo "FAIL could not compile the route-coalescing tests"
  head -20 "$work/err"
  failures=$((failures + 1))
fi
rm -rf "$work"

echo
echo "── javascript: the injected bridge ────────────────────────"
if command -v node >/dev/null 2>&1; then
  node Tests/bridge_test.js || failures=$((failures + 1))
else
  echo "skip node is not installed"
fi

echo
if [ "$failures" -eq 0 ]; then
  echo "all checks passed"
else
  echo "$failures check(s) failed"
fi
exit "$failures"

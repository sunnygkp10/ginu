#!/bin/bash
set -e

export JAVA_HOME=/opt/homebrew/opt/openjdk@17
export ANDROID_HOME=/opt/homebrew/share/android-commandlinetools
export PATH="$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:$PATH"

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"

if [ -z "$1" ]; then
    echo "Usage: $0 <pairing_url>"
    exit 1
fi

PAIRING_URL="$1"

cd "$PROJECT_DIR"

echo "Building APK..."
./gradlew :app:assembleDebug

echo "Booting emulator..."
emulator -avd ginu35 -no-window -no-audio -no-snapshot-save -dns-server 8.8.8.8,1.1.1.1 &
EMU_PID=$!

echo "Waiting for device..."
adb wait-for-device
adb shell 'while [ "$(getprop sys.boot_completed)" != 1 ]; do sleep 1; done'

echo "Installing APK..."
adb install -r app/build/outputs/apk/debug/app-debug.apk

echo "Launching app with pairing URL..."
adb shell am start -n ai.ginu.android/.MainActivity --es vori.pair "$PAIRING_URL"

sleep 5

echo "Taking screenshot..."
adb exec-out screencap -p > /tmp/ginu-android.png

echo "Screenshot saved to /tmp/ginu-android.png"

echo "=== ginu.log ==="
adb shell run-as ai.ginu.android cat files/ginu.log || echo "no ginu.log yet"

echo "Killing emulator..."
kill $EMU_PID || true
wait $EMU_PID 2>/dev/null || true

echo "Done!"

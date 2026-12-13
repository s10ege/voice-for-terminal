#!/usr/bin/env bash
set -euo pipefail
# Invoked only on an Actions runner with the emulator already booted.
REPO_ROOT=$(git rev-parse --show-toplevel)
RESULTS="$REPO_ROOT/android-ci-results"
mkdir -p "$RESULTS"
CONFIG="$RUNNER_TEMP/android-receiver.toml"
cat > "$CONFIG" <<'CONFIG_EOF'
token = "emulator-test-only"
host = "0.0.0.0"
port = 8765
model_path = "tiny.en"
device = "cpu"
compute_type = "int8"
language = "en"
paste_enabled = false
CONFIG_EOF
voicebridge-server --config "$CONFIG" --no-paste > "$RESULTS/receiver.log" 2>&1 &
RECEIVER_PID=$!
cleanup() {
    adb logcat -d > "$RESULTS/logcat.txt" 2>&1 || true
    kill "$RECEIVER_PID" 2>/dev/null || true
    wait "$RECEIVER_PID" 2>/dev/null || true
    rm -f "$CONFIG"
}
trap cleanup EXIT
for attempt in $(seq 1 180); do
    kill -0 "$RECEIVER_PID"
    if curl --silent --fail http://127.0.0.1:8765/health > /dev/null; then break; fi
    sleep 1
done
curl --silent --fail http://127.0.0.1:8765/health > /dev/null
# Artifact paths retain the common outputs/apk parent.
adb install -r "$REPO_ROOT/android-test-apks/debug/app-debug.apk"
adb install -r "$REPO_ROOT/android-test-apks/androidTest/debug/app-debug-androidTest.apk"
adb shell am instrument -w -r \
    -e serverUrl http://10.0.2.2:8765 -e token emulator-test-only \
    io.github.s10ege.voicebridge.test/androidx.test.runner.AndroidJUnitRunner \
    | tee "$RESULTS/instrumentation.txt"
# am instrument can exit zero even when assertions or the runner fail.
grep -E '^OK \([1-9][0-9]* tests?\)' "$RESULTS/instrumentation.txt"
if grep -qE 'FAILURES|INSTRUMENTATION_FAILED|Process crashed' "$RESULTS/instrumentation.txt"; then exit 1; fi

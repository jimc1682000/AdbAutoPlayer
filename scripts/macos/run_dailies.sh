#!/bin/bash
# DEVICE_FLAG ("-s <serial>") is intentionally word-split when passed to adb.
# shellcheck disable=SC2086
# AdbAutoPlayer Dailies - Scheduled Runner
# Requires physical device; exits if none attached (skip emulator fallback
# to avoid burning BlueStacks boot cycle when user not actively gaming).

set -u

LOG_DIR="$HOME/Library/Logs/AdbAutoPlayer"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/dailies_$(date +%Y-%m-%d_%H-%M-%S).log"

APP_CONFIG="$HOME/Library/Application Support/com.AdbAutoPlayer.AdbAutoPlayer/0"
PROJECT_DIR="$HOME/github/AdbAutoPlayer"
ADB="/opt/homebrew/bin/adb"
PACKAGE="com.farlightgames.igame.gp"
BLUESTACKS_ADDR="127.0.0.1:5555"

exec >> "$LOG_FILE" 2>&1
echo "=== AdbAutoPlayer Dailies started at $(date) ==="

# Kill any stale adb_auto_player process from previous run (crashed / orphaned)
if pgrep -f "adb_auto_player" > /dev/null; then
    echo "Killing stale adb_auto_player process..."
    pkill -f "adb_auto_player"
    sleep 3
fi

# Check for a physical device (any device that is NOT BlueStacks).
PHYSICAL_DEVICE=$($ADB devices | grep -v "$BLUESTACKS_ADDR" | grep "device$" | awk '{print $1}' | head -1)

if [ -n "$PHYSICAL_DEVICE" ]; then
    echo "Physical device found: $PHYSICAL_DEVICE"
    DEVICE_FLAG="-s $PHYSICAL_DEVICE"

    # Wake up screen and unlock.
    WAKEFULNESS=$($ADB $DEVICE_FLAG shell dumpsys power | grep "mWakefulness=" | head -1)
    if echo "$WAKEFULNESS" | grep -qv "Awake"; then
        echo "Screen is off ($WAKEFULNESS), waking up..."
        $ADB $DEVICE_FLAG shell input keyevent KEYCODE_WAKEUP
        sleep 3
        # Swipe up to show PIN input (use physical resolution coordinates).
        $ADB $DEVICE_FLAG shell input swipe 558 2400 558 600 500
        sleep 2
        # Enter PIN from macOS Keychain (skip gracefully if missing).
        PIN=$(security find-generic-password -a "$USER" -s "adb-device-pin" -w 2>/dev/null || true)
        if [ -n "${PIN:-}" ]; then
            echo "Entering PIN from Keychain..."
            $ADB $DEVICE_FLAG shell input text "$PIN"
            $ADB $DEVICE_FLAG shell input keyevent KEYCODE_ENTER
            sleep 2
        else
            echo "WARNING: Keychain entry 'adb-device-pin' not found — skipping PIN"
        fi
    fi

    # Set display size to 1080x1920.
    echo "Setting display size to 1080x1920..."
    $ADB $DEVICE_FLAG shell wm size 1080x1920
    sleep 1
else
    echo "No physical device found — skipping AFK Journey dailies (emulator fallback disabled)."
    echo "=== Dailies skipped at $(date) ==="
    exit 0
fi

# Launch AFK Journey.
echo "Launching AFK Journey..."
$ADB $DEVICE_FLAG shell monkey -p "$PACKAGE" -c android.intent.category.LAUNCHER 1
sleep 25

# Tap to enter game.
echo "Tapping to enter game..."
$ADB $DEVICE_FLAG shell input tap 540 960
sleep 25

# Run Dailies via CLI.
echo "Starting Dailies..."
cd "$PROJECT_DIR" || exit 1
"$PROJECT_DIR/.venv/bin/python" \
  -m adb_auto_player.main_cli Dailies \
  --output text --log-level INFO \
  --app-config-dir "$APP_CONFIG"

# Close AFK Journey.
echo "Closing AFK Journey..."
$ADB $DEVICE_FLAG shell am force-stop "$PACKAGE"
sleep 2

# Reset display size on physical device.
echo "Resetting display size..."
$ADB $DEVICE_FLAG shell wm size reset

echo "=== Dailies finished at $(date) ==="

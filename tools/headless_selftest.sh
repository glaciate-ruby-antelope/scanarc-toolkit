#!/bin/bash
# Picture of the desktop app without touching the user's desktop: a hidden
# compositor (mutter) on a private message bus that starts NO services. A
# plain `dbus-run-session` would start its own document portal, which
# unmounts /run/user/<uid>/doc when it ends and breaks every Flatpak app
# until `systemctl --user restart xdg-document-portal`.
#
#   bash tools/headless_selftest.sh project.toml out.png [yaw,pitch,fov[,station]]
# Extra switches go through the environment: C2S_SELFTEST_PLAN=1 (Plan tab),
# C2S_SELFTEST_MEASURE=1 (a sample measurement; =point: one point), C2S_SELFTEST_VERBOSE=1.
set -euo pipefail
toml=$(realpath "$1"); out=$(realpath -m "$2"); look=${3:-0,0,80}
root=$(cd "$(dirname "$0")/.." && pwd)
conf=$(mktemp --suffix=.conf)
trap 'rm -f "$conf"' EXIT
cat > "$conf" <<'EOF'
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:tmpdir=/tmp</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
EOF
display=c2s-selftest-$$
timeout 120 dbus-run-session --config-file="$conf" -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1600x1000 --wayland-display "$display" -- \
  env WAYLAND_DISPLAY="$display" C2S_SELFTEST_PANO="$out" C2S_SELFTEST_PANO_LOOK="$look" \
  "$root/rust-gui/target/release/cloud2section-ui" "$toml" 2>&1 | grep '^selftest' || true
test -f "$out" && echo "Saved $out"

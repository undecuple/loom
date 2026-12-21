#!/usr/bin/env bash
# Run a command on a hidden X display: Xvfb, Mesa software rendering, and optionally openbox.
#
#   capture/run.sh [--size WxH] [--depth N] [--wm] [--vulkan | --gpu] [--mesa DIR] [--icd FILE] [--timeout SECONDS]
#                  -- COMMAND [ARGS...]
#
# --size     Xvfb screen size (default 1920x1080). Make it at least as large as the Godot window.
# --depth    colour depth (default 24).
# --wm       start openbox first, for tests that need a window manager (focus, fullscreen, window lists).
# --vulkan   software Vulkan (Mesa lavapipe) for Godot's Forward+ and Mobile renderers. Pass Godot
#            --rendering-driver vulkan --rendering-method forward_plus. Without it, GL goes to Mesa llvmpipe
#            (the Compatibility renderer).
# --icd      lavapipe's Vulkan ICD file (default $PORT_VULKAN_ICD, set by the nix shell).
# --gpu      keep the host's GL and Vulkan drivers instead of forcing Mesa software rendering. Xvfb has no GPU, so this mostly
#            matters for a GL stack that renders off-screen; timed GPU runs belong on a real display.
# --mesa     Mesa's lib/dri folder (default $PORT_MESA, set by the nix shell).
# --timeout  stop COMMAND after this many seconds (default 300). Exit 124 then, as timeout(1) does.
#
# The command's exit status is returned. Xvfb and openbox are stopped on exit; only their own PIDs are killed.
set -euo pipefail
size=1920x1080 depth=24 wm=0 gpu=0 vulkan=0 mesa=${PORT_MESA:-} icd=${PORT_VULKAN_ICD:-} limit=300
while (($#)); do
  case $1 in
    --size) size=$2; shift 2 ;;
    --depth) depth=$2; shift 2 ;;
    --wm) wm=1; shift ;;
    --gpu) gpu=1; shift ;;
    --vulkan) vulkan=1; shift ;;
    --icd) icd=$2; shift 2 ;;
    --mesa) mesa=$2; shift 2 ;;
    --timeout) limit=$2; shift 2 ;;
    --) shift; break ;;
    *) echo "capture/run.sh: unknown option $1 (put the command after --)" >&2; exit 2 ;;
  esac
done
(($#)) || { echo "capture/run.sh: no command given after --" >&2; exit 2; }
[[ $size =~ ^[0-9]+x[0-9]+$ ]] || { echo "capture/run.sh: --size must look like 1920x1080" >&2; exit 2; }
command -v Xvfb >/dev/null || { echo "capture/run.sh: Xvfb not found; run inside the nix shell" >&2; exit 2; }
((gpu && vulkan)) && { echo "capture/run.sh: --gpu and --vulkan exclude each other" >&2; exit 2; }
if ((vulkan)); then
  [[ -f $icd ]] || { echo "capture/run.sh: lavapipe ICD not found; set PORT_VULKAN_ICD or --icd" >&2; exit 2; }
  # VK_DRIVER_FILES is the current loader's name; VK_ICD_FILENAMES is the older one. Either alone wins over
  # the host's drivers, so only lavapipe is visible.
  export VK_DRIVER_FILES=$icd VK_ICD_FILENAMES=$icd LP_NUM_THREADS=${LP_NUM_THREADS:-4}
fi
if ((!gpu)); then
  [[ -d $mesa ]] || { echo "capture/run.sh: Mesa dri folder not found; set PORT_MESA or --mesa" >&2; exit 2; }
  export LIBGL_ALWAYS_SOFTWARE=1 LIBGL_DRIVERS_PATH=$mesa LD_LIBRARY_PATH=$mesa/..${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
  export __GLX_VENDOR_LIBRARY_NAME=mesa LP_NUM_THREADS=${LP_NUM_THREADS:-4}
fi
mkdir -p /tmp/.X11-unix 2>/dev/null || true
display_file=$(mktemp)
xvfb_pid= wm_pid=
cleanup() {
  [[ -n $wm_pid ]] && kill "$wm_pid" 2>/dev/null || true
  [[ -n $xvfb_pid ]] && kill "$xvfb_pid" 2>/dev/null || true
  rm -f "$display_file"
}
trap cleanup EXIT
Xvfb -displayfd 3 -screen 0 "${size}x${depth}" -nolisten tcp -noreset 3>"$display_file" 2>/dev/null &
xvfb_pid=$!
for _ in {1..200}; do [[ -s $display_file ]] && break; kill -0 "$xvfb_pid" 2>/dev/null || break; sleep .05; done
[[ -s $display_file ]] || { echo "capture/run.sh: Xvfb did not start" >&2; exit 2; }
export DISPLAY=:$(<"$display_file")
if ((wm)); then
  command -v openbox >/dev/null || { echo "capture/run.sh: openbox not found" >&2; exit 2; }
  share=$(dirname "$(command -v openbox)")/..
  XDG_DATA_DIRS=$share/share XDG_CONFIG_DIRS=$share/etc/xdg openbox --sm-disable >/dev/null 2>&1 &
  wm_pid=$!
  sleep .5
fi
status=0
timeout "$limit" "$@" || status=$?
exit "$status"

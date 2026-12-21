#!/usr/bin/env bash
# Run a command in a private namespace: no network, a cleared environment, the port read-only and only its local/
# folder (or one section of it) writable.
#
#   sandbox/private.sh [--project DIR] [--mount PATH] [--section NAME] [--ref SRC:DEST]... [--ref-try SRC:DEST]...
#                      [--env NAME]... [--pythonpath PATHS] -- COMMAND [ARGS...]
#
# --project   the port's checkout (default: the current folder). Seen read-only at --mount (default /viewer), and the
#             command starts there.
# --section   make local/NAME the only writable output, seen at MOUNT/local. Without it all of local/ is writable.
# --ref       bind SRC read-only at DEST, which must be under /reference/ (the player's game files, a reference
#             checkout). --ref-try skips a missing SRC.
# --env       pass the named variable through the cleared environment. PORT_MESA, PORT_VULKAN_ICD and LP_NUM_THREADS
#             pass when set.
# --pythonpath  PYTHONPATH inside, for example /viewer/tools:/reference/tools.
#
# local/ rules:
# - local/ must be a real folder, not a link.
# - local/ may keep its items in one external store (a NAS share, say) as top-level links named after their
#   targets. PORT_LOCAL_STORE names the store; otherwise it is the single folder the absolute links in local/ point
#   into, and links into more than one folder are refused. The store must be mounted. It is seen at its real path:
#   writable when all of local/ is the output, read-only when a section is.
# - A --section that is a link must be a single link to the same name directly inside the store.
#
# The project's .git is masked: an empty tmpfs over a .git folder, or an empty file over the .git file of a linked
# worktree, so the command can't read the repository's objects or reach the main checkout. A synthetic passwd record
# (user "player") is supplied for tools such as openbox. Exit 2 when a rule is broken.
#
# The system: under Nix (bash comes from /nix/store) only /nix/store is bound, with bash as /bin/sh. Elsewhere the
# usual system folders are bound read-only (/usr, /bin, /sbin, /lib*, /etc/alternatives, /etc/ld.so.cache; links
# such as a merged /bin stay links), and PORT_TOOLCHAIN (the toolchain localbuild/toolchain fetched, which its env
# command sets) is bound read-only at its own path.
set -euo pipefail
project=$PWD mount=/viewer section= pythonpath=
refs=() envs=(PORT_MESA PORT_VULKAN_ICD LP_NUM_THREADS)
die() { echo "private.sh: $*" >&2; exit 2; }
while (($#)); do
  case $1 in
    --project) project=$2; shift 2 ;;
    --mount) mount=$2; shift 2 ;;
    --section) section=$2; shift 2 ;;
    --ref|--ref-try)
      [[ $2 == *:/reference/* ]] || die "$1 needs SRC:DEST with DEST under /reference/"
      src=${2%%:/reference/*} dest=/reference/${2#*:/reference/}
      [[ $dest != */../* && $dest != */.. ]] || die "$1 DEST may not contain .."
      if [[ $1 == --ref ]]; then
        [[ -e $src ]] || die "reference $src not found"
        refs+=(--ro-bind "$(realpath -e "$src")" "$dest")
      else
        refs+=(--ro-bind-try "$src" "$dest")
      fi
      shift 2 ;;
    --env) [[ $2 =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || die "--env needs a variable name"; envs+=("$2"); shift 2 ;;
    --pythonpath) pythonpath=$2; shift 2 ;;
    --) shift; break ;;
    *) die "unknown option $1 (put the command after --)" ;;
  esac
done
(($#)) || die "no command given after --"
[[ $mount == /* && $mount != / && $mount != /reference* && $mount != /tmp* && $mount != /nix* ]] || die "bad --mount $mount"
[[ -z $section || $section =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || die "bad --section name"
project=$(realpath -e "$project")
cd "$project"
[[ ! -L local ]] || die "local/ must be a directory, not a link"
mkdir -p local

store=${PORT_LOCAL_STORE:-}
if [[ -z $store ]]; then
  mapfile -t stores < <(find local -mindepth 1 -maxdepth 1 -type l -lname '/*' -printf '%l\n' | sed 's#/[^/]*$##' | sort -u)
  (( ${#stores[@]} <= 1 )) || die "local/ links into ${#stores[@]} directories, set PORT_LOCAL_STORE"
  store=${stores[0]:-}
fi
if [[ -n $store ]]; then
  real=$(realpath -e "$store" 2>/dev/null) && [[ -d $real ]] || die "local store $store is not available, is it mounted?"
  store=$real
fi

output=$project/local
if [[ -n $section ]]; then
  output=$project/local/$section
  if [[ -L $output ]]; then
    target=$(readlink "$output")
    if [[ -z $store || $target != /* || ${target##*/} != "$section" || -L $target ]] \
      || [[ $(realpath -e "${target%/*}" 2>/dev/null) != "$store" || ! -d $target ]]; then
      die "local/$section links outside the local store"
    fi
    output=$(realpath -e "$output")
  else
    mkdir -p "$output"
  fi
fi
store_args=()
if [[ -n $store && -z $section ]]; then
  store_args=(--bind "$store" "$store")
elif [[ -n $store ]]; then
  store_args=(--ro-bind-try "$store" "$store")
fi
git_mask=()
# An empty file from fd 4 (bwrap binds are nodev, so /dev/null itself could not be read there).
exec 4</dev/null
if [[ -d .git ]]; then git_mask=(--tmpfs "$mount/.git"); elif [[ -e .git ]]; then git_mask=(--ro-bind-data 4 "$mount/.git"); fi
env_args=(--setenv HOME /tmp --setenv USER player --setenv PATH "$PATH" --setenv PYTHONDONTWRITEBYTECODE 1)
[[ -z $pythonpath ]] || env_args+=(--setenv PYTHONPATH "$pythonpath")
for name in "${envs[@]}"; do
  [[ -z ${!name+x} ]] || env_args+=(--setenv "$name" "${!name}")
done
system_args=()
bash_path=$(command -v bash)
if [[ $(readlink -f "$bash_path") == /nix/store/* ]]; then
  system_args=(--ro-bind /nix/store /nix/store --ro-bind "$bash_path" /bin/sh)
else
  for dir in /usr /bin /sbin /lib /lib32 /lib64 /libx32 /etc/alternatives; do
    if [[ -L $dir ]]; then
      system_args+=(--symlink "$(readlink "$dir")" "$dir")
    elif [[ -d $dir ]]; then
      system_args+=(--ro-bind "$dir" "$dir")
    fi
  done
  system_args+=(--ro-bind-try /etc/ld.so.cache /etc/ld.so.cache)
  [[ -z ${PORT_TOOLCHAIN:-} ]] || system_args+=(--ro-bind-try "$PORT_TOOLCHAIN" "$PORT_TOOLCHAIN")
fi
exec 3< <(printf "player:x:%d:%d:Player:/tmp:/bin/sh\n" "$(id -u)" "$(id -g)")
exec bwrap --unshare-all --die-with-parent --new-session --clearenv --file 3 /etc/passwd "${env_args[@]}" \
  "${system_args[@]}" --dev /dev --proc /proc --tmpfs /tmp \
  --ro-bind-try /etc/fonts /etc/fonts \
  "${refs[@]}" "${store_args[@]}" \
  --ro-bind "$project" "$mount" "${git_mask[@]}" --bind "$output" "$mount/local" --chdir "$mount" -- "$@"

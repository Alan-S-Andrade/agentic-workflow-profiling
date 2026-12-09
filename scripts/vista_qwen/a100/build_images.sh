#!/usr/bin/env bash
# Rebuild x86_64 SWE-bench root filesystems for the local A100 host.
# Docker image names follow the SWE-bench x86_64 convention; override IMAGE_PREFIX if needed.
set -euo pipefail
MT=$(cd "$(dirname "$0")/.." && pwd)
cd "$MT"
[[ $(uname -m) == x86_64 ]] || { echo "x86_64 host required" >&2; exit 1; }
command -v docker >/dev/null
command -v mkfs.ext4 >/dev/null
ids=${IDS:-$MT/configs/instances_ok.txt}
prefix=${IMAGE_PREFIX:-sweb.eval.x86_64}
images_dir=${IMAGES_DIR:-$MT/vm/images}
mkdir -p "$images_dir"
while IFS= read -r iid || [[ -n $iid ]]; do
  [[ -z $iid ]] && continue
  out=$images_dir/$iid.ext4
  if [[ -s $out ]]; then
    [[ -s $out.arch && $(cat "$out.arch") == x86_64 ]] || {
      echo "Existing $out has unknown architecture; move it aside before rebuilding." >&2
      exit 1
    }
    echo "skip $iid"
    continue
  fi
  name=$(echo "$prefix.${iid//__/_1776_}" | tr '[:upper:]' '[:lower:]')
  ref="swebench/$name:${IMAGE_TAG:-latest}"
  scratch=$(mktemp -d "${TMPDIR:-/tmp}/a100-image.XXXXXX")
  cid=
  cleanup() {
    [[ -z $cid ]] || docker rm -f "$cid" >/dev/null 2>&1 || true
    rm -rf -- "$scratch"
  }
  trap cleanup EXIT INT TERM
  docker pull "$ref"
  cid=$(docker create "$ref")
  docker export "$cid" | tar -xf - -C "$scratch" --no-same-owner
  docker rm "$cid" >/dev/null
  cid=
  install -D -m 755 vm/guest/replay-agent "$scratch/usr/local/bin/replay-agent"
  install -D -m 755 vm/guest/init "$scratch/sbin/replay-init"
  py=/opt/miniconda3/bin/python3
  [[ -x $scratch$py ]] || py=/usr/bin/python3
  [[ -x $scratch$py ]] || { echo "$ref has no Python 3 guest runtime" >&2; exit 1; }
  sed -i "1s|.*|#!$py|" "$scratch/usr/local/bin/replay-agent"
  printf '[safe]\n\tdirectory = *\n' >> "$scratch/etc/gitconfig"
  mkdir -p "$scratch"/{mnt/upper,mnt/lower,mnt/root,proc,sys,dev,tmp,run,root}
  bash vm/sandbox_to_ext4.sh "$scratch" "$out" 3
  echo x86_64 > "$out.arch"
  cleanup
  trap - EXIT INT TERM
done < "$ids"

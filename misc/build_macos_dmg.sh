#!/bin/bash
# Build a compressed DMG from a folder.
#
# Usage: build_macos_dmg.sh VOLUME_NAME OUTPUT_DMG SOURCE_FOLDER
#
# This calls hdiutil directly instead of using create-dmg, which mounts the
# image to run a Finder AppleScript on it. Unmounting it again often fails with
# "timeout for DiskArbitration expired" on the GitHub-hosted Intel runners, and
# each retry then has to copy everything again (#1209).
#
# Don't replace this with `hdiutil makehybrid`: it adds a com.apple.FinderInfo
# attribute to every file, which `codesign --verify --strict` rejects.
set -euo pipefail

if [ "$#" -ne 3 ]; then
  echo "Usage: $0 VOLUME_NAME OUTPUT_DMG SOURCE_FOLDER" >&2
  exit 2
fi

volume_name="$1"
output_dmg="$2"
source_folder="$3"
max_attempts=3
retry_delay="${DMG_RETRY_DELAY:-10}"

temp_dir="$(mktemp -d "$(dirname "$output_dmg")/dmg_temp.XXXXXX")"
trap 'rm -rf "$temp_dir"' EXIT
temp_dmg="$temp_dir/uncompressed.dmg"

retry() {
  local attempt
  for ((attempt = 1; attempt <= max_attempts; attempt++)); do
    if "$@"; then
      return 0
    fi
    echo "hdiutil $2 failed (attempt ${attempt} of ${max_attempts})" >&2
    if [ "$attempt" -lt "$max_attempts" ]; then
      sleep "$retry_delay"
    fi
  done
  return 1
}

echo "$(date -u +%T) Copying $(du -sh "$source_folder" | cut -f1) to a temporary image, this can take several minutes..."
retry hdiutil create -srcfolder "$source_folder" -volname "$volume_name" \
  -fs HFS+ -format UDRW -ov "$temp_dmg"

echo "$(date -u +%T) Compressing the image..."
retry hdiutil convert "$temp_dmg" -format UDZO -imagekey zlib-level=9 \
  -ov -o "$output_dmg"

echo "$(date -u +%T) Created $output_dmg"

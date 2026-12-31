#!/bin/bash
# Upload a build to the "nightly" GitHub release and delete the older ones.
#
# Usage: upload_nightly.sh FILE SUFFIX
#
# SUFFIX is the platform, architecture and extension, like "Linux-amd64.deb".
# The file is published as "DisplayCAL-<version>-nightly-<SUFFIX>", and only the
# assets with the same suffix are deleted, so that the jobs of the other
# platforms can run at the same time. The assets also need to have the same major
# version, so that the builds of `develop` and `develop-4.0` don't delete each
# other.
#
# This needs the GitHub CLI and the GH_TOKEN environment variable, and also runs
# in Git Bash on Windows, see .gitattributes for the line endings.
set -euo pipefail

if [ "$#" -ne 2 ]; then
  echo "Usage: $0 FILE SUFFIX" >&2
  exit 2
fi

file="$1"
suffix="$2"
tag="nightly"
export GH_REPO="${GH_REPO:-$GITHUB_REPOSITORY}"

version="$(tr -d '[:space:]' < "$(dirname "$0")/../src/displaycal/VERSION")"
major="${version%%.*}"
asset="DisplayCAL-${version}-nightly-${suffix}"

# gh uses the file name as the asset name
renamed_file="$(dirname "$file")/$asset"
mv "$file" "$renamed_file"

# Upload first, so that there is still a build to download if this fails
echo "Uploading $asset"
gh release upload "$tag" "$renamed_file" --clobber

assets="$(gh release view "$tag" --json assets --jq '.assets[].name' | tr -d '\r')"
for old_asset in $assets; do
  case "$old_asset" in
    "$asset") ;;
    DisplayCAL-"$major".*-nightly-"$suffix")
      echo "Deleting $old_asset"
      # Another run might have deleted it already
      gh release delete-asset "$tag" "$old_asset" --yes ||
        echo "::warning::Could not delete $old_asset"
      ;;
  esac
done

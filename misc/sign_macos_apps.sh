#!/bin/bash
# Sign the macOS apps with ad-hoc signatures and verify the result.
#
# Usage: sign_macos_apps.sh APPS_FOLDER ENTITLEMENTS
#
# APPS_FOLDER is the folder py2app creates, with DisplayCAL.app and the apps of
# the standalone tools in it. The libraries of the tools are symlinks into
# DisplayCAL.app, so never follow symlinks here (no `find -L`): that signs the
# libraries again after DisplayCAL.app has been sealed, which breaks the
# signature of DisplayCAL.app (#1211). `codesign --deep` doesn't follow them.
set -euo pipefail

if [ "$#" -ne 2 ]; then
  echo "Usage: $0 APPS_FOLDER ENTITLEMENTS" >&2
  exit 2
fi

apps_folder="$1"
entitlements="$2"
main_app="$apps_folder/DisplayCAL.app"
contents="$main_app/Contents"

if [ ! -d "$contents" ]; then
  echo "$main_app not found" >&2
  exit 1
fi

log() {
  echo "$(date -u +%T) $*"
}

# Run codesign with the given arguments on the real binary of each framework.
#
# PySide6 ships its Qt .framework bundles without the usual symlinks (no
# Versions/Current, no top-level <Name>), and codesign needs those to find the
# binary. When it is pointed at such a .framework folder it only signs
# Resources/Info.plist and never reaches Versions/A/<Name>, which then keeps an
# invalid signature, and macOS kills the app ("Invalid Page") when it loads it.
codesign_framework_binaries() {
  local framework name
  while IFS= read -r -d '' framework; do
    name="$(basename "$framework" .framework)"
    find "$framework/Versions" -mindepth 2 -maxdepth 2 -type f -name "$name" \
      -exec codesign "$@" {} +
  done < <(find "$contents" -type d -name "*.framework" -print0)
}

log "Removing the existing signatures of $main_app..."
find "$contents" -type f \( -name "*.dylib" -o -name "*.so" \) \
  -exec codesign --remove-signature {} +
find "$contents" -type d -name "*.framework" -exec codesign --remove-signature {} +
find "$contents" -type d -name "*.app" -exec codesign --remove-signature {} +
codesign_framework_binaries --remove-signature

# codesign refuses to sign anything that contains a not yet signed item ("code
# object is not signed at all, in subcomponent: ..."). PySide6 has nested apps
# (Assistant, Designer, Linguist), so the order is: libraries, nested apps, the
# binaries of the frameworks, and the frameworks.
log "Signing the libraries, nested apps and frameworks of $main_app..."
adhoc=(--sign - --force --options linker-signed)
find "$contents" -type f \( -name "*.dylib" -o -name "*.so" \) \
  -exec codesign "${adhoc[@]}" {} +
find "$contents" -type d -name "*.app" -exec codesign "${adhoc[@]}" {} +
codesign_framework_binaries "${adhoc[@]}"
find "$contents" -type d -name "*.framework" -exec codesign "${adhoc[@]}" {} +

log "Signing $main_app..."
hardened=(--sign - --force --deep --options runtime --entitlements "$entitlements")
codesign "${hardened[@]}" "$main_app"

for app in "$apps_folder"/*.app; do
  if [ "$app" != "$main_app" ]; then
    log "Signing $app..."
    codesign "${hardened[@]}" "$app"
  fi
done

log "Verifying the signatures..."
codesign --verify --deep --strict --verbose=2 "$main_app"
# Verifying DisplayCAL.app doesn't check the signatures of the libraries in its
# Resources folder, only that the files didn't change.
find "$contents" -type f \( -name "*.dylib" -o -name "*.so" \) \
  -exec codesign --verify --strict {} +
codesign_framework_binaries --verify --strict
for app in "$apps_folder"/*.app; do
  if [ "$app" != "$main_app" ]; then
    # `--strict` always rejects these, as their symlinks point outside of the app.
    codesign --verify --verbose=2 "$app"
  fi
done
log "All signatures are valid"

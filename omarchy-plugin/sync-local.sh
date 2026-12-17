#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="${SCRIPT_DIR}/sixpanes.milo"
DEST_DIR="${HOME}/.config/omarchy/plugins/sixpanes.milo"

mkdir -p "${DEST_DIR}/i18n" "${DEST_DIR}/icons"
cp "${SRC_DIR}/manifest.json" "${DEST_DIR}/manifest.json"
cp "${SRC_DIR}/BarWidget.qml" "${DEST_DIR}/BarWidget.qml"
cp "${SRC_DIR}/i18n/en.json" "${DEST_DIR}/i18n/en.json"
cp "${SRC_DIR}/icons/milo-puppy.svg" "${DEST_DIR}/icons/milo-puppy.svg"

if command -v omarchy >/dev/null 2>&1; then
  omarchy plugin validate "${DEST_DIR}"
  omarchy restart shell
  echo "Synced sixpanes.milo -> ${DEST_DIR} and restarted Omarchy shell."
else
  echo "Synced sixpanes.milo -> ${DEST_DIR} (omarchy CLI not found; skipped validate/restart)."
fi

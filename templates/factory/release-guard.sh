#!/usr/bin/env bash
# Example guard to copy into a reviewed mobile project; call FIRST in the
# dedicated Codemagic workflow, before dependencies/signing/build/publishing.
set -euo pipefail
[[ $# == 1 && ( "$1" == ios || "$1" == android ) ]]
[[ "${CM_TRIGGER_SOURCE:-}" == api ]]
[[ "${FACTORY_COMMIT:-}" =~ ^[0-9a-f]{40}$ ]]
[[ "$(git rev-parse HEAD)" == "$FACTORY_COMMIT" ]]
[[ "${FACTORY_RELEASE_ID:-}" =~ ^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$ ]]
[[ "${FACTORY_VERSION:-}" =~ ^(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})$ ]]
[[ "${FACTORY_BUILD_NUMBER:-}" =~ ^[1-9][0-9]{0,9}$ ]]
(( FACTORY_BUILD_NUMBER <= 2100000000 ))
if [[ "$1" == android ]]; then
  [[ "${GOOGLE_PLAY_TRACK:-internal}" == internal ]]
fi
printf 'Factory release input checked: %s %s (%s)\n' "$FACTORY_RELEASE_ID" "$FACTORY_VERSION" "$FACTORY_BUILD_NUMBER"
# Project-specific steps must verify package/bundle ID, actual binary version,
# signing and test results before publishing; this guard does not do those.

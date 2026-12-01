#!/usr/bin/env bash
# Build and push the image by hand (the release workflow does this on version tags).
#   scripts/release-image.sh 1.0.0 [ghcr.io/OWNER/campaign]
set -euo pipefail
version=${1:?Usage: scripts/release-image.sh VERSION [IMAGE]}
image=${2:-ghcr.io/studioappsorg/campaign}
major=${version%%.*}
minor=${version%.*}
cd "$(dirname "$0")/.."
# Installs from before the rename to Campaign pull ghcr.io/studioappsorg/mailstudio until the
# installer is run again on them, so the default image is pushed under that name too.
old=""
if [ "$image" = "ghcr.io/studioappsorg/campaign" ]; then old=ghcr.io/studioappsorg/mailstudio; fi
tags=()
for name in "$image" ${old:+"$old"}; do
  tags+=(--tag "$name:$version" --tag "$name:$minor" --tag "$name:$major" --tag "$name:latest")
done
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  --file server/Dockerfile \
  "${tags[@]}" \
  --push .

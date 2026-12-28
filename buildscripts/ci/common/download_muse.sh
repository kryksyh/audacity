#!/usr/bin/env bash
set -euo pipefail

# Keep the package, framework sources and dependency manifest in sync.
test "$(git rev-parse HEAD:muse)" = d9586fd6b1ef4366d519a33d415209df9f4de940
test "$(git rev-parse HEAD:muse_deps)" = 944995df0a8bf92fb8675a4cad4630f140bfa06e
git submodule update --init --depth 1 muse_deps

release=audacity-d9586fd6b1ef-52301406332
asset="muse-$1.tar.gz"
echo "Fetching $asset from kryksyh/muse_framework release $release"
curl -fLsS --retry 4 -o "$asset" \
    "https://github.com/kryksyh/muse_framework/releases/download/$release/$asset"
cmake -E sha256sum "$asset" | tr -d '\r' | grep -Fxf - buildscripts/ci/common/muse.sha256
mkdir -p muse
tar -xzf "$asset" -C muse
rm "$asset"

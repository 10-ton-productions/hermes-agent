#!/bin/bash
# Build the 10 Ton Hermes image: upstream release image + this branch's patched files.
# Usage: deploy/build.sh [--push]   (run from anywhere inside the checkout)
# The COPY list is generated from `git diff --name-only $UPSTREAM_TAG`, so every patched file is
# baked in and nothing is bind-mounted at runtime. Tag = upstream tag + branch commit.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
source deploy/upstream.env   # UPSTREAM_TAG, UPSTREAM_IMAGE (digest-pinned)
[ -z "$(git status --porcelain -- . ':!deploy')" ] || { echo "build.sh: uncommitted source changes" >&2; exit 1; }
rev=$(git rev-parse HEAD); short=${rev:0:10}
# Only files the image ships: tests/, website/ and docs *.md are in .dockerignore, so COPY would not find them.
files=$(git diff --name-only "$UPSTREAM_TAG" -- . ':!deploy' ':!.github' ':!tests' ':!website' \
  | awk '!/\.md$/ || /^(optional-)?skills\//')
pyfiles=$(printf '%s\n' $files | grep '\.py$')
gen=deploy/.Dockerfile.gen
{
  echo "FROM $UPSTREAM_IMAGE"
  for f in $files; do echo "COPY --chown=root:root --chmod=644 $f /opt/hermes/$f"; done
  echo "COPY --from=$UV_IMAGE /uv /usr/local/bin/uv"
  echo "RUN /opt/hermes/.venv/bin/python -m compileall -q $(printf '/opt/hermes/%s ' $pyfiles)"
  echo "LABEL org.opencontainers.image.source=https://github.com/10-ton-productions/hermes-agent-10ton \\"
  echo "      org.opencontainers.image.revision=$rev \\"
  echo "      org.opencontainers.image.version=$UPSTREAM_TAG-10ton.$short \\"
  echo "      com.10ton.upstream.image=$UPSTREAM_IMAGE"
} >"$gen"
tag=${IMAGE_REPO:-hermes-agent-10ton}:$UPSTREAM_TAG-10ton.$short
docker build -q -f "$gen" -t "$tag" . >/dev/null
echo "built $tag id=$(docker image inspect -f '{{.Id}}' "$tag")"
if [ "${1:-}" = "--push" ]; then
  docker push -q "$tag" >/dev/null
  echo "pushed $(docker image inspect -f '{{index .RepoDigests 0}}' "$tag")"
fi

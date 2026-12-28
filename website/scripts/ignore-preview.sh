#!/bin/sh
# Vercel runs this from the configured website root. Exit 1 requests a build.
[ "$VERCEL_ENV" = preview ] || exit 1
[ "$CGC_FORCE_PREVIEW" != 1 ] || exit 1
base=$VERCEL_GIT_PREVIOUS_SHA
if [ -z "$base" ]; then
    base=$(git merge-base HEAD origin/main) || exit 1
fi
git rev-parse --verify --quiet "$base^{commit}" >/dev/null || exit 1
git diff --quiet "$base" HEAD -- . && exit 0
exit 1

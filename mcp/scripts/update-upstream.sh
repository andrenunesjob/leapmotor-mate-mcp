#!/usr/bin/env bash
# Run in a clean maintenance clone with local main and mcp branches.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
tag=${1:-}
if [[ $# != 1 || ! "$tag" =~ ^[[:alnum:]][[:alnum:]._-]*$ ]] || ! git check-ref-format "refs/tags/$tag"; then
    echo "Usage: mcp/scripts/update-upstream.sh <release-tag>" >&2
    exit 2
fi
branch="upstream/$tag"
if [[ -n $(git status --porcelain) ]] || git show-ref --verify --quiet "refs/heads/$branch"; then
    echo "Use a clean checkout and a new release branch." >&2
    exit 1
fi
git rev-parse --verify "refs/heads/mcp^{commit}" >/dev/null
git fetch --no-tags upstream refs/heads/main:refs/remotes/upstream/main "refs/tags/$tag:refs/tags/$tag"
release=$(git rev-parse --verify "refs/tags/$tag^{commit}")
if ! git merge-base --is-ancestor refs/heads/main refs/remotes/upstream/main; then
    echo "Local main diverged from upstream/main. Stopping." >&2
    exit 1
fi
if git merge-base --is-ancestor "$release" refs/heads/mcp; then
    echo "Release already included in mcp." >&2
    exit 1
fi
git switch main
git merge --ff-only refs/remotes/upstream/main
git switch -c "$branch" refs/heads/mcp
if ! git merge --no-ff --no-edit "$release"; then
    echo "Merge stopped. Unmerged paths:" >&2
    git diff --name-only --diff-filter=U >&2
    exit 1
fi
python -m pytest -q
python -m pytest -q mcp/tests
python3 mcp/scripts/check_docs.py .
docker build -f mcp/Dockerfile -t leapmotor-mate-mcp:upstream-test .

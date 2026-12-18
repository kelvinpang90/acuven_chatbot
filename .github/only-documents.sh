#!/usr/bin/env bash
# Writes docs_only=true|false to the step's outputs, for ci.yml's jobs.
#
# A PR that changes only Markdown or the task contract skips the steps that ask:
# nothing they run reads those files, and more than half of the PRs are such.
# The jobs themselves still run and pass, a required check waiting for them.
# Anything else, a push to master, or a comparison that fails runs it all.
# Needs the PR's merge commit and its parents (checkout's fetch-depth: 2).
docs_only=false
if [ "$GITHUB_EVENT_NAME" = pull_request ] \
  && git rev-parse -q --verify HEAD^1 >/dev/null \
  && ! git diff --quiet HEAD^1 HEAD \
  && git diff --quiet HEAD^1 HEAD -- . ':(exclude)*.md' ':(exclude).platform/tasks.yaml'; then
  docs_only=true
fi
echo "docs_only=$docs_only" | tee -a "$GITHUB_OUTPUT"

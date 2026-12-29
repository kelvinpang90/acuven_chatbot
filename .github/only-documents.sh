#!/usr/bin/env bash
# Writes docs_only and no_page_words, each true|false, to the step's outputs, for
# ci.yml's jobs.
#
# A PR that changes only Markdown or the task contract skips the steps that ask:
# nothing they run reads those files, and more than half of the PRs are such.
# The jobs themselves still run and pass, a required check waiting for them.
# no_page_words is docs_only with nothing changed under docs/design/, where the
# page tests read the words and drawings they hold the pages to.
# Anything else, a push to master, or a comparison that fails runs it all.
# Needs the PR's merge commit and its parents (checkout's fetch-depth: 2).
docs_only=false
no_page_words=false
if [ "$GITHUB_EVENT_NAME" = pull_request ] \
  && git rev-parse -q --verify HEAD^1 >/dev/null \
  && ! git diff --quiet HEAD^1 HEAD \
  && git diff --quiet HEAD^1 HEAD -- . ':(exclude)*.md' ':(exclude).platform/tasks.yaml'; then
  docs_only=true
  if git diff --quiet HEAD^1 HEAD -- docs/design; then
    no_page_words=true
  fi
fi
printf 'docs_only=%s\nno_page_words=%s\n' "$docs_only" "$no_page_words" | tee -a "$GITHUB_OUTPUT"

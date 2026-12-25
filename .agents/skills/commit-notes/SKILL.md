---
name: commit-notes
description: Commit rules for this repo (EmbeddedRig) - Conventional Commits with the repo's scopes, smallest semantically coherent commits that each pass the checks, and how to check them. Use whenever preparing, staging, checking or writing a commit here; together with any personal commit skill, where these rules win for this repo.
---

# Commit notes for EmbeddedRig

Agents may commit in this repo without asking first, once a unit of work is finished and the
checks pass. Where a personal or global commit skill says otherwise (e.g. "stage only"), this
file wins here. Never rewrite history that was pushed, and leave the user's unrelated
uncommitted work alone.

## 1. Plan the split

Look at `git status` and `git diff` (staged, unstaged, untracked). Group the changes by
**semantic intent**, not by file or folder:

- One commit = one coherent change: a feature, a fix, a refactor, a docs update.
- Make it the **smallest** group that still makes sense on its own and passes the checks.
- Tests go in the same commit as the code they test.
- Docs and config that a change needs go with that change. Standalone docs get their own commit.
- Order the commits so every one of them builds on its own (interfaces before users, etc.).
- Unrelated changes (formatting, drive-by fixes) get their own commit.

## 2. Make each commit

For each group, in order:

1. Stage explicit paths: `git add <paths>` (no interactive `-p`).
2. Check the staged state alone, in a scratch worktree (never stash the user's work):
   ```sh
   REPO=$(pwd); WT=$(mktemp -d)/wt
   git worktree add --detach "$WT" HEAD
   git diff --cached --binary | (cd "$WT" && git apply --index)
   (cd "$WT" && export PYTHONPATH="$WT/src" && "$REPO"/.venv/bin/pytest -q -n 4 --dist loadfile &&
     "$REPO"/.venv/bin/lint-imports && "$REPO"/.venv/bin/ruff check src tests)
   git worktree remove --force "$WT"
   ```
   If `pyproject.toml` entry points changed, run `.venv/bin/pip install -e . -q` first.
   If the checks fail, fix the split (or the code) and repeat. Never commit a failing state.
   For a new test, show once that it fails without the change it covers.
3. Commit with the message format below.

## 3. Message format

```
<type>(<scope>): <summary>

<optional body>
```

- **type**: `feat`, `fix`, `refactor`, `perf`, `test`, `docs`, `build`, `ci`, `chore`, `style`.
- **scope**: the architecture layer or area: `core`, `config`, `factory`, `bench`, `device`,
  `api`, `mcp`, `pytest`, `cli`, `sim`, `profiles`, `testing`. Omit it if the change spans many.
- **summary**: imperative, lowercase, no trailing period, at most 72 characters. Say *what
  changes in behaviour or capability*, not which files were touched.
- **body** (optional): 1–3 short lines on what and why, when the summary isn't enough. No
  file-by-file lists, no implementation narration.
- Breaking change: `type(scope)!: ...` plus a `BREAKING CHANGE: ...` footer.
- No attribution or co-author lines.

Good: `feat(factory): explain why each candidate implementation was rejected`
Bad: `update factory.py and registry.py`, `feat: changes`, `WIP`

## Don't

- Commit `.venv/`, caches, secrets or tokens.
- Mix a refactor with a behaviour change in one commit.
- Amend or rewrite commits that were pushed.

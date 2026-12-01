---
name: organize-commits
description: "Analyze uncommitted git changes (modified, deleted, untracked) and organize them into clean, logically grouped, dependency-ordered git commits."
---

# Organize & Split Git Commits Workflow (`/organize-commits`)

Use this workflow when you have accumulated many modified, deleted, or untracked files in the working tree and want to split them into clean, reviewable, dependency-ordered git commits instead of one giant commit.

---

## Workflow Objectives

1. **Full Change Audit**: Inspect every modified, deleted, already-staged, and untracked file plus recent commit history.
2. **Dependency-Safe Grouping**: Partition 100% of pending files into cohesive, logical commits ordered from foundational layers up to API wiring, pairing tests with the features they validate.
3. **Zero-Mistake Execution**: Verify exact staged file sets before every commit after explicit user approval, without ever pushing automatically.

---

## Strict Rules

- **Never commit without approval**: Present the proposed commit breakdown first and wait for user confirmation before running `git add` or `git commit`.
- **100% File Accounting**: Every pending file (`modified`, `deleted`, `untracked`) must appear in **exactly one** commit stage—zero missing files, zero duplicates.
- **Protect Secrets & Artifacts**: Flag any untracked sensitive or local-only files (`.env`, private keys, large logs, caches) before staging; suggest `.gitignore` or exclusion instead of committing them.
- **No Unrequested Push**: Only create local commits. Never run `git push` unless the user explicitly asks.
- **Preserve Existing Staged State**: If the staging area already has files (`git diff --cached --name-only` is non-empty), inform the user first and ask whether to treat them as Commit 1 or reset staging (`git reset`) before reorganizing.

---

## Step-by-Step Execution Guide for Agent

### Step 1: Inspect Repository State & History
Run read-only git inspection commands to capture the full picture:

```bash
git status
git diff --cached --name-only
git diff --stat
git ls-files --others --exclude-standard
git log -n 15 --oneline
```

### Step 2: Analyze Diffs & Cross-File Dependencies
Inspect the actual diffs (`git diff -- <area>`) and imports of untracked files rather than guessing solely from filenames:

1. **Identify Distinct Themes**: Group changes by cohesive concern (docs/skills, config/plans, bug fixes/refactors, domain models/schemas, individual workflows/features, chatbot/agent wiring, DI/workers, routers/API tests).
2. **Check Import Order (Topological Sorting)**:
   Verify that earlier commits do not import modules introduced in later commits. Follow a clean bottom-up order:
   - Agent instructions, docs, and skills (`.agents/`, `README.md`)
   - Plan/budget configs, dependencies, Docker, `.env.example`, `settings.py`, `tests/conftest.py`
   - Low-level integrations, bug fixes, retries, repository/service refactors + their unit tests
   - Shared domain foundations (enums, models, repositories, schemas, exceptions)
   - Core orchestration/workflow infrastructure & feature modules + their workflow tests
   - Feature consumers / agent graph integrations
   - Shared DI container & background worker entrypoints
   - FastAPI routers, `main.py`, request dependencies & API tests
3. **Handle Shared / Multi-Feature Files**:
   - Prefer clean file-level commits whenever possible.
   - If a single file legitimately spans two unrelated commits, either place it in the earliest commit where all its dependencies exist, or explicitly call out partial hunk staging (`git add -p <file>`) if strict separation is requested.
4. **Verify 100% Coverage**:
   Cross-check the union of all planned stage file lists against `git diff --name-only HEAD` + `git ls-files --others --exclude-standard` so missing files and extra files are both empty.

### Step 3: Present the Proposed Commit Plan
Present a numbered breakdown to the user containing for each commit stage:
- **Commit title & scope** (following the repository's commit style from `git log`, typically Conventional Commits such as `feat(scope): ...`, `refactor(scope): ...`, `chore(scope): ...`, `docs(scope): ...`, `fix(scope): ...`)
- **Short summary** of what the commit covers and why it sits at this position in the order
- **Exact file list** (including deleted files explicitly marked as deleted)
- **Copy-pasteable `git add -- ...` and `git commit -m "..."` commands**

End by asking the user whether to:
1. Execute all commits sequentially as proposed,
2. Stage only Commit 1 for manual review, or
3. Merge, split, or rename any commit stages first.

### Step 4: Execute Commits Safely (Only After User Approval)
Once the user confirms:

1. Check `.git/hooks` for active pre-commit/commit-msg hooks that could modify files or reject messages.
2. Execute each stage sequentially using strict verification:
   - Verify `git diff --cached --name-only` is empty before staging the next commit.
   - Stage only the exact files for that commit: `git add -- <files>` (works for modified, untracked, and deleted paths).
   - Verify `set(staged_files) == set(expected_files)` before committing; abort immediately on any mismatch.
   - Run `git commit -m "<commit message>"`; abort immediately on non-zero exit code.
3. Keep the rest of the commits untouched if any commit fails so the user gets a clear error report without scrambling later stages.

### Step 5: Final Verification & Report
After all commits complete, verify the final state:

```bash
git log -n <N+2> --oneline
git status -s
```

Report back to the user with:
- Each created commit hash (`short SHA`), commit message, and file count.
- Confirmation that `git status` is clean (or note any intentionally excluded files).
- Reminder that commits are local on the current branch and ready for testing (`pytest`) and `git push` when desired.

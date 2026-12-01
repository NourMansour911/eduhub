---
name: update-readme
description: "Inspect committed and uncommitted changes since the last README update, keep portfolio-grade root and subsystem READMEs in sync with verified facts and valid links."
---

# Update README & Portfolio Documentation Workflow (`/update-readme`)

Use this workflow to keep root [`README.md`](../../README.md) and subsystem READMEs accurate, scannable, and portfolio-ready for engineering hiring managers, senior reviewers, and collaborators.

---

## Documentation Placement Principles (Hub-and-Spoke)

Give every layer of documentation its proper home and importance instead of crowding everything into one monolithic file:

1. **Root `README.md` (Executive Portfolio Showcase & Architecture Hub)**
   - **Audience**: Recruiters, hiring managers, and engineers evaluating system design in 60-90 seconds.
   - **Include**: Concise value proposition, end-to-end Mermaid system diagram, **Key Engineering Decisions & Trade-offs** (why Temporal vs `asyncio.create_task`, DAG vs ReAct, retry splits, guardrails, DI), capability highlights, subscription/budget overview, categorized API map, Quickstart (Docker + Python + CI tests), verified repo tree, and navigation links to subsystem READMEs.
   - **Avoid**: Deep internal code walkthroughs, exhaustive DTO field listings, or unverified marketing claims.

2. **Dedicated Subsystem READMEs (Deep Technical Reference)**
   - Place user-facing feature READMEs inside the package they document and link them cleanly from root `README.md`:
     - Chatbot orchestration: `src/services/chatbot/CHATBOT_README.md`
     - Agentic RAG engine: `src/services/chatbot/agents/rag/RAG_README.md`
     - Temporal workflows & resilience: `src/temporal/TEMPORAL_README.md`
     - Student-facing async workflows: `src/services/tasks/TASKS_README.md`
     - Container / deployment guides: `docker/README.md`, `deploy/README.md`
   - When a major new feature or infrastructure subsystem is added, create a focused `<SUBSYSTEM>_README.md` in its module directory and register it in root `README.md`'s documentation table rather than bloating root `README.md`.

3. **Internal Engineering Knowledge (`.agents/`)**
   - Keep design discussions, implementation plans, coding rules, and reusable implementation skills inside `.agents/docs/`, `.agents/instructions/`, and `.agents/skills/` (never duplicate those internal docs as top-level project READMEs).

---

## Step-by-Step Execution Guide for Agent

### Step 1: Locate the Last `README.md` Commit
Run the git command below to find the last commit that modified `README.md`:

```bash
git log -1 --format="%H %cd %s" -- README.md
```

If `README.md` has no history, inspect the last 15 commits:

```bash
git log -n 15 --oneline
```

### Step 2: Inspect Both Committed History AND Uncommitted Workspace Changes
Uncommitted refactors and newly created files often contain major features not yet committed. Always inspect both:

```bash
# Committed changes since last README update
git log <LAST_README_COMMIT>..HEAD --oneline
git diff --stat <LAST_README_COMMIT>..HEAD

# Uncommitted working tree changes & untracked files
git status --short
git diff --stat
```

### Step 3: Inventory Existing READMEs, Routes, Infra, and Tests
Before planning updates, check actual files on disk (never rely on memory or old plan drafts):
- Existing README files across the repository (`README.md`, `*_README.md`, `docker/README.md`, `deploy/README.md`).
- FastAPI router definitions (`src/routers/*.py`) for exact routes and HTTP status codes.
- Core config (`src/core/settings.py`, `src/core/plans.py`, `src/core/container.py`).
- Compose/Docker configs (`docker/docker-compose.example.yml`, `deploy/docker-compose.yml`, `docker/litellm/litellm_config.yaml`, `docker/api/Dockerfile`).
- CI & test suite (`.github/workflows/ci.yml`, `tests/`).

### Step 4: Plan & Apply Synchronized Updates
Update root `README.md` and every impacted subsystem README cleanly:
- Keep architectural diagrams (Mermaid), route tables, env file instructions, retry/plan configs, and directory trees strictly aligned with disk reality.
- Preserve existing clean sections in subsystem READMEs while rewriting stale flows (e.g., replaced background mechanisms, changed HTTP error codes, renamed modules, added workflows/tools/Docker services).
- Emphasize concrete engineering trade-offs (**Why** a design choice solves a real production failure mode) with concise, factual prose.

### Step 5: Mandatory Accuracy & Verification Gate
Before finishing and reporting to the user:
1. **Zero Stale/Invented Facts**: Every file path, symbol name, route, plan quota, env file, Docker service, and command cited in any README must be directly verified on disk in the current session.
2. **Automated Relative Link Audit**: Parse all Markdown links (`[label](relative-path)`) across `README.md` and every modified/created `*_README.md` (ignoring `http(s)://`, `#anchors`, and code spans) and verify every target path resolves cleanly on disk.
3. **Suite Check (If Cited)**: Never cite test pass counts unless `pytest` / `ruff` were executed against the current workspace and observed passing with zero unexpected failures.
4. Report updated and created files with clickable `file:///` links and concise notes on what changed in each location.

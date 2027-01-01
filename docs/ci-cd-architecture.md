# Polyglot Organization CI/CD Architecture

This document records the cross-repository CI/CD topology hosted in `polyglot-acp/.github`.

## Agreed Decisions

1. **Central orchestration, per-product Releases:** Cross-repo verification and future release orchestration live in `polyglot-acp/.github/.github/workflows/`. Released artifacts publish to each product's own GitHub Releases:
   - **Desktop (`client + webview-cef [+ acpd-ffi]`)** → `polyglot-acp/polyglot-client`
   - **Server (`relay` standalone & `full` bundled with `acpd-daemon`)** → `polyglot-acp/polyglot-server`
   - **Standalone `polyglot-acpd`** → `polyglot-acp/polyglot-acpd`
2. **Server artifact formats (for upcoming Release Orchestrator):**
   - Multi-platform binary archives (`.tar.gz` / `.zip` + `.sha256`) for both `relay` and `full` variants.
   - Multi-arch GHCR container images (`ghcr.io/polyglot-acp/polyglot-server`) distinguishing `:relay` (minimal `scratch` image) and `:full` (bundled with `polyglot-acpd` daemon).
3. **Cross-repo credentials:**
   - **Read-only cross-repo checkouts** across the 6 public repositories require no token and use public-repo GitHub Actions runners.
   - **Write operations** (triggering `repository_dispatch`, opening bump PRs, publishing cross-repo Releases) use an **Organization-level GitHub App** via `actions/create-github-app-token`.
4. **Decoupled repos:** `polyglot-pet-luruka` remains private and independently managed (loaded at runtime as `.pet.zip`).

---

## Implemented Workflows (Batch 1: Cross-Repo Contract & Integration)

### 1. `.github/workflows/integration.yml`
Runs cross-repo verification across `polyglot-acpd`, `polyglot-server`, and `polyglot-client` (default `main`, overridable via `workflow_dispatch` inputs or `repository_dispatch` `client_payload`) using each repository's native toolchain:
- **`acpd-rust`**: `cargo test --workspace` and `cargo run -p acpd-daemon -- --check`
- **`server-go`**: `go vet ./...` and `go test -race -count=1 ./...`
- **`client-acp`**: `dart analyze --fatal-infos` and `dart test` in `polyglot-client/packages/acp`

*(Schema/YAML/fixture validation already lives in `polyglot-acpd/.github/workflows/ci.yml`; real cross-repo E2E jobs will plug into `integration.yml` directly once C2C/C2S runtime wiring lands.)*

### 2. `.github/workflows/dispatch-integration.yml` (Reusable Workflow)
Called by `polyglot-acpd`, `polyglot-server`, and `polyglot-client` after `main` CI passes to emit a `repository_dispatch` event to `polyglot-acp/.github`.

Child repo dispatch jobs are guarded by `vars.POLYGLOT_APP_ID != ''`, so existing repo CI stays green before the Org GitHub App is configured and activates automatically once configured.

### 3. `tools/polyglot_guard.py` & `.github/workflows/reusable-guard.yml` (Shared Engineering Guard)
Org-wide, zero-dependency Python 3 stdlib engineering guardrail and reusable `workflow_call` workflow enforcing structural invariants without hand-maintained filename allowlists or keyword blacklists:
- **`arch` (Hard Structural Gates + Advisory Telemetry)**:
  - **Hard Gates (blocking, non-zero exit — strictly 2 invariants)**:
    1. **No new cross-file dependency cycles** via iterative Tarjan SCC (Dart + TS/JS), diff-only against `--base` by default, with optional `--require-zero-cycles` for repositories that have cleared legacy cycles.
    2. **No newly added hand-written Dart `part` / `part of` directives** in PR diffs (exempting standard code-generator bridges such as `.g.dart` / `.freezed.dart`).
  - **Advisory Telemetry (read-only review hints, never fails CI)**:
    - Monotonic structural health signals on added/modified production files (internal import fan-out, per-class mutable instance fields, per-function cognitive complexity and parameter count) and sibling directory `README.md` registration reminders for newly added production files. Keeping these advisory prevents metric-gaming splits (barrel forwarding or `StateBag` wrappers) while giving reviewers a clear structural map.
  - **PR Visibility (`--github-annotations` & `--markdown-out`)**:
    - Emits native GitHub inline `::error` (blocking) and `::notice` (advisory, truncated cleanly at GitHub's 10-notice per-step limit) annotations, appends a collapsible Markdown report to `$GITHUB_STEP_SUMMARY`, and upserts a single sticky PR comment tagged `<!-- polyglot-guard-advisory -->` (skipping comments when 0 findings exist, updating stale comments to "All Advisories Cleared" once resolved, and gracefully degrading to Step Summary + `::notice` on HTTP 403 / fork PRs).
- **`stress` (Flake-Detection Harness)**:
  - Auto-discovers changed test files relative to `--base` (`*_test.dart`, `*_test.go`, `*.test.ts(x)` / `*.spec.ts(x)`, Python `unittest`) or wraps any custom command after `--`, and supports `--plan-json` to emit target discovery + distinct per-round ordering seeds for parallel CI fan-out.
  - Pins test subprocesses to 1–2 logical CPUs (`taskset`/`os.sched_setaffinity` on Linux, Win32 `SetProcessAffinityMask` on Windows), injects per-run ordering seeds, optionally adds controlled CPU + `fsync` jitter with strict process-tree and temp-dir cleanup, and stops on first failure with a one-line reproducer command.
  - In `.github/workflows/reusable-guard.yml`, flake stress executes as a 3-stage pipeline: `Flake Stress Plan` (`stress-plan`, lightweight Python-only target discovery + distinct seed generation) → `Flake Stress Round <i/N>` (`stress-round`, parallel matrix running all `stress_runs` rounds concurrently, default `5`, skipped only when `has_targets == 'false'`) → `Flake Stress Guard` (`stress`, fail-closed aggregator preserving the required caller check name `<Caller Job> / Flake Stress Guard` and failing on any upstream failure, cancellation, or unexpected skip).
- **Self-test CI**: `.github/workflows/guard-ci.yml` runs `tools/test_polyglot_guard.py` on both `ubuntu-latest` and `windows-latest` and self-invokes `./.github/workflows/reusable-guard.yml` to verify parallel 5-round execution, zero-changed-tests skip semantics, and `run_stress: false` behavior.

Minimal caller integration (grant optional `pull-requests: write` to enable sticky PR comments; omitting it degrades cleanly to inline `::notice` + Job Summary):

```yaml
jobs:
  guard:
    permissions:
      contents: read
      pull-requests: write # optional; enables sticky PR advisory comments
    uses: polyglot-acp/.github/.github/workflows/reusable-guard.yml@main
    with:
      run_arch: true
      run_stress: false
```

### 4. `actions/check-main-skip` (Shared `main` Duplicate-Test Skip Action)
Org-wide composite action (`polyglot-acp/.github/actions/check-main-skip@main`) that determines whether a `push` to `main` can safely skip duplicate test execution after a pull request merges, without duplicating evaluation scripts across repositories or maintaining fragile language-specific lockfile allowlists/blocklists.

- **Cache-Hit-First Caller Contract**: Floating toolchain channels (such as `dtolnay/rust-toolchain@stable` or Flutter `stable`) can rotate cache keys even when no lockfile changes. Callers must therefore restore all required caches **first**, invoke `polyglot-acp/.github/actions/check-main-skip@main` with `check-name`, and skip tests **only** when **both** every required cache reports `cache-hit == 'true'` **and** this action outputs `skip == 'true'`.
- **Fail-Open GitHub Invariants**: Outputs `skip='true'` only when all five checks hold (and fails open to `skip='false'` on any mismatch, missing input, or API exception):
  1. Event is `push` to `refs/heads/main` with valid non-zero 40-hex `sha`, matching `payload.after` (when present), and valid non-zero 40-hex `payload.before`.
  2. Paginated `listPullRequestsAssociatedWithCommit` finds a unique merged PR targeting `main` whose `merge_commit_sha` equals `context.sha`.
  3. The `main` commit's Git tree SHA equals the PR head commit's Git tree SHA identically.
  4. Paginated `checks.listForRef` (`filter: 'all'`) on the PR head commit finds the latest `github-actions` (`app.slug === 'github-actions'`) check run with exact `name === check-name` in `status === 'completed'` and `conclusion === 'success'`.
  5. `compareCommitsWithBasehead(before...sha)` returns `status === 'ahead'`, `files.length < 300` (below GitHub's 300-file Compare API truncation cap), and zero changed or renamed files under `.github/` (checking both `filename` and `previous_filename`).
- **Self-test CI**: `.github/workflows/guard-ci.yml` executes `node --test actions/check-main-skip/check-main-skip.test.js` and smoke-invokes `./actions/check-main-skip` on both `ubuntu-latest` and `windows-latest`.

Minimal caller integration:

```yaml
jobs:
  test:
    permissions:
      contents: read
      checks: read
      pull-requests: read
    steps:
      - uses: actions/checkout@v4
      - id: cache
        uses: actions/cache@v4
        with:
          path: ...
          key: ...
      - id: main_skip
        uses: polyglot-acp/.github/actions/check-main-skip@main
        with:
          check-name: "My PR Check Name"
      - name: Run tests
        if: ${{ !(steps.cache.outputs.cache-hit == 'true' && steps.main_skip.outputs.skip == 'true') }}
        run: ...
```

---

## One-Time Org GitHub App Setup

To enable automatic `repository_dispatch` triggers from child repositories (and future cross-repo Releases):

1. In GitHub **Organization Settings (`polyglot-acp`) → Developer settings → GitHub Apps → New GitHub App**:
   - **Name:** `polyglot-acp-ci-bot` (or any unique name)
   - **Homepage URL:** `https://github.com/polyglot-acp`
   - **Webhook:** Uncheck *Active*
   - **Repository permissions:**
     - **Contents:** Read and write *(required for `repository_dispatch` and future Release publishing / bump PRs)*
     - **Pull requests:** Read and write *(for future dependency bump PRs)*
     - **Metadata:** Read-only *(auto-selected)*
   - **Where can this GitHub App be installed?** *Only on this account*
2. Generate and download a **Private Key (`.pem`)**, and note the **App ID**.
3. **Install the App** on the `polyglot-acp` organization, granting access to the public repositories (`All repositories` or explicitly `.github`, `polyglot-acpd`, `polyglot-server`, `polyglot-client`, `polyglot-webview-cef`, `polyglot-chips`).
4. In **Organization Settings → Secrets and variables → Actions**:
   - Add **Organization variable**: `POLYGLOT_APP_ID` = `<App ID>` (visible to selected/all public repos)
   - Add **Organization secret**: `POLYGLOT_APP_PRIVATE_KEY` = `<contents of .pem>` (visible to selected/all public repos)

---

## Planned Next Batches (Not Yet Created)

- **Batch 2 — `release-orchestrator.yml`**: Platform-aware Desktop (`client + webview-cef [+ acpd-ffi]`), Relay Server (`server`), and Full Server (`server + acpd-daemon`) archives + GHCR `:relay`/`:full` images.
- **Batch 3 — `cef-bump.yml` & `chips-validate.yml`**: Automated `webview_cef` tag bump PRs to `polyglot-client` (and disabling upstream `publish.yaml`), plus `polyglot-chips` YAML/SVG CI validation.

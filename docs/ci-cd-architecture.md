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

# `actions/check-main-skip`

Shared GitHub Actions composite action that determines whether a `push` to `main` can safely skip duplicate test execution because the exact Git tree was already verified on a uniquely merged pull request head commit and no `.github/` files changed.

## Files

- `action.yml` — Composite action entrypoint invoking `check-main-skip.js` via `actions/github-script@v7` using `github.action_path` passed through environment variables.
- `check-main-skip.js` — Fail-open evaluator implementing the five GitHub API/event invariants.
- `check-main-skip.test.js` — `node --test` unit test suite covering every invariant, pagination, latest-run selection, `.github/` renames, Compare API truncation, and API error fail-open behavior.

## Caller Contract (Cache-Hit First)

This action deliberately contains **no** language-specific lockfile or manifest filename lists (`Cargo.lock`, `pubspec.lock`, `package-lock.json`, `go.sum`, etc.). Floating toolchain channels (such as `dtolnay/rust-toolchain@stable` or Flutter `stable`) can rotate cache keys even when no lockfile changes.

Callers must:

1. Restore every required build/dependency cache **first**.
2. Call `polyglot-acp/.github/actions/check-main-skip@main` with the exact PR check-run name.
3. Skip test execution **only** when **both** every required cache reports `cache-hit == 'true'` **and** this action outputs `skip == 'true'`.

```yaml
permissions:
  contents: read
  checks: read
  pull-requests: read

steps:
  - name: Restore caches
    id: deps_cache
    uses: actions/cache@v4
    with:
      path: ...
      key: ...

  - name: Check duplicate-test skip eligibility
    id: main_skip
    uses: polyglot-acp/.github/actions/check-main-skip@main
    with:
      check-name: "Rust Workspace Tests"

  - name: Run tests
    if: ${{ !(steps.deps_cache.outputs.cache-hit == 'true' && steps.main_skip.outputs.skip == 'true') }}
    run: cargo test --workspace
```

## Inputs

| Input | Required | Default | Description |
| --- | --- | --- | --- |
| `check-name` | Yes | — | Exact GitHub Actions check-run name to verify on the merged PR head commit. |
| `github-token` | No | `${{ github.token }}` | Token with `checks: read`, `pull-requests: read`, and `contents: read`. |

## Outputs

| Output | Type | Description |
| --- | --- | --- |
| `skip` | `'true'` \| `'false'` | `'true'` only when all five invariants hold; always fails open to `'false'` on mismatch or error. |
| `reason` | string | Short explanation of the evaluation decision. |

## Invariants

`skip` is `'true'` only when all five conditions hold simultaneously:

1. Event is `push` to `refs/heads/main`, with valid non-zero 40-hex `context.sha`, matching `payload.after` (when present), and valid non-zero 40-hex `payload.before`.
2. Paginated `repos.listPullRequestsAssociatedWithCommit` returns a **unique** merged PR targeting `main` whose `merge_commit_sha` equals `context.sha`.
3. The `main` commit's Git tree SHA (`git.getCommit`) equals the PR head commit's Git tree SHA identically.
4. Paginated `checks.listForRef` (`filter: 'all'`) on the PR head commit finds at least one `github-actions` (`app.slug === 'github-actions'`) check run with exact `name === check-name`, and the latest such run (highest check-run `id`) has `status === 'completed'` and `conclusion === 'success'`.
5. `repos.compareCommitsWithBasehead(before...sha)` returns `status === 'ahead'`, `files.length < 300` (below GitHub's 300-file Compare API cap), and no file under `.github/` was added, modified, removed, or renamed (checking both `filename` and `previous_filename`).

## Local Tests

```bash
node --test actions/check-main-skip/check-main-skip.test.js
```

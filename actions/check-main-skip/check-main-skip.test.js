'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {
  COMPARE_API_MAX_FILES,
  ZERO_SHA,
  evaluateMainSkip,
  run,
} = require('./check-main-skip.js');

const SHA_BEFORE = '1111111111111111111111111111111111111111';
const SHA_MAIN = '2222222222222222222222222222222222222222';
const SHA_PR_HEAD = '3333333333333333333333333333333333333333';
const SHA_TREE = '4444444444444444444444444444444444444444';
const SHA_OTHER_TREE = '5555555555555555555555555555555555555555';
const CHECK_NAME = 'Rust Workspace Tests';

function makeContext(overrides = {}) {
  const base = {
    eventName: 'push',
    ref: 'refs/heads/main',
    sha: SHA_MAIN,
    repo: { owner: 'polyglot-acp', repo: 'polyglot-acpd' },
    payload: {
      before: SHA_BEFORE,
      after: SHA_MAIN,
    },
  };
  return {
    ...base,
    ...overrides,
    repo: overrides.repo !== undefined ? overrides.repo : base.repo,
    payload: overrides.payload !== undefined ? overrides.payload : base.payload,
  };
}

function makeMockGithub(overrides = {}) {
  const prPages = overrides.prPages || [
    [
      {
        number: 42,
        merged_at: '2026-01-01T00:00:00Z',
        merge_commit_sha: SHA_MAIN,
        base: { ref: 'main' },
        head: { sha: SHA_PR_HEAD },
      },
    ],
  ];

  const treesByCommit = overrides.treesByCommit || {
    [SHA_MAIN]: SHA_TREE,
    [SHA_PR_HEAD]: SHA_TREE,
  };

  const checkRunPages = overrides.checkRunPages || [
    [
      {
        id: 1001,
        name: CHECK_NAME,
        status: 'completed',
        conclusion: 'success',
        app: { slug: 'github-actions' },
      },
    ],
  ];

  const comparison =
    overrides.comparison !== undefined
      ? overrides.comparison
      : {
          status: 'ahead',
          files: [{ filename: 'src/lib.rs', status: 'modified' }],
        };

  const calls = {
    listPrs: [],
    getCommit: [],
    listChecks: [],
    compare: [],
  };

  const listPullRequestsAssociatedWithCommit = function listPullRequestsAssociatedWithCommit() {};
  const listForRef = function listForRef() {};

  const github = {
    calls,
    rest: {
      repos: {
        listPullRequestsAssociatedWithCommit,
        compareCommitsWithBasehead: async (params) => {
          calls.compare.push(params);
          if (overrides.compareError) {
            throw overrides.compareError;
          }
          return { data: comparison };
        },
      },
      git: {
        getCommit: async (params) => {
          calls.getCommit.push(params);
          if (overrides.getCommitError) {
            throw overrides.getCommitError;
          }
          const treeSha = treesByCommit[params.commit_sha];
          return {
            data: {
              sha: params.commit_sha,
              tree: treeSha ? { sha: treeSha } : null,
            },
          };
        },
      },
      checks: {
        listForRef,
      },
    },
    paginate: async (endpoint, params, mapFn) => {
      if (endpoint === listPullRequestsAssociatedWithCommit) {
        calls.listPrs.push(params);
        if (overrides.prError) {
          throw overrides.prError;
        }
        if (mapFn) {
          return prPages.flatMap((page) => mapFn({ data: page }));
        }
        return prPages.flat();
      }
      if (endpoint === listForRef) {
        calls.listChecks.push(params);
        if (overrides.checksError) {
          throw overrides.checksError;
        }
        if (overrides.checkRunsResult !== undefined) {
          return overrides.checkRunsResult;
        }
        // Matches @octokit/plugin-paginate-rest: normalizePaginatedListResponse
        // unwraps { total_count, check_runs } into an array (response.data).
        if (mapFn) {
          return checkRunPages.flatMap((page) => mapFn({ data: page }));
        }
        return checkRunPages.flat();
      }
      throw new Error('Unexpected paginate endpoint');
    },
  };

  return github;
}

test('skips when all five invariants hold (including paginated PRs and check runs)', async () => {
  const github = makeMockGithub({
    prPages: [
      [
        {
          number: 10,
          merged_at: null,
          merge_commit_sha: SHA_MAIN,
          base: { ref: 'main' },
          head: { sha: SHA_PR_HEAD },
        },
        {
          number: 11,
          merged_at: '2026-01-01T00:00:00Z',
          merge_commit_sha: SHA_BEFORE,
          base: { ref: 'main' },
          head: { sha: SHA_PR_HEAD },
        },
      ],
      [
        {
          number: 42,
          merged_at: '2026-01-02T00:00:00Z',
          merge_commit_sha: SHA_MAIN,
          base: { ref: 'main' },
          head: { sha: SHA_PR_HEAD },
        },
      ],
    ],
    checkRunPages: [
      [
        {
          id: 500,
          name: CHECK_NAME,
          status: 'completed',
          conclusion: 'failure',
          app: { slug: 'github-actions' },
        },
      ],
      [
        {
          id: 900,
          name: CHECK_NAME,
          status: 'completed',
          conclusion: 'success',
          app: { slug: 'github-actions' },
        },
      ],
    ],
  });

  const result = await evaluateMainSkip({
    github,
    context: makeContext(),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, true);
  assert.match(result.reason, /PR #42/);
  assert.equal(github.calls.listPrs.length, 1);
  assert.equal(github.calls.listPrs[0].per_page, 100);
  assert.equal(github.calls.listChecks.length, 1);
  assert.equal(github.calls.listChecks[0].filter, 'all');
  assert.equal(github.calls.compare[0].basehead, `${SHA_BEFORE}...${SHA_MAIN}`);
});

test('skips when payload.after is omitted and PR head equals main commit (fast-forward)', async () => {
  const github = makeMockGithub({
    prPages: [
      [
        {
          number: 43,
          merged_at: '2026-01-02T00:00:00Z',
          merge_commit_sha: SHA_MAIN,
          base: { ref: 'main' },
          head: { sha: SHA_MAIN },
        },
      ],
    ],
    treesByCommit: { [SHA_MAIN]: SHA_TREE },
  });

  const result = await evaluateMainSkip({
    github,
    context: makeContext({ payload: { before: SHA_BEFORE } }),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, true);
  assert.equal(github.calls.getCommit.length, 1);
});

test('condition (a): fails open on pull_request event without making API calls', async () => {
  const github = makeMockGithub();
  const result = await evaluateMainSkip({
    github,
    context: makeContext({ eventName: 'pull_request', ref: 'refs/pull/42/merge' }),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, false);
  assert.match(result.reason, /not push/);
  assert.equal(github.calls.listPrs.length, 0);
});

test('condition (a): fails open on push to non-main branch', async () => {
  const github = makeMockGithub();
  const result = await evaluateMainSkip({
    github,
    context: makeContext({ ref: 'refs/heads/release/v1' }),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, false);
  assert.match(result.reason, /refs\/heads\/main/);
  assert.equal(github.calls.listPrs.length, 0);
});

test('condition (a): fails open when payload.after mismatches context.sha', async () => {
  const github = makeMockGithub();
  const result = await evaluateMainSkip({
    github,
    context: makeContext({ payload: { before: SHA_BEFORE, after: SHA_PR_HEAD } }),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, false);
  assert.match(result.reason, /payload\.after/);
  assert.equal(github.calls.listPrs.length, 0);
});

test('condition (a): fails open when payload.before is zero SHA or invalid', async () => {
  const github = makeMockGithub();

  const zeroResult = await evaluateMainSkip({
    github,
    context: makeContext({ payload: { before: ZERO_SHA, after: SHA_MAIN } }),
    checkName: CHECK_NAME,
  });
  assert.equal(zeroResult.skip, false);
  assert.match(zeroResult.reason, /payload\.before/);

  const shortResult = await evaluateMainSkip({
    github,
    context: makeContext({ payload: { before: 'abc123', after: SHA_MAIN } }),
    checkName: CHECK_NAME,
  });
  assert.equal(shortResult.skip, false);
  assert.equal(github.calls.listPrs.length, 0);
});

test('condition (a): fails open when check-name input is empty', async () => {
  const github = makeMockGithub();
  const result = await evaluateMainSkip({
    github,
    context: makeContext(),
    checkName: '   ',
  });

  assert.equal(result.skip, false);
  assert.match(result.reason, /check-name/);
  assert.equal(github.calls.listPrs.length, 0);
});

test('condition (b): fails open when no merged PR targeting main matches merge_commit_sha', async () => {
  const github = makeMockGithub({
    prPages: [
      [
        {
          number: 99,
          merged_at: '2026-01-01T00:00:00Z',
          merge_commit_sha: SHA_MAIN,
          base: { ref: 'develop' },
          head: { sha: SHA_PR_HEAD },
        },
      ],
    ],
  });

  const result = await evaluateMainSkip({
    github,
    context: makeContext(),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, false);
  assert.match(result.reason, /No merged PR targeting main/);
});

test('condition (b): fails open when multiple merged PRs match merge_commit_sha', async () => {
  const github = makeMockGithub({
    prPages: [
      [
        {
          number: 42,
          merged_at: '2026-01-01T00:00:00Z',
          merge_commit_sha: SHA_MAIN,
          base: { ref: 'main' },
          head: { sha: SHA_PR_HEAD },
        },
        {
          number: 43,
          merged_at: '2026-01-01T00:01:00Z',
          merge_commit_sha: SHA_MAIN,
          base: { ref: 'main' },
          head: { sha: SHA_PR_HEAD },
        },
      ],
    ],
  });

  const result = await evaluateMainSkip({
    github,
    context: makeContext(),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, false);
  assert.match(result.reason, /Ambiguous commit/);
});

test('condition (c): fails open when main commit tree SHA differs from PR head tree SHA', async () => {
  const github = makeMockGithub({
    treesByCommit: {
      [SHA_MAIN]: SHA_TREE,
      [SHA_PR_HEAD]: SHA_OTHER_TREE,
    },
  });

  const result = await evaluateMainSkip({
    github,
    context: makeContext(),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, false);
  assert.match(result.reason, /tree SHA mismatch/i);
});

test('condition (d): ignores non-github-actions check runs with matching name', async () => {
  const github = makeMockGithub({
    checkRunPages: [
      [
        {
          id: 2000,
          name: CHECK_NAME,
          status: 'completed',
          conclusion: 'success',
          app: { slug: 'third-party-ci' },
        },
        {
          id: 2001,
          name: CHECK_NAME,
          status: 'completed',
          conclusion: 'success',
          app: null,
        },
      ],
    ],
  });

  const result = await evaluateMainSkip({
    github,
    context: makeContext(),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, false);
  assert.match(result.reason, /No github-actions check run/);
});

test('condition (d): fails open when checks.listForRef pagination returns non-array', async () => {
  const github = makeMockGithub({
    checkRunsResult: { unexpected: true },
  });

  const result = await evaluateMainSkip({
    github,
    context: makeContext(),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, false);
  assert.match(result.reason, /Unexpected non-array response listing check runs/);
});

test('condition (d): selects latest github-actions run and fails open if latest failed or is in progress', async () => {
  const githubFailedLatest = makeMockGithub({
    checkRunPages: [
      [
        {
          id: 100,
          name: CHECK_NAME,
          status: 'completed',
          conclusion: 'success',
          app: { slug: 'github-actions' },
        },
        {
          id: 200,
          name: CHECK_NAME,
          status: 'completed',
          conclusion: 'failure',
          app: { slug: 'github-actions' },
        },
        {
          id: 300,
          name: CHECK_NAME,
          status: 'completed',
          conclusion: 'success',
          app: { slug: 'spoofed-app' },
        },
      ],
    ],
  });

  const failedResult = await evaluateMainSkip({
    github: githubFailedLatest,
    context: makeContext(),
    checkName: CHECK_NAME,
  });
  assert.equal(failedResult.skip, false);
  assert.match(failedResult.reason, /#200.*conclusion='failure'/);

  const githubInProgressLatest = makeMockGithub({
    checkRunPages: [
      [
        {
          id: 100,
          name: CHECK_NAME,
          status: 'completed',
          conclusion: 'success',
          app: { slug: 'github-actions' },
        },
        {
          id: 250,
          name: CHECK_NAME,
          status: 'in_progress',
          conclusion: null,
          app: { slug: 'github-actions' },
        },
      ],
    ],
  });

  const inProgressResult = await evaluateMainSkip({
    github: githubInProgressLatest,
    context: makeContext(),
    checkName: CHECK_NAME,
  });
  assert.equal(inProgressResult.skip, false);
  assert.match(inProgressResult.reason, /#250.*status='in_progress'/);
});

test('condition (e): fails open when compare status is not ahead', async () => {
  const github = makeMockGithub({
    comparison: { status: 'diverged', files: [{ filename: 'src/lib.rs' }] },
  });

  const result = await evaluateMainSkip({
    github,
    context: makeContext(),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, false);
  assert.match(result.reason, /expected 'ahead'/);
});

test('condition (e): fails open when compare reaches GitHub 300-file truncation cap', async () => {
  const filesAtCap = Array.from({ length: COMPARE_API_MAX_FILES }, (_, i) => ({
    filename: `src/file_${i}.rs`,
  }));
  const cappedResult = await evaluateMainSkip({
    github: makeMockGithub({ comparison: { status: 'ahead', files: filesAtCap } }),
    context: makeContext(),
    checkName: CHECK_NAME,
  });
  assert.equal(cappedResult.skip, false);
  assert.match(cappedResult.reason, /300-file cap/);

  const filesUnderCap = Array.from({ length: COMPARE_API_MAX_FILES - 1 }, (_, i) => ({
    filename: `src/file_${i}.rs`,
  }));
  const underCapResult = await evaluateMainSkip({
    github: makeMockGithub({ comparison: { status: 'ahead', files: filesUnderCap } }),
    context: makeContext(),
    checkName: CHECK_NAME,
  });
  assert.equal(underCapResult.skip, true);
});

test('condition (e): fails open on added, modified, or removed file under .github/', async () => {
  const github = makeMockGithub({
    comparison: {
      status: 'ahead',
      files: [
        { filename: 'src/main.rs', status: 'modified' },
        { filename: '.github/workflows/ci.yml', status: 'modified' },
      ],
    },
  });

  const result = await evaluateMainSkip({
    github,
    context: makeContext(),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, false);
  assert.match(result.reason, /\.github\//);
});

test('condition (e): fails open when a file is renamed out of .github/', async () => {
  const github = makeMockGithub({
    comparison: {
      status: 'ahead',
      files: [
        {
          filename: 'docs/old-workflow.yml',
          previous_filename: '.github/workflows/old.yml',
          status: 'renamed',
        },
      ],
    },
  });

  const result = await evaluateMainSkip({
    github,
    context: makeContext(),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, false);
  assert.match(result.reason, /previous path.*\.github\/workflows\/old\.yml/);
});

test('condition (e): allows non-.github paths including dependency manifests (handled by caller cache-hit)', async () => {
  const github = makeMockGithub({
    comparison: {
      status: 'ahead',
      files: [
        { filename: 'Cargo.lock', status: 'modified' },
        { filename: 'pubspec.lock', status: 'modified' },
        { filename: 'package-lock.json', status: 'modified' },
        { filename: 'go.sum', status: 'modified' },
      ],
    },
  });

  const result = await evaluateMainSkip({
    github,
    context: makeContext(),
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, true);
});

test('fails open cleanly and emits warning on GitHub API exception via run()', async () => {
  const github = makeMockGithub({
    checksError: new Error('HTTP 403 Resource not accessible by integration'),
  });
  const outputs = {};
  const warnings = [];
  const infos = [];
  const core = {
    info: (msg) => infos.push(msg),
    warning: (msg) => warnings.push(msg),
    setOutput: (k, v) => {
      outputs[k] = v;
    },
  };

  const result = await run({
    github,
    context: makeContext(),
    core,
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, 'false');
  assert.equal(outputs.skip, 'false');
  assert.match(outputs.reason, /Evaluation failed open:.*403/);
  assert.equal(warnings.length, 1);
  assert.equal(infos.length, 0);
});

test('run() emits strict string outputs on skip=true', async () => {
  const github = makeMockGithub();
  const outputs = {};
  const infos = [];
  const core = {
    info: (msg) => infos.push(msg),
    warning: () => {
      throw new Error('Unexpected warning');
    },
    setOutput: (k, v) => {
      outputs[k] = v;
    },
  };

  const result = await run({
    github,
    context: makeContext(),
    core,
    checkName: CHECK_NAME,
  });

  assert.equal(result.skip, 'true');
  assert.equal(outputs.skip, 'true');
  assert.equal(typeof outputs.reason, 'string');
  assert.ok(outputs.reason.length > 0);
  assert.equal(infos.length, 1);
});

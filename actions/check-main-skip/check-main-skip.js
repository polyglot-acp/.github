'use strict';

// GitHub repository default branch coordinates.
const MAIN_REF = 'refs/heads/main';
const MAIN_BRANCH = 'main';
const GITHUB_ACTIONS_APP_SLUG = 'github-actions';

// GitHub REST API protocol limits.
const GITHUB_API_PER_PAGE = 100; // Maximum items per page supported by GitHub REST pagination.
const COMPARE_API_MAX_FILES = 300; // GitHub Compare API truncates `files` at 300 entries.

// Git SHA-1 object ID format (40 hex characters) and null object ID.
const SHA_40_HEX_RE = /^[0-9a-f]{40}$/i;
const ZERO_SHA = '0'.repeat(40);

function isValidSha(value) {
  return typeof value === 'string' && SHA_40_HEX_RE.test(value);
}

function isNonZeroSha(value) {
  return isValidSha(value) && value.toLowerCase() !== ZERO_SHA;
}

function normalizeSha(value) {
  return value.toLowerCase();
}

function isGitHubPath(filePath) {
  if (typeof filePath !== 'string') {
    return false;
  }
  const normalized = filePath
    .replace(/\\/g, '/')
    .replace(/^\.\//, '')
    .replace(/^\/+/, '')
    .toLowerCase();
  return normalized === '.github' || normalized.startsWith('.github/');
}

function validatePushContext(context) {
  if (!context || typeof context !== 'object') {
    return { ok: false, reason: 'Missing GitHub Actions context.' };
  }
  if (context.eventName !== 'push') {
    return { ok: false, reason: `Event '${context.eventName || ''}' is not push.` };
  }
  if (context.ref !== MAIN_REF) {
    return { ok: false, reason: `Ref '${context.ref || ''}' is not ${MAIN_REF}.` };
  }

  const owner = context.repo && context.repo.owner;
  const repo = context.repo && context.repo.repo;
  if (typeof owner !== 'string' || !owner || typeof repo !== 'string' || !repo) {
    return { ok: false, reason: 'Missing repository owner or name in context.' };
  }

  if (!isNonZeroSha(context.sha)) {
    return { ok: false, reason: 'Context commit SHA is missing or invalid.' };
  }
  const sha = normalizeSha(context.sha);

  const payload = context.payload && typeof context.payload === 'object' ? context.payload : {};
  if (payload.after !== undefined && payload.after !== null) {
    if (!isNonZeroSha(payload.after) || normalizeSha(payload.after) !== sha) {
      return { ok: false, reason: 'Push payload.after does not match context.sha.' };
    }
  }

  if (!isNonZeroSha(payload.before)) {
    return { ok: false, reason: 'Push payload.before is missing, invalid, or zero SHA.' };
  }

  return {
    ok: true,
    owner,
    repo,
    sha,
    before: normalizeSha(payload.before),
  };
}

async function findUniqueMergedPr(github, params) {
  const { owner, repo, sha } = params;
  const associatedPrs = await github.paginate(
    github.rest.repos.listPullRequestsAssociatedWithCommit,
    {
      owner,
      repo,
      commit_sha: sha,
      per_page: GITHUB_API_PER_PAGE,
    },
  );

  if (!Array.isArray(associatedPrs)) {
    return { ok: false, reason: 'Unexpected non-array response listing associated PRs.' };
  }

  const matchingPrs = associatedPrs.filter(
    (pr) =>
      pr &&
      Boolean(pr.merged_at) &&
      pr.base &&
      pr.base.ref === MAIN_BRANCH &&
      isNonZeroSha(pr.merge_commit_sha) &&
      normalizeSha(pr.merge_commit_sha) === sha,
  );

  if (matchingPrs.length === 0) {
    return { ok: false, reason: `No merged PR targeting ${MAIN_BRANCH} has merge_commit_sha=${sha}.` };
  }
  if (matchingPrs.length > 1) {
    return {
      ok: false,
      reason: `Ambiguous commit: ${matchingPrs.length} merged PRs match merge_commit_sha=${sha}.`,
    };
  }

  const pr = matchingPrs[0];
  const prHeadSha = pr.head && pr.head.sha;
  if (!isNonZeroSha(prHeadSha)) {
    return { ok: false, reason: `Merged PR #${pr.number} has a missing or invalid head SHA.` };
  }

  return {
    ok: true,
    prNumber: pr.number,
    prHeadSha: normalizeSha(prHeadSha),
  };
}

async function fetchCommitTreeSha(github, owner, repo, commitSha) {
  const response = await github.rest.git.getCommit({
    owner,
    repo,
    commit_sha: commitSha,
  });
  const treeSha = response && response.data && response.data.tree && response.data.tree.sha;
  if (!isNonZeroSha(treeSha)) {
    return null;
  }
  return normalizeSha(treeSha);
}

async function verifyIdenticalTree(github, params) {
  const { owner, repo, sha, prHeadSha } = params;
  if (prHeadSha === sha) {
    const mainTreeSha = await fetchCommitTreeSha(github, owner, repo, sha);
    if (!mainTreeSha) {
      return { ok: false, reason: `Could not resolve Git tree SHA for main commit ${sha}.` };
    }
    return { ok: true, treeSha: mainTreeSha };
  }

  const [mainTreeSha, prHeadTreeSha] = await Promise.all([
    fetchCommitTreeSha(github, owner, repo, sha),
    fetchCommitTreeSha(github, owner, repo, prHeadSha),
  ]);
  if (!mainTreeSha) {
    return { ok: false, reason: `Could not resolve Git tree SHA for main commit ${sha}.` };
  }
  if (!prHeadTreeSha) {
    return { ok: false, reason: `Could not resolve Git tree SHA for PR head commit ${prHeadSha}.` };
  }

  if (mainTreeSha !== prHeadTreeSha) {
    return {
      ok: false,
      reason: `Git tree SHA mismatch (main=${mainTreeSha}, pr_head=${prHeadTreeSha}).`,
    };
  }

  return { ok: true, treeSha: mainTreeSha };
}

function selectLatestCheckRun(runs) {
  let latest = null;
  for (const run of runs) {
    if (!run || !Number.isSafeInteger(run.id)) {
      return null;
    }
    if (!latest || run.id > latest.id) {
      latest = run;
    }
  }
  return latest;
}

async function verifyLatestCheckRun(github, params) {
  const { owner, repo, prHeadSha, checkName } = params;
  const checkRuns = await github.paginate(
    github.rest.checks.listForRef,
    {
      owner,
      repo,
      ref: prHeadSha,
      check_name: checkName,
      filter: 'all',
      per_page: GITHUB_API_PER_PAGE,
    },
    (response) => {
      if (!response || !response.data || !Array.isArray(response.data.check_runs)) {
        throw new Error('Unexpected response shape from checks.listForRef.');
      }
      return response.data.check_runs;
    },
  );

  const matchingRuns = checkRuns.filter(
    (run) =>
      run &&
      run.name === checkName &&
      run.app &&
      run.app.slug === GITHUB_ACTIONS_APP_SLUG,
  );

  if (matchingRuns.length === 0) {
    return {
      ok: false,
      reason: `No ${GITHUB_ACTIONS_APP_SLUG} check run named '${checkName}' found on PR head ${prHeadSha}.`,
    };
  }

  const latestRun = selectLatestCheckRun(matchingRuns);
  if (!latestRun) {
    return {
      ok: false,
      reason: `Malformed check run ID encountered for '${checkName}' on PR head ${prHeadSha}.`,
    };
  }

  if (latestRun.status !== 'completed' || latestRun.conclusion !== 'success') {
    return {
      ok: false,
      reason: `Latest '${checkName}' check run #${latestRun.id} is status='${latestRun.status}', conclusion='${latestRun.conclusion}'.`,
    };
  }

  return { ok: true, checkRunId: latestRun.id };
}

async function verifyCompareNoGitHubChanges(github, params) {
  const { owner, repo, before, sha } = params;
  const response = await github.rest.repos.compareCommitsWithBasehead({
    owner,
    repo,
    basehead: `${before}...${sha}`,
  });
  const comparison = response && response.data;
  if (!comparison || typeof comparison !== 'object') {
    return { ok: false, reason: 'Unexpected empty response from compareCommitsWithBasehead.' };
  }

  if (comparison.status !== 'ahead') {
    return {
      ok: false,
      reason: `Compare ${before}...${sha} status is '${comparison.status}', expected 'ahead'.`,
    };
  }

  if (!Array.isArray(comparison.files)) {
    return { ok: false, reason: 'Compare response is missing files array.' };
  }

  if (comparison.files.length >= COMPARE_API_MAX_FILES) {
    return {
      ok: false,
      reason: `Compare diff reached GitHub's ${COMPARE_API_MAX_FILES}-file cap (${comparison.files.length} files).`,
    };
  }

  for (const file of comparison.files) {
    if (!file || typeof file.filename !== 'string') {
      return { ok: false, reason: 'Compare response contains a malformed file entry.' };
    }
    if (isGitHubPath(file.filename)) {
      return { ok: false, reason: `Changed file '${file.filename}' is under .github/.` };
    }
    if (file.previous_filename !== undefined && file.previous_filename !== null) {
      if (typeof file.previous_filename !== 'string') {
        return { ok: false, reason: 'Compare response contains a malformed previous_filename entry.' };
      }
      if (isGitHubPath(file.previous_filename)) {
        return {
          ok: false,
          reason: `Renamed file previous path '${file.previous_filename}' is under .github/.`,
        };
      }
    }
  }

  return { ok: true, fileCount: comparison.files.length };
}

async function evaluateMainSkip(options) {
  try {
    const { github, context, checkName } = options || {};
    const normalizedCheckName = typeof checkName === 'string' ? checkName.trim() : '';
    if (!normalizedCheckName) {
      return { skip: false, reason: 'Input check-name is empty or missing.' };
    }
    if (!github || typeof github.paginate !== 'function' || !github.rest) {
      return { skip: false, reason: 'GitHub API client is unavailable.' };
    }

    const pushCheck = validatePushContext(context);
    if (!pushCheck.ok) {
      return { skip: false, reason: pushCheck.reason };
    }

    const prCheck = await findUniqueMergedPr(github, pushCheck);
    if (!prCheck.ok) {
      return { skip: false, reason: prCheck.reason };
    }

    const treeCheck = await verifyIdenticalTree(github, {
      owner: pushCheck.owner,
      repo: pushCheck.repo,
      sha: pushCheck.sha,
      prHeadSha: prCheck.prHeadSha,
    });
    if (!treeCheck.ok) {
      return { skip: false, reason: treeCheck.reason };
    }

    const runCheck = await verifyLatestCheckRun(github, {
      owner: pushCheck.owner,
      repo: pushCheck.repo,
      prHeadSha: prCheck.prHeadSha,
      checkName: normalizedCheckName,
    });
    if (!runCheck.ok) {
      return { skip: false, reason: runCheck.reason };
    }

    const compareCheck = await verifyCompareNoGitHubChanges(github, pushCheck);
    if (!compareCheck.ok) {
      return { skip: false, reason: compareCheck.reason };
    }

    return {
      skip: true,
      reason:
        `PR #${prCheck.prNumber} head ${prCheck.prHeadSha.slice(0, 7)} matches main tree ` +
        `${treeCheck.treeSha.slice(0, 7)}, latest '${normalizedCheckName}' run #${runCheck.checkRunId} succeeded, ` +
        `and ${compareCheck.fileCount} changed file(s) contain no .github/ paths.`,
    };
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    return {
      skip: false,
      reason: `Evaluation failed open: ${message}`,
      error,
    };
  }
}

async function run(options) {
  const { core } = options || {};
  try {
    const result = await evaluateMainSkip(options);
    const skipStr = result.skip ? 'true' : 'false';
    if (result.error) {
      core.warning(`[check-main-skip] ${result.reason}`);
    } else {
      core.info(`[check-main-skip] skip=${skipStr}: ${result.reason}`);
    }
    core.setOutput('skip', skipStr);
    core.setOutput('reason', result.reason);
    return { skip: skipStr, reason: result.reason };
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    const reason = `Evaluation failed open: ${message}`;
    if (core && typeof core.warning === 'function') {
      core.warning(`[check-main-skip] ${reason}`);
    }
    if (core && typeof core.setOutput === 'function') {
      core.setOutput('skip', 'false');
      core.setOutput('reason', reason);
    }
    return { skip: 'false', reason };
  }
}

module.exports = {
  COMPARE_API_MAX_FILES,
  GITHUB_ACTIONS_APP_SLUG,
  GITHUB_API_PER_PAGE,
  MAIN_BRANCH,
  MAIN_REF,
  ZERO_SHA,
  evaluateMainSkip,
  isGitHubPath,
  isNonZeroSha,
  isValidSha,
  run,
  selectLatestCheckRun,
};

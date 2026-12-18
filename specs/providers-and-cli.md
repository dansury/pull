# Providers and local CLI

- API token inputs are text with autocomplete disabled and Chrome CSS masking;
  deploy access passwords retain their password semantics.
- `gitlab/pull-gitlab.php` is independently uploadable with PHP 7.4+ compatibility,
  GitLab API v4, nested project paths, slash branches, MR head commits and fork
  source project IDs. It retains setup, watch/check/status/history and rollback.
  Separate config/state/cookie names avoid collisions with GitHub deployments.
- `pull.py` supports Python 3.9+ without third-party dependencies, GitHub/GitLab
  branches and PR/MR heads, subdirectories, keep/purge, check/status/history and
  pinned rollback. Tokens come from environment variables. Ref/API failures
  and incomplete-tree failures abort before copying. Manual removal and state recording follow successful copying only.
- All variants resolve an immutable commit, compare Git blob hashes to local file bytes,
  fetch only missing/changed blobs, and stage and verify all needed content before
  writes. No ZIP fallback. Reject unreadable or incomplete trees, unsafe paths,
  links and unsupported content. Preserve shared settings and unrelated files.
- Removal is opt-in per manual run and limited to unchanged previously managed
  files removed from Git. Keep deferred removal candidates across successive runs.
  A hosted panel requires owner authentication and CSRF for removal and interval
  changes; web tracking persists its 15–86,400-second setting, Python takes
  `--watch --interval`. An external scheduler remains external.
- Per-file replacement and an exclusive target lock limit partial and concurrent
  updates. Whole-directory atomicity is not promised.

Validation: `python -m unittest discover -s tests -p 'test_*.py'`; PHP lint plus
`php -n tests/php_regression.php pull.php` and
`php -n tests/php_regression.php gitlab/pull-gitlab.php` (mock HTTPS transport).

Run `php -n tests/php_incremental.php <installer>` for each installer, and
`php -n tests/test_gitlab_incremental.php gitlab/pull-gitlab.php` for pagination and source-project coverage.

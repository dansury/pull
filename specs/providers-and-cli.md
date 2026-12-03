# Providers and local CLI

- API token inputs are text with autocomplete disabled and Chrome CSS masking;
  deploy access passwords retain their password semantics.
- `gitlab/pull-gitlab.php` is independently uploadable with PHP 7.4+ compatibility,
  GitLab API v4, nested project paths, slash branches, MR head commits and fork
  archive project IDs. It retains setup, watch/check/status/history and rollback.
  Separate config/state/cookie names avoid collisions with GitHub deployments.
- `pull.py` supports Python 3.9+ without third-party dependencies, GitHub/GitLab
  branches and PR/MR heads, subdirectories, keep/purge, check/status/history and
  pinned rollback. Tokens come from environment variables. Ref/API failures
  abort before copying. Purge/state recording follow successful copying only.
- CLI archives reject traversal and links; destination links are rejected before
  writes. Per-file replacement and an exclusive target lock limit partial and
  concurrent updates. Whole-directory atomicity is not promised.

Validation: `python -m unittest discover -s tests -p 'test_*.py'`; PHP lint plus
`php -n tests/php_regression.php pull.php` and
`php -n tests/php_regression.php gitlab/pull-gitlab.php` (mock HTTPS transport).

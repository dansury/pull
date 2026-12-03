# GitLab and local Python

## Token field

Both PHP setup forms use a text input with `autocomplete="off"`, no spellcheck
or auto-capitalization, and CSS masking in Chrome. The API token no longer
advertises itself as a new password. The actual deploy access password remains
a password input. Password manager extensions can apply their own heuristics.

## GitLab hosting

Upload `gitlab/pull-gitlab.php` into the **destination directory** and open it.
Requires PHP 7.4+, zip, and cURL or `allow_url_fopen`. Enter `group/project` or
`group/subgroup/project`, branch, optional merge request IID, and a personal or
project access token with `read_api`. The token owner needs access to the project
and, for fork MRs, the source project. Public branches do not require a token.

The standalone script provides the same setup, optional deploy password,
preserved files, purge, watch, status, check, history and pinned rollback flows
as `pull.php`. Archives are fetched through GitLab API v4 at the resolved SHA.
An unresolved MR aborts the deploy. Fork source project IDs are kept in history.

`GITLAB_TOKEN` overrides the saved token. Set `GITLAB_URL=https://gitlab.example.com`
for a self-managed instance; use its final HTTPS URL without redirects.
Configuration and history live in `pull-gitlab-config.php` and
`pull-gitlab-state.json`, protected from overwrite/purge. Deny HTTP access to
the state JSON through your web server, and ensure PHP is executed, not served
as source. The token config is written with mode `0600`.

URLs: `?watch=1`, `?status=1`, `?history=1`, `?check=1&plain=1`, `?logout=1`.
Cron can authenticate with `X-Pull-Password`. A rollback pauses automatic
deployments until a manual deploy of the tracked head.

## Local Python CLI

Download `pull.py` and use Python 3.9+. No packages, git, or UI required.
This copies archive files into a directory, **overwriting matching names**;
it does not create or update a Git checkout. Tokens come from the environment
and are never written into deployment history.

```powershell
$env:GITHUB_TOKEN = 'github_pat_...'
python pull.py owner/repo --target C:\sites\site --branch main --subdir public --keep .env --keep uploads

$env:GITLAB_TOKEN = 'glpat-...'
python pull.py group/subgroup/project --provider gitlab --target C:\sites\preview --mr 42
```

```sh
export GITHUB_TOKEN='github_pat_...'
python3 pull.py owner/repo --target ./site --pr 42
```

No token is needed for public projects. GitHub: Contents: Read, plus Pull
requests: Read for PRs (classic PAT: `repo`). GitLab: `read_api`. Self-managed
GitLab: `--gitlab-url https://gitlab.example.com` or `GITLAB_URL`.

```sh
python pull.py owner/repo --target ./site --check
python pull.py owner/repo --target ./site --status
python pull.py owner/repo --target ./site --history
python pull.py owner/repo --target ./site --rollback abc1234
python pull.py owner/repo --target ./site --purge --keep .env --keep uploads
```

Reuse your original provider, subdirectory and source options. `--check` skips
unchanged commits and pinned rollbacks. A normal deploy resumes tracking.
History keeps 20 commits in `.pull-state.json`; `--history` works offline.

Extra files are retained by default. `--purge` removes files/directories absent
from the selected repository subdirectory, except top-level names given with
repeated `--keep`. `.git`, `pull.py`, `.pull-state.json` and `.pull.lock` are
always preserved. Copy failures prevent purge and successful state recording;
files are replaced individually, so the entire directory is not transactional.

Archive traversal/symlinks and linked destination paths are rejected. A
`.pull.lock` prevents concurrent deploys. After a crash, confirm no process is
running before removing a stale lock. Success exits 0; errors exit nonzero.

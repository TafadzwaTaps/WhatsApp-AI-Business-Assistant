# P0 CI plan

Date: 2026-12-13. Work package: P0 DOCS-CI.

Status: `.github/workflows/ci.yml` has **not been run on GitHub**. What was checked locally is listed in section 5. Nothing was committed or pushed, and there is no deployment step.

## 1. What the workflow does

Triggers: `pull_request` (any branch) and `push` to `main` and `ui-enhancement`. Permissions: `contents: read` only. A concurrency group cancels superseded runs. No repository secrets are referenced; the secret scan uses the built-in `GITHUB_TOKEN`.

| Job | What it runs | Notes |
|---|---|---|
| `backend` | Python 3.14 (matches `requirements.lock`, generated on 3.14.3), Node 22, `pip install -r requirements.lock`, then `python -m pytest -q` from `backend/` | Dummy values for `SECRET_KEY`, `FERNET_KEY`, `SUPABASE_URL`, `SUPABASE_KEY`, `WHATSAPP_APP_SECRET`, `VERIFY_TOKEN`, `CRON_SECRET`, all marked "test"; `tests/conftest.py` injects a fake `core.db`, so no database or network is contacted. `ALLOW_UNSIGNED_WEBHOOKS` and `RENDER` are deliberately unset. Node is installed so the pytest wrappers around `backend/tests/*_check.js` actually run instead of skipping |
| `dependency-audit` | `pip-audit -r backend/requirements.lock` with two ignored IDs | The ignored IDs are the two recorded in the lock file header as having no fix and being unreachable. Revisit when fixes exist |
| `secret-scan` | `gitleaks/gitleaks-action@v2` over full history | Free for personal-account repositories; an organisation-owned repository needs a `GITLEAKS_LICENSE` secret. Alternative below |
| `web` | `node --check` on every `static/*.js` | Syntax only; nothing executes |

### Choices that need a founder decision
- **Python version.** The Render Python version is UNVERIFIED (Render defaults can differ from the local 3.14.3). If Render runs another version, change `PYTHON_VERSION` in the workflow. If `pip install -r requirements.lock` fails on Linux, the usual cause is a Windows-only pin; `colorama` is harmless on Linux.
- **Action pinning.** Done: all `uses:` are pinned to full commit SHAs, read with `git ls-remote` from each action's GitHub repository on 2026-12-13 (the annotated `gitleaks-action` `v2` tag is pinned to the commit it points to). Consider Dependabot for `github-actions` to keep them current.
- **First-run expectations.** The first CI run may reveal failures that never showed locally (path separators, timezone data, Windows-only assumptions in tests, Node version differences). Treat the first run as a calibration, fix tests or the workflow, and only then make it a required check.

### Documented lightweight alternative to the gitleaks action
If the license requirement is a problem, replace the `secret-scan` job's last step with a pinned binary download (pick the current gitleaks release, verify its published checksum, and run):
`gitleaks detect --source . --redact --no-banner --exit-code 1`
`--redact` keeps any finding's value out of the CI log. The root `.gitleaks.toml` (default rules plus one allowlist entry for the public test `FERNET_KEY` used in `tests/conftest.py` and `ci.yml`) is picked up by both the action and the binary. gitleaks was not run locally (not installed), so the first scan may report other items in history: review each, rotate anything real, and never widen the allowlist to silence a real one.

## 2. Coverage against the founder's CI list

| Founder CI item | Covered by | Coverage |
|---|---|---|
| Backend regression tests | `backend` job runs the full `tests/` suite (about 1,700 tests per the lock header) | Covered, subject to first-run calibration |
| Security tests | Existing `test_*security*`, `test_cron_security`, `test_phase3_security`, `test_phase4_security`, `test_superadmin_2_security` etc. run inside the `backend` job | Covered where tests exist; new `test_p0_*.py` tests from other P0 packages are picked up automatically |
| Cross-tenant tests | `test_phase2_tenant_isolation`, `test_idor_orders` and similar run in `backend` | Covered only to the extent the mocked tests assert it. They use a fake database, so they prove **query construction**, not real Postgres/RLS behavior |
| Authentication tests | `test_auth_security`, `test_cookie_auth`, `test_password_*`, `test_email_verification` in `backend` | Covered (mocked) |
| Entitlement / plan-limit tests | `test_billing_lifecycle`, `test_stage6_pricing` and plan-guard tests in `backend` | Covered (mocked) |
| Migration validation | **Not covered.** CI does not apply SQL to any database | Gap. See section 3 |
| Dependency scanning | `dependency-audit` (pip-audit on the lock file) | Covered for Python only; the two ignored IDs are documented |
| Secret scanning | `secret-scan` (gitleaks) | Covered for repository content and history. Does not detect secrets in Render, Supabase or Meta dashboards |
| Web checks | `web` job (`node --check`) plus the existing `*_check.js` wrappers inside `backend` | Syntax and the existing JS checks only. No browser, accessibility, visual or end-to-end tests |
| Mobile | **Separate repository**, template in section 4 | Not covered by this workflow |

## 3. NOT yet covered (gaps)

1. **SQL migration validation.** No Postgres in CI. Opt-in real-database tests now exist in `backend/tests/integration/` (skipped in CI; see `P0_TEST_RELIABILITY.md`). A future job can start a `postgres` service container, apply each file in `backend/migrations/` in order, apply it a second time to prove idempotence, and run the read-only checks. This needs (a) the real baseline schema from `P0_DB_SCHEMA_BASELINE.md` section 6, because migrations depend on tables that are not in the repo, and (b) the founder's approval. It would use only a throwaway container, never Supabase. A cheaper interim step: a lint that every new migration under the convention in `P0_MIGRATION_CONVENTIONS.md` contains the required header fields and no `DROP` / `TRUNCATE`.
2. **Real database and RLS behavior.** Tests use a fake Supabase client. Unique-index behavior (`customers`, `messages.wa_message_id`, upserts with `on_conflict`) and RLS cannot be proven by CI until a Postgres job exists.
3. **Static analysis.** No linter, type checker or SAST (`ruff`, `bandit`, `mypy`, CodeQL) is configured, and none was added to avoid churn on a large module. Candidate next steps once the baseline is green: `bandit -ll` in report mode, CodeQL default setup.
4. **Frontend behavior.** No browser tests, no HTML validation, no CSP verification in a browser; `static/*.html` inline scripts are not syntax-checked.
5. **Integration and external services.** Stripe, Meta, Supabase, Resend and LLM providers are never called. Live webhook signature behavior is covered only by mocked tests.
6. **Python version matrix.** Only one version is tested; the production Python version is unverified.
7. **Required-check enforcement.** Branch protection (require the four jobs, block force pushes) is a GitHub setting the founder must apply; the workflow cannot enforce it.
8. **Deploy gating.** Render deploys independently of CI. Turning on "wait for CI to pass" in Render (Auto-Deploy, "After CI Checks Pass") is a Render setting and requires approval.
9. **Windows-specific behavior.** The author's machine is Windows; CI is Linux. Case-sensitive paths and line endings may surface only on CI.
10. **Test-environment values.** The dummy values in `ci.yml` are enough for the current suite; new tests that read other variables will need an explicit dummy added there, never a real secret.

## 4. Mobile workflow template (documentation only; NOT installed)

The mobile app lives in a separate repository with a GitHub remote, `TafadzwaTaps/Wazibot-Mobile` (branch `main`; the app is in `frontend/`, which has `package-lock.json` and the `lint` and `test` scripts). It has no `.github/workflows/` yet. To use this, save the block below **in that repository** as `.github/workflows/mobile-ci.yml`, with the leading `# ` removed. It was not run.

```yaml
# TEMPLATE for the mobile repository: .github/workflows/mobile-ci.yml  (not active here)
# name: Mobile CI
# on:
#   pull_request:
#   push:
#     branches: [main]
# permissions:
#   contents: read
# jobs:
#   mobile:
#     runs-on: ubuntu-latest
#     timeout-minutes: 20
#     defaults:
#       run:
#         working-directory: frontend
#     steps:
#       - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
#       - uses: actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020 # v4
#         with:
#           node-version: "22"
#           cache: npm
#           cache-dependency-path: frontend/package-lock.json
#       - run: npm ci
#       - run: npx tsc --noEmit
#       - run: npm run lint
#       - run: npm test -- --ci
#       - run: npx expo-doctor
#       - run: npx expo install --check
```

Notes:
- `npx expo-doctor` and `npx expo install --check` check SDK compatibility of dependency versions; `expo install --check` only reports (it does not rewrite files when run with `--check`). It needs network access to the npm registry only.
- No EAS build, no store submission and no secrets (`EXPO_TOKEN`) belong in the PR workflow. Builds stay manual.
- `frontend/` also has a `package.json` script `contract`; add it as a step if it works offline.
- Gap: no device or simulator tests, no check that the mobile API base URL points at the intended environment.

## 5. First real CI run

Nothing is on GitHub yet: `.github/` and `.gitleaks.toml` are untracked, so pushing is the founder's action.

1. Review `ci.yml`, `.gitleaks.toml` and this plan; commit them **together with** the P0 code and tests on `ui-enhancement`.
2. Push the branch. The push to `ui-enhancement` starts CI. Pushing does not deploy by itself unless Render auto-deploys that branch: check that first.
3. Open a pull request to `main`. Watch with `gh run watch`, or `gh run view --log-failed` after a failure.
4. Calibrate. Likely differences: Linux paths and case, Python 3.14 wheels for the lock file, Node 22 (local is 24), extra gitleaks findings.
5. After a green run, enable branch protection with the four jobs as required checks.
6. Optional next job (needs approval): run `tests/integration` in CI against a `postgres` service container (pulled on the GitHub runner, no local download) by adding `psycopg[binary]` and setting `TEST_DATABASE_URL` to the service on `127.0.0.1` and `TEST_DATABASE_CONFIRM=isolated`. See `P0_TEST_RELIABILITY.md` section 4.

### Checked locally on 2026-12-13
YAML and TOML parse; `node --check` passes on all 13 `static/*.js`; the workflow's pytest command with its dummy environment was run on Windows (results in the package report). Not checked: Linux, `pip install -r requirements.lock` on Linux, `pip-audit`, gitleaks, the actions themselves.

---
description: Make a failing Dependabot pull request green (find the breaking package, pin or fix, keep it out next time)
---

# /fix-dependabot-pr

Dependabot groups every Python update into one weekly pull request (and one each for actions,
the base image and the compose images). One major version in the group can break a check, or
change runtime behaviour without failing one.

1. **Read the failure.** The failing job's log (`gh run view <run-id> --log-failed`, or the log
   pasted by the user): which check (`lint`, `typecheck`, `test`, `migrations`, `image`,
   `security`) and the first real error, not the stack's last line.
2. **Find the package.** `git fetch origin`, `git checkout dependabot/...`, then
   `git diff origin/DEV-BCMTOOLS -- requirements.in requirements-dev.in` and
   `git diff origin/DEV-BCMTOOLS -- requirements.txt | Select-String "^[-+][a-z]"`. Major jumps
   are the usual cause: read their release notes between the two versions.
3. **Majors that pass CI still need a look.** Runtime packages the tests don't fully exercise:
   `gunicorn` (workers, timeouts, `gunicorn.conf.py` settings), `redis` (sessions, rate limits:
   `app/services/auth/ratelimit.py`), `flask-session`, `sqlalchemy`, `pymysql`,
   `openpyxl`. Check the changelog for removed options and changed defaults against our use
   (`git grep -n <name>`), and run the deploy rehearsal in CI (`image` job).
4. **Fix**, in this order of preference:
   - our code needs a small change for the new version: make it, with a test;
   - the package or its ecosystem isn't ready: cap the range in the `.in` file
     (`redis>=6.4,<8`), recompile both locks (`/add-dependency` step 3), and add an `ignore` for
     that major to the pip entry in `.github/dependabot.yml`, with a comment saying why and when
     to lift it.
   Never edit a lock by hand, drop `--require-hashes`, or skip a failing test.
5. `/verify` on the branch.
6. **Commit on the Dependabot branch** with the reason in the message. Push only when asked. Once
   a person pushes to it, Dependabot stops rebasing that branch, so merge it soon after it is
   green (or close it and comment `@dependabot recreate` after the `ignore` is on
   `DEV-BCMTOOLS`).
7. Report: the breaking package, the error, what was capped or changed, the checks and their
   output, and anything to watch on DEV after the merge.

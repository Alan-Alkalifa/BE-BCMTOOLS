---
description: Bring a DEV/<name> branch up to date with DEV-BCMTOOLS and resolve conflicts safely
---

# /sync-dev

1. `git status`: commit (or stash) your work first; a pull with local changes to the same files
   aborts.
2. `git fetch origin` then `git merge origin/DEV-BCMTOOLS` (merge, not rebase, on shared
   branches).
3. For each conflict, read both sides (`git diff`, `git log --oneline -3 -- <file>` on each side)
   and decide per file:
   - your side only reformatted or renamed: take theirs (`git checkout --theirs -- <file>`) and
     reformat;
   - both changed logic: combine by hand, keeping both behaviours, and look for the tests of
     each;
   - never keep both sides blindly or drop the other side's change without saying so.
4. No conflict markers left: `git grep -n "^<<<<<<<\|^>>>>>>>"`.
5. Migrations: `python scripts/check_heads.py`; two heads → the merge migration
   (`/new-migration` step 6).
6. Run `/verify` on the merged tree. Code that arrived from `DEV-BCMTOOLS` must pass the gates
   too: fix its lint or new type errors in the merge commit and say so in the message.
7. Commit the merge with a message listing the conflicts and how each was resolved, then push
   your branch.

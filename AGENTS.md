# Working on this project

## Branches

- Every new item of work gets its own branch `AT-<next number>`, cut from `main`, with upstream `origin/AT-<number>`.
- Commit messages start with the branch number.
- A fix for an item that is still open stays on that item's branch.
- Merge into `main` only when the item works:
  - changes the owner cannot see (database, logs, measurements): after green tests and a check of the result, merge
    and deploy;
  - changes visible on the phone (looks, conversation, sign-in): deploy from the branch, the owner tests, merge after
    their OK; roll the deployment back if it does not work.
- Merged branches are kept.

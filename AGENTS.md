# Python style

- Use explicit type annotations for variables, attributes, function parameters, and return values in new or changed code.
- Use modern Python syntax: `type Name = ...` for type aliases and PEP 695 square bracket type parameters for generic classes and functions when needed.
- Separate logical blocks with blank lines and follow the surrounding project style.
- Preserve existing uncommitted work when editing the repository.

# Task completion and commits

- Always follow Git Flow. Before making changes, create or switch to a dedicated working branch appropriate to the task, such as `feature/...`, `bugfix/...`, `chore/...`, `release/...`, or `hotfix/...`.
- Never commit directly to `master` or `develop`. Use `develop` as the base for ordinary task branches and `master` as the base for hotfix branches.
- After completing each implementation task, run the checks relevant to the changed behavior and review the diff before committing.
- If checks fail, fix the problem and rerun the relevant checks. If a problem cannot be resolved or requires clarification, ask the user before committing.
- Once the task is complete and checks pass, create a local Git commit on the working branch and leave it ready for user review.
- Merge only when the user explicitly requests that specific merge after review. Follow Git Flow for the requested merge. Completing a task, passing checks, or approving changes does not authorize a merge.
- Do not push commits unless the user requests it.

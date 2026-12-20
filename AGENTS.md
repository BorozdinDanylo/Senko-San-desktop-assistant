# Python style

- KISS — choose the simplest solution that reasonably meets the requirements.
- YAGNI — implement only what is needed now.
- SOLID — separate responsibilities so each component has a clear reason to change.
- Follow PEP 8 for consistent Python style.
- Prefer guard clauses and early returns over deep nesting.
- Do not introduce architectural abstractions without a concrete need.
- Prefer readability over brevity.

- Use explicit type annotations for variables, attributes, function parameters, and return values in new or changed code.
- Use modern Python syntax: `type Name = ...` for type aliases and PEP 695 square bracket type parameters for generic classes and functions when needed.
- Separate logical blocks with blank lines and follow the surrounding project style.
- Preserve existing uncommitted work when editing the repository.

# Task completion and commits

- Always follow Git Flow. Before making changes, create or switch to a dedicated working branch appropriate to the task, such as `feature/...`, `bugfix/...`, `chore/...`, `release/...`, or `hotfix/...`.
- Never commit directly to `master` or `develop`. Use `develop` as the base for ordinary task branches and `master` as the base for hotfix branches; integrate completed work through the Git Flow merge process.
- After completing each implementation task, run the checks relevant to the changed behavior and review the diff before committing.
- If checks fail, fix the problem and rerun the relevant checks. If a problem cannot be resolved or requires clarification, ask the user before committing.
- Once the implementation is complete and checks pass, create a local Git commit for the task.
- Do not push commits unless the user requests it.
- The GitHub SSH key for this repository is passphrase-protected. Treat local branches as up to date unless the owner explicitly requests a remote check. Do not fetch automatically or ask for the passphrase in chat. If SSH access is requested, use an unlocked SSH agent or let the owner unlock the key locally.

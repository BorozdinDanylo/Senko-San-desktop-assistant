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

<!-- gitnexus:start -->
# GitNexus — Code Intelligence

This project is indexed by GitNexus as **Senko-San-desktop-assistant** (5421 symbols, 10745 relationships, 364 execution flows).

> Index stale? Run `node .gitnexus/run.cjs analyze --index-only` from the project root — it auto-selects an available runner. No `.gitnexus/run.cjs` yet? Bootstrap with `npx`, `bunx`, or `pnpm dlx` — e.g. `bunx gitnexus@latest analyze` (npm 11 npx crash; #1939).

## Always Do

- **MUST run impact before editing.** Use `impact({target: "symbolName", direction: "upstream"})` or `node .gitnexus/run.cjs impact "symbolName" --direction upstream --repo .`; report callers, processes, and risk. Never substitute grep for graph analysis.
- **MUST analyze graph changes before committing.** Use `detect_changes({scope: "all"})` (MCP) or `node .gitnexus/run.cjs detect-changes --scope all --repo .` (CLI fallback). `partial: true` or `truncated: true` is not a clean check — a zero means unseen, not unaffected; re-run it. For regression review: `detect_changes({scope: "compare", base_ref: "master"})` or `node .gitnexus/run.cjs detect-changes --scope compare --base-ref "master" --repo .`.
- MUST warn on HIGH/CRITICAL `risk` pre-edit; never use `riskSharedAxes` to waive a HIGH/CRITICAL `risk` warning. Compare File/symbol: MCP File omits axes; Graph-RAG expands File.
- **MUST treat `risk: UNKNOWN` as unresolved, not as low.** An empty caller set is not evidence the symbol is unused — it can also mean the callers are not resolvable by the index (plain-object property access, dynamic dispatch, cross-language calls). `impact` pairs `UNKNOWN` with a `riskNote` saying so. Confirm with a text search before treating the symbol as safe to change or delete; do not proceed on the strength of a zero.
- **MUST use `query({search_query: "concept"})` for concepts/flows, `context({name: "symbolName"})` for a named symbol, or `impact` for blast radius, on read-only callers, dependencies, imports, or execution flow.** Graph first; text search only for empty/`UNKNOWN`/literals.
- For security review, `explain({target: "fileOrSymbol"})` lists taint findings (source→sink flows; needs `analyze --pdg`).

## Never Do

- NEVER edit a function, class, or method before MCP/CLI impact analysis.
- NEVER ignore HIGH or CRITICAL risk warnings from impact analysis, and never read `UNKNOWN` as an all-clear — it means the walk could not answer, which is the one verdict that requires confirming by other means.
- NEVER rename symbols with find-and-replace — use `rename` which understands the call graph.
- NEVER commit before MCP/CLI graph change analysis.

## Resources

| Resource | Use for |
| --- | --- |
| `gitnexus://repo/Senko-San-desktop-assistant/context` | Codebase overview, check index freshness |
| `gitnexus://repo/Senko-San-desktop-assistant/clusters` | All functional areas |
| `gitnexus://repo/Senko-San-desktop-assistant/processes` | All execution flows |
| `gitnexus://repo/Senko-San-desktop-assistant/process/{name}` | Step-by-step execution trace |

## CLI

| Task | Read this skill file |
| --- | --- |
| Understand architecture / "How does X work?" | `.claude/skills/gitnexus-exploring/SKILL.md` |
| Blast radius / "What breaks if I change X?" | `.claude/skills/gitnexus-impact-analysis/SKILL.md` |
| Trace bugs / "Why is X failing?" | `.claude/skills/gitnexus-debugging/SKILL.md` |
| Rename / extract / split / refactor | `.claude/skills/gitnexus-refactoring/SKILL.md` |
| Tools, resources, schema reference | `.claude/skills/gitnexus-guide/SKILL.md` |
| Index, status, clean, wiki CLI commands | `.claude/skills/gitnexus-cli/SKILL.md` |

<!-- gitnexus:end -->

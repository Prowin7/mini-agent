# Progress

## 2026-12-09
- Read spec (todo.pdf).
- Wrote `notes/architecture.md`: 11 modules, data flow for one run, 12 decisions.
- Decisions made:
  1. Interface: CLI only
  2. Model: provider-agnostic `llm_client`
  3. Loop: hand-written tool-calling loop
  4. Planning: separate read-only plan phase, then edit phase
  5. Edits: `edit_file` for changes, `write_file` only for new files
  6. Commands: allowlist only
  8. Dirty tree: refuse to start on uncommitted/untracked changes; agent never stashes
  9. Ambiguous tasks: ask in terminal; `--non-interactive` → state assumption
  11. Logs: JSONL events + readable text view
- Open (decide when we reach that module):
  - 7. Test command detection → when building `repo_inspector`
  - 10. Budgets (tool calls, repairs, timeout, output size) → when building `agent_loop`
  - 12. Pre-existing vs new failures → from real failures, when building `verifier`
  - Which provider to implement first behind `llm_client` → when building `llm_client`
- No code yet. Next: `config` + `cli`.

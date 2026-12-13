# Machine organization — execution spec (2026-10-13)

Driver: Claude Opus 5.5 session zero-suminc-3d. Full design (read the sections you need):
/Users/zero-suminc./Inbox/plans/2026-10-13-machine-org-design-sol.md (GPT-6.1 Sol).
Project registry (single source of truth): /Users/zero-suminc./.config/zs-ops/org/projects.json
Config/manifests backup of this run: /Users/zero-suminc./Backups/machine-org/20261013-060040/
The new engine is live: launchd com.zs.inbox-sweep runs inbox_sweep.py daily at 07:30; Hermes cron machine-org-review runs org_daily_review.py at 08:00. The old weekly sweeper and inbox-janitor are retired (janitor archived at ~/projects/archive/inbox-janitor).

## Driver decisions that override or simplify the Sol design
1. Inbox layout = Sol's: `~/Inbox/<type>/<project>/<YYYY-MM>/<item>`; handoffs =
   `~/Inbox/handoffs/<project>/<YYYY-MM>/<item>` (moved from notes/handoffs 2026-11-18). Types: html plans pdfs screenshots
   notes misc. Admin at Inbox L1: `Potential Deletes/`, `_views/`, `_shortcuts/`, `_archive/`.
   `_unassigned` is the project for unknowns.
2. Bundles (directories) move as one unit. Never descend into a bundle; never route its children.
3. Handoffs modified in the last day stay flat in `handoffs/` (live resume paths); the
   daily job files them once they are >1 day old (was 7 days; shortened 2026-10-13 at Devin's
   request to leave no flat leftovers). Readers search recursively.
4. Every eight hours, `com.zs.desktop-clean` runs `desktop_clean.py`. It keeps the Desktop
   aliases named `Projects` and `Inbox`. To pin another Finder alias, create an empty file
   with the alias's exact name in `org/state/desktop-keep/`. Remove that local marker to
   unpin it. This exception applies only to aliases. The Devin Search desktop bar is an
   app window. Folders containing `.desktop-keep` and Git repos stay in place.
   The cleaner moves other aliases, exact duplicates and installers for installed apps to
   `~/.Trash`. It rechecks each item before moving it and records the destination in the
   manifest. Ordinary files and folders have a ten-minute grace period. The cleaner groups
   three or more related items by their leading name token and routes the remaining items
   under `YYYY-MM-DD-<project>-<subject>.<ext>`.
5. Desktop design material is IN USE by the design-library session (zero-suminc-5f) and
   registered in ~/projects/tools/zs-library/library.yaml. It moves to a stable home, NOT to
   the drive: `~/projects/design-research/` (study/, design-extra/, desktop-docs/ ...).
   library.yaml paths are updated on a zs-library feature branch in a separate worktree
   (never touch the 5f session's working tree), PR opened, 5f told before merge.
6. Daily automation ships now (not after a 7-day audit), but its mutations are limited to:
   routing NEW top-level items into the layout, filing >1-day handoffs, moving >30-day
   completed items to cold storage ONLY via verified tar.zst on /Volumes/DevinBackUp (list +
   hash verified, source removed only after verify), and moving uncertain items to
   `Potential Deletes/`. It never deletes unique files, never touches repos, never touches
   ~/Backups. Every mutation is written to a JSONL manifest with an undo command.
7. Jev (`~/bin/jev-decide`, or MCP jev_evaluate) is used only to pick a project slug from the
   registry (closed set + `_unassigned`) for items alias matching cannot resolve. Accept only
   probability >= 0.85; otherwise `_unassigned`. Send only file/bundle names and the first
   ~300 chars of a README/markdown title — never contracts, health data, secrets, transcripts.
8. Naming for NEW outputs: `YYYY-MM-DD-<project>-<subject>.<ext>` (kebab-case, ASCII,
   <=64-char subject). Existing items keep their names during migration (no mass rename),
   except a date prefix may be added to undated top-level items when moved.
9. Newest first: Finder list view, sort by Date Modified descending on Inbox type, project and
   month folders (AppleScript); month folders are named YYYY-MM.
10. Screenshots: `defaults write com.apple.screencapture location ~/Inbox/screenshots/_unassigned/<YYYY-MM>`;
    the daily job advances the month.

## Protected (do not move/rename/delete unless your brief explicitly says so)
- Repos stay where they are. No repo moves in this run.
- Design-library session paths: ~/projects/tools/{zs-library,zs-skills,zs-mcp-gateway,dsh-jev-mcp,third-party},
  ~/projects/zs-land, /Volumes/DevinBackUp/fonts/google-fonts, ~/Backups/ (all of it),
  ~/.zshenv agent-shell block, ~/projects/clients/*/DESIGN.md, ~/projects/mm-source-kits,
  ~/projects/design-research/design-captures, ~/projects/prompt-catalog, ~/Library/Fonts.
  In zs-skills never edit design-persona, ui-ux-buddy, design-contract (5f's branch feat/design-preflight-smoke).
- ~/.claude/AGENTS.md has open PR #56 (claude-dotfiles, branch docs/agents-paths-zsh).
- App data, agent histories (~/.claude/projects, ~/.codex, ~/.hermes): no changes.

## Write contract (implemented by the org-engine builder)
`~/bin/inbox-path <project-or-alias> <type|handoffs> <subject> [--ext md] [--bundle] [--date YYYY-MM-DD] [--json]`
prints an absolute, collision-free path `~/Inbox/<type>/<slug>/<YYYY-MM>/<YYYY-MM-DD>-<slug>-<subject>[.ext]`
and creates the parent dir. Unknown project → `_unassigned`.
`~/bin/inbox-find [--project X] [--type T] [--latest] [--limit N] [query]` lists matching
items newest first, searching new layout AND legacy flat locations.
Python import: `/Users/zero-suminc./.config/zs-ops/org/inbox_paths.py` (functions `allocate`, `find`, `resolve_project`).

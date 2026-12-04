# sssf-panel

Claude Code mod: a pane beside the chat that shows an SSSF factory: runs, phases, per-agent context bars, events, and the decisions a run is waiting on, with clickable buttons (approve / reject, mark reviewed, stop).

Install (once, any session afterwards):

    claude plugin marketplace add <path to this repo>
    claude plugin install sssf-panel@sssf-fork

Use, in a terminal opened at the root of a repo with the factory installed: `/sssf-panel` opens it, `/sssf-panel-off` closes it and stops polling. It reads `adws/adw_data/sssf.db` with `sqlite3` (must be on PATH). It writes only when you press Reviewed, Approve or Reject, and signals processes only when you confirm Stop with a second press. Run its tests with `claude plugin test mods/sssf-panel`.

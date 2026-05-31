# MM-09

Browser-based clone of the Roland TR 909. Look in the ./docs folder for specifications

Use 'ergo' for all feature planning, run "ergo --help" to learn it.

## Workflow: Ergo tasks and commits

- **Start every task with a `git pull`.** Before doing anything else on a task, pull from
  `origin` to pick up anything another developer pushed. This keeps you working on top of
  the latest `main` and avoids diverging or clobbering someone else's commit.
- **One commit per task.** Each Ergo task is sized to map onto a single, self-contained
  commit. Complete the task, then commit it — don't batch multiple tasks into one commit
  or split one task across several.
- **Task size ≈ commit size.** Tasks are scoped so the resulting change is a suitable
  commit size, typically around 50–250 lines of diff. If a task is growing well beyond
  that, it probably should have been split into multiple Ergo tasks.
- **Commit directly to `main`, then push to `origin`.** No feature branches for this flow.
  Every finished task ends the same way: commit, then `git push`. Pushing is not optional
  and not something to batch up — the remote should always reflect every completed task.
- **One epic at a time; finish the whole epic without asking.** Work is organised into
  epics (a sequence of related Ergo tasks). The agent runs through every task in the epic
  autonomously — completing, testing, committing, and pushing each one — and does **not**
  stop to ask for approval, confirmation, or a check-in along the way. The human reviews
  *after* the epic is done and pushed, by looking at what changed. Don't wait for human
  approval mid-epic; that's not how this flow works.
- **Don't wait for human approval.** Do your best effort on the task and commit it
  yourself. No need to ask before committing.
- **Write a descriptive commit message.** Include a concise summary line plus a body
  explaining what went into the commit and why — what was changed, the reasoning, and any
  notable decisions or trade-offs, typically 20-40 lines. Make it genuinely useful to someone reading the history
  later.

## Workflow: Verifiable tasks

The point of this whole setup is that you can complete tasks and commit them without
asking the human to listen and confirm. That only works if **every task ships with a way
to check its own output by machine.** When planning tasks in Ergo, scope each one so its
"done" condition is something you can *measure and decide on yourself* — not "sounds
right to a human."

- **No task is done without an executable check.** Before you start a task, know how you
  will prove it works: a `cargo test` invariant, a `render → measure → assert` against a
  spec number, or a metric comparison against a TR-8 capture. If you can't name the check,
  the task is mis-scoped — split or reframe it until you can. A task whose only
  verification is "ask the human" is a planning bug.
- **Know which oracle each check uses** (see `docs/dsp-calibration-and-testing-strategy.md`,
  which is the authority here):
  - **Regime A — invariants.** Laws the output must obey regardless of tuning:
    determinism, DC-free, no NaN/Inf, bounded output, no aliasing above the floor, phase
    reset, choke behaviour, clean tails. Fully autonomous, run in `cargo test`, never
    blessed away. These are the cheapest and highest-leverage checks — lean on them.
  - **Regime B — spec numbers.** The explicit targets in the audio-engine spec (kick
    50–60 Hz, snare 175/330 Hz, tom ratios 1:1.5:2.77, clap 8–10 ms burst spacing, etc.).
    Verify by rendering, extracting the feature, and asserting it's within tolerance
    (Appendix B of the strategy doc). Fully autonomous — this is the calibration loop.
  - **Regime C — TR-8 hardware match.** Feature/null distance to a capture of the Roland
    **TR-8** (our ACB-model 909 proxy — *not* a real 909; never relabel a TR-8 artifact as
    909 ground truth). Autonomous **only after** the reference WAV exists in
    `references/<voice>/`. If the capture isn't there yet, write the test so it skips
    cleanly and note the dependency — don't block the task on it, and don't fake the target.
- **Basic liveness is part of verification, not an afterthought.** "It compiles" is never
  enough. A voice task must assert the voice actually **produces sound** (non-silent
  buffer, peak/RMS above a floor) and is **deterministic** hit-to-hit. A knob/control task
  must assert the control **has the right effect** — sweep the parameter and assert the
  measured feature moves the correct direction (parameter monotonicity: TUNE moves pitch,
  DECAY moves decay_tau, ACCENT raises level *and* brightness, etc.). A silent voice or a
  dead knob that still "passes" because nothing checked it is exactly the failure this
  workflow exists to prevent.
- **Use the harness, don't eyeball.** The `dsp-harness` (the `harness/` MCP server wrapping
  the `crates/render` binary and the `analysis/` Python lib — see architecture.md) is the
  machine that closes the loop: the `render` binary dumps a deterministic WAV, the Python
  `analysis` library turns a WAV into a metrics JSON, and the `dsp-harness` MCP tools
  (`render`, `measure`, `compare`, `tune`, `run_suite`, `bless`) expose that as structured
  results you can branch on. Verify through these, and add the new test/golden alongside the
  code in the same task.
- **Know the narrow places the human actually matters — and don't invent others.** The
  human's involvement is limited to: (1) making sure the **TR-8 is connected and powered
  on** so regime-C captures can be acquired — the capture itself is automated by the
  `tr8-capture` MCP server, so beyond "it's plugged in and turned on" no human is needed
  for it; (2) the **post-epic review** — once the epic is finished, committed, and pushed,
  the human looks over what changed (this is also where the `bless` before/after reports
  get a glance before a golden is frozen on an *intended* sonic change); and (3) final
  **taste / blind-listening** sign-off and the **licensing** call. Everything else —
  invariants, spec-number calibration, resampler and envelope tests, parity, realtime
  budget, the regression suite — you run and decide yourself. Don't invent extra "please
  confirm" checkpoints mid-epic, and don't self-certify the taste/licensing call that is
  genuinely the human's.

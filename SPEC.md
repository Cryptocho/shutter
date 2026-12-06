# Shunter

**Product and implementation specification · 2026-12-06 · Linux / Kitty**

Shunter is a local terminal application for directing a team of coding agents. The user talks to Gemini 4 Hydrogen in Chinese, watches work unfold in independent GPT sessions, and can edit an earlier request without carrying the abandoned conversation forward. The main conversation stays readable during long builds and parallel work.

The first release has one Main, one asynchronous Advisor, and a configurable set of workers. The user can watch every worker but only addresses Main.

## 1. Decisions and evidence

| Decision | Consequence |
| --- | --- |
| Hydrogen is Main through `agy acp`. | Hydrogen owns the conversation, asks questions, chooses workers, coordinates them, and reports results. No translation pass or second scheduler. |
| Shunter exposes coordination tools to agy over MCP. | Shunter owns task identities, worker lifetimes, IRC delivery, local execution, and the TUI. |
| Shunter runs GPT sessions directly through a provider adapter. | Model-facing tools follow a pinned Codex profile. The application runs independently of Codex CLI and OMP. |
| Use Rust, Tokio, Ratatui, and Crossterm. | Ship one local executable plus the installed agy dependency. Implement Kitty graphics alongside the text renderer. |
| Rewind uses a whole-session fork before each eligible user turn. | A new branch starts from the saved prefix. The original conversation remains inspectable. Workspace files stay as they are. |
| Capture OMP in real Kitty before designing the corresponding Shunter views. | Keep paired screenshots and a written comparison as UI acceptance evidence. |
| Preserve behavior for features OMP already provides. | Use OMP as the baseline. Change existing interactions only when the user explicitly requests a difference. |

### What already worked

The [ACP probe](acp_rewind.py) on **agy 1.5.25**, ACP v1, Antigravity Starter, and `gemini-4-hydrogen-low` confirmed whole-session fork, streamed text, and history replay. Saving the checkpoint took 15.5 ms and branching from it took 30.4 ms in one short conversation. The edited branch contained exactly A and B′. The model retained A's random value and omitted B's discarded value. Live and replayed events contained no `cursor_update`.

Use those results as a regression fixture. They establish no latency target for long histories. The probe had no tools. Verify MCP after fork and restart, active-turn steering, native tool restrictions, and worker isolation separately. Proceed with checkpoint forks without waiting for a storage benchmark.

## 2. Who does what

| Role | Suggested profile | Responsibilities |
| --- | --- | --- |
| Main | Gemini 4 Hydrogen through agy | Understand the request, agree on consequential choices, delegate, follow up, assess evidence, and answer the user. |
| Advisor | GPT-6.2 Astra, medium | Observe Main, identify a specific deviation, and send a concise correction when useful. |
| Worker | GPT-6 Luna, default | Investigate, implement, integrate, test, or review routine assignments. |
| Worker escalation | GPT-6.2 Sol | Take over when Main determines that Luna cannot resolve the assignment. |
| Specialist | GPT-6.2 Astra | Handle complex architecture, modeling, and comparable design work. Main may route these tasks directly. |

Model names here are user-facing preferences. Resolve the actual provider ID and effort at runtime. The successful low-effort probe does not fix Main's production effort. Show the effective model and reasoning setting. Report an unavailable profile without silently changing model or provider.

### Interaction rules

- Main answers the current question first in short, natural Chinese. Discussion stays conversational. An explicit request to implement authorizes work within its scope. Ask about choices that materially change the outcome or workflow. Avoid a second approval round for an already agreed task.
- Once authorized, Main gives independent tasks to workers concurrently. Include the goal, relevant evidence, constraints, write scope, dependencies, acceptance checks, and expected handoff. Use concise English for technical handoffs by default. Preserve user wording, paths, symbols, and quoted errors where precision matters.
- Main starts routine worker assignments with Luna. Escalate to Sol only when Hydrogen, acting as Main, judges that Luna cannot resolve the assignment. Use Luna’s report, partial results, and the acceptance criteria as evidence. Shunter executes Main’s dispatch decision. Timeouts, retry counts, and status codes never trigger a model upgrade on their own. Include Luna’s findings, the remaining blocker, and the acceptance criteria in the handoff. Use Astra for complex architecture, modeling, or comparably demanding design work. A routine task that remains blocked after Sol reports back requires reassessment by Main.
- Main delegates design, code changes, integration, and verification. Assign independent verification to a different worker. Return defects to the original owner with reproduction steps, then rerun the affected check. Main can inspect evidence without taking over implementation.
- Record reusable discoveries, environment quirks, commands, and validation results in project notes when relevant. Link to the evidence from the session. Preserve existing project conventions.
- Keep roles separate from named agent profiles. A role defines instructions, allowed tools, and delegation rights. A profile binds a role to a model, effort, and optional prompt additions. Allow multiple instances per profile and explicit project overrides. Capture the effective configuration with each run. Keep worker delegation disabled unless a role enables it.

### Example project configuration

The following TOML illustrates the proposed Shunter configuration. Profile keys are stable local names. The provider adapter resolves the model aliases. Main sees the available names, descriptions, responsibilities, and model selection rules through its tool descriptions. It does not need to read a Codex configuration file.

```toml
[main]
backend = "agy-acp"
model = "hydrogen"
skill = "human-main-agent"

[advisor]
model = "astra"
effort = "medium"
instructions = "WATCHDOG.md"
syncBacklog = true

[roles.implement]
description = "Own a scoped change and address defects found by verification."
tools = ["exec_command", "write_stdin", "apply_patch", "view_image", "find", "send_message"]

[roles.architecture]
description = "Solve complex architecture and modeling problems."
tools = ["exec_command", "write_stdin", "find", "send_message"]

[profiles.builder]
role = "implement"
model = "luna"

[profiles.builder_escalation]
role = "implement"
model = "sol"

[profiles.architecture]
role = "architecture"
model = "astra"
```

Validate unresolved profiles, unsupported effort settings, and unavailable tools before dispatch. Supply separate defaults for exploration, integration, and verification. A tool list limits the advertised interface. Host shell access can still modify files, so enforce any promised read-only workspace policy at the executor boundary.

## 3. Runtime boundaries

```mermaid
flowchart TD
    U["Kitty TUI"] <--> R["Shunter session runtime"]
    R <-->|ACP over stdio| H["agy · Hydrogen"]
    H <-->|MCP calls| M["Shunter coordination tools"]
    M <--> R
    R <--> W["GPT worker sessions"]
    W <--> P["Local tools and jobs"]
    R --> J["Session log and IRC"]
    J --> A["GPT Advisor"]
    A -->|Advice| R
    J --> U
```

Start with modules in one Rust package. Keep the UI, ACP client, MCP server, GPT adapter, job manager, and session store independently testable. Avoid importing the Codex workspace to obtain tool definitions. Keep one shared Cargo target directory for the project. Use a low-debug-info development profile for routine builds and measure a clean build, an incremental rebuild, and target size before adding heavy dependencies.

Use an ordered event stream per branch. A single coordinator serializes branch changes and user submissions. Network calls, subprocess I/O, image decoding, and model streams run asynchronously. Never hold the coordinator across an unbounded wait. Coalesce redraws, preserve text and message order, and spool large outputs independently of the UI.

Store a stable session ID, branch ID, ordered event number, source identity, turn or task ID, event kind, and payload or artifact reference. Attach provider IDs and a run generation to live callbacks. Keep transcript content distinct from its collapsed display. Persist before acknowledging a dispatch. Replaying history must never execute a tool, start a worker, or send a message again.

### Main integration

1. Start the installed `agy acp` over stdio. Keep diagnostics on stderr. Negotiate ACP v1, inspect fork and load support, and select Hydrogen from the advertised options. Use the user's existing agy sign-in. Load Main’s supplemental instructions through agy's native skill mechanism using the existing `human-main-agent` skill. Use the configured copy from an agy-supported skill location, such as `.agents/skills/human-main-agent/SKILL.md` in the workspace. Configure Main to load it at session start and after context compaction. Verify activation through ACP in fresh, loaded, and forked sessions. Keep the instructions in the skill so they can be maintained in one place.
2. Supply the Shunter MCP server during session creation, load, and fork where supported. For client-configured HTTP MCP, start agy with `--process-per-session`. Bind locally with an unguessable per-run credential. Verify the callback belongs to the active branch. Rebind after restart and reject stale connections.
3. Consume `session/update` by session and turn. Append `agent_message_chunk` text once. Render tool events, questions, approvals, completion, cancellation, and errors separately. Preserve original Markdown. Use ACP for the normal path, with no terminal scraping.
4. Configure a coordinator-only agy profile using supported controls. Verify which native tools remain visible and executable. Test an attempted direct edit and an independent native worker launch in a disposable project. Record any unenforceable restriction explicitly. Do not describe a prompt instruction as a hard permission boundary.
5. Test the actual GPT provider early with one authenticated streamed response, a tool call, and a continuation. Keep credentials out of transcripts. Surface unsupported tool formats, quota errors, and authentication failures distinctly.

## 4. Coordination, IRC, and supervision

### Main's MCP surface

Use Codex collaboration v2 naming where semantics match. The following names describe operations before any MCP namespace is added. Explicitly document Shunter extensions.

| Operation | Required behavior |
| --- | --- |
| `spawn_agent` | Resolve profile and task name using the worker selection rules, start asynchronously, return stable identity and initial status. |
| `spawn_batch` | Shunter extension. Launch independent assignments without awaiting their results. Report per-item successes and failures. |
| `send_message` | Deliver IRC to a specific agent. Preserve sender, recipient, full body, and delivery state. |
| `followup_task` | Reuse an existing agent's context and wake it if idle. |
| `list_agents` / `wait_agent` | Report the roster or wait for new activity, timeout, interruption, or user input. Wake promptly on pending messages. |
| `interrupt_agent` | Interrupt a turn while retaining the agent for follow-up. Distinguish interruption from permanent shutdown. |
| `read_agent_history` | Shunter extension. Read a bounded transcript range by agent and cursor, with links to full outputs. |

Use idempotent dispatch IDs. A retry after a lost reply must not spawn a duplicate worker. Mark ownership of overlapping writes and serialize conflicting assignments or use separate worktrees. Start independent tasks immediately. Keep the TUI responsive while Main waits.

### IRC

IRC is Shunter's agent messaging layer. Main and workers can exchange direct messages in both directions. Allow worker-to-worker messages within the same active branch. The user observes worker sessions read-only.

Each message carries a unique ID, branch, sender, recipient, ordered sequence, body, and optional reply or task ID. Keep completion, ordinary messages, user prompts, tool events, and advice distinguishable. Persist a message once and deduplicate retries. Track queued, delivered, failed, and superseded states. A delivery acknowledgment does not imply the model acted on the message.

Deliver actionable messages to idle Main through an ACP prompt. For a running Main, use verified steering or queue at the next safe boundary. Label internal traffic with its actual source. Queue ordinary worker updates together when appropriate, preserving the original bodies. Keep urgent corrections and user instructions individually visible. Never make an IRC message a user-editable rewind point.

### Advisor

- Give Advisor its own context and a durable read position. Supply user constraints, Main's visible conversation, dispatches, waits, interruptions, relevant tool outcomes, and **the complete text of every IRC message sent by or addressed to Main**. Include initial assignments and follow-ups even when encoded as tool calls. Preserve long messages across chunks with sequence numbers. UI truncation must not reach Advisor.
- Review asynchronously on relevant events. Make `reviewInterval` configurable and enable `syncBacklog` by default. Catch up after a delay or restart in order. Main continues while review runs. No tool, dispatch, or normal reply waits for Advisor approval.
- Load the configured watchdog instructions. Intervene for concrete issues such as premature implementation, Main taking over a fix, ignored feedback, or needless blocking. Return a short correction tied to an event or stay silent. Deduplicate unresolved findings. A correction alone must not trigger a new review of itself.
- Show advice and its delivery state. Send urgent advice through steering when verified. If steering fails, retain the advice for the next boundary and show it as pending. Drop stale advice from the active delivery queue after rewind, keeping it in the old branch's log.

## 5. Rewind is required

The user selects an earlier Main prompt, edits the original text, and resubmits it. The model sees the prefix before that prompt plus the replacement. Editing B in A → B → C produces A → B′. The abandoned branch still shows A → B → C. **Rewind changes conversation state only.** Files, commits, and external side effects remain. Say this once in the picker.

### Saving a boundary

For each top-level user submission at an idle turn boundary, serialize these actions with IRC delivery.

1. Pin the prefix event number and save a whole-session `session/fork` of the active Main. Keep using the original session for normal work. The saved copy stays idle. Before the first prompt, a fresh session with the same configuration represents the empty prefix.
2. Persist the checkpoint ID, parent branch, source prompt ID, text and attachment references, prefix position, worker history positions, Advisor position, and pending task metadata. Only then submit the user prompt. If the fork fails, preserve the draft and offer retry or explicit continuation without that checkpoint.
3. Skip internal notifications, side questions, streamed chunks, and tool continuations. A user message submitted during a running turn can be queued as a new turn or sent immediately as steering. Clearly mark steering as part of the current turn until exact mid-turn rewind is verified.

### Restoring a boundary

- Opening the picker or cancelling an edit changes nothing. On resubmission, fence off old dispatch, pause delivery, and quiesce work that might still write into the shared workspace. Show any job that cannot stop. Prevent a conflicting new writer until the old writer has stopped.
- Fork the saved checkpoint into a fresh active session. Verify the model and the MCP binding. Restore Shunter's event prefix, identities, and mailboxes. Reconstruct worker and Advisor contexts from the same prefix or leave them parked until needed. Never continue a provider thread containing discarded turns. Pending historical tool calls must not run again on replay.
- Atomically activate the new branch and deliver only the edited input. Preserve the saved checkpoint for future edits. Route late IRC, tool results, and advice to their original branch. On restore failure retain the original history and edited draft, report stopped jobs, and allow retry.
- Persist the branch map across application restarts. Exclude internal checkpoint sessions from Shunter's user session list. Never delete an agy session or shared artifact while referenced by a retained branch. If a checkpoint is missing, mark that boundary unavailable. Never fake rewind by hiding transcript rows.

A future position-fork optimization requires a valid advertised cursor at the selected boundary and the same regression tests. Keep advance snapshots as the working baseline. Record storage growth and latency opportunistically during ordinary long sessions.

## 6. GPT worker tools

Compatibility is measured at the model boundary. Choose one upstream Codex revision, record its commit SHA, model profile, prompt variant, enabled features, and tool definitions in a fixture manifest. Start with collaboration v2 and unified exec. Capture only relevant public definitions and synthetic test cases. Review upstream changes deliberately.

For each supported tool, compare the name, tool kind, description, argument names, types, defaults, missing versus null values, accepted input, success payload, output truncation, and errors. Snapshot the outbound provider request and the continuation after the tool result. Keep a short list of intentional differences. Rust types and shared names alone cannot establish compatibility.

| Surface | Acceptance examples |
| --- | --- |
| `exec_command` | Respect working directory, shell, TTY, yield interval, and output budget. A quick command returns output and exit status. A long command returns an addressable live session and partial output. |
| `write_stdin` | Empty input polls. Interactive input reaches the correct process. Return new output once, then the terminal result. Test stale handles, nonzero exits, Unicode, and truncation. |
| `apply_patch` | Match the selected Codex freeform patch grammar when available. Exercise add, update, rename, delete, ambiguous context, and failed hunks. Check resulting files and diagnostics. Declare any provider-specific wrapper. |
| `view_image` | Deliver actual image content to a capable model and render the same artifact in Kitty. Report a missing or unsupported file clearly. |
| Collaboration | Expose the pinned subset appropriate to the role. Keep message delivery distinct from waking an idle agent. No implicit recursive spawning. |
| Shunter extensions | Keep `find`, `glob`, `grep`, service controls, and other additions separately identifiable. Preserve upstream argument semantics on compatible tools. |

Shunter owns the GPT tool loop. Assemble complete calls before execution, correlate results by call ID, and preserve the provider's required continuation items. A disconnected stream must not cause a second execution of a completed write. Run local commands as the current user in the assigned workspace. Show the working directory and task owner. Respect configured permissions and route requests requiring user input to Main's UI.

### Search and local jobs

- `find` accepts a behavior or implementation question. Rank candidate paths and lexical matches, optionally use a configurable judge, and verify snippets against current files. Return paths, line ranges, and short excerpts. Keep direct `glob` and `grep` cheap. Show search stages and support cancellation.
- A foreground command can move to the background without restarting. Retain its handle, output cursor, ownership, progress, and exit status. Cancellation targets its process group. Switching views or opening a side question leaves jobs running.
- Named services expose starting, ready, failed, and stopped states. Support log or port readiness checks, deadlines, log inspection, and explicit stop. Use real progress totals when available and an activity indicator otherwise.
- Keep job records across restarts. Reconcile live handles with owned processes. Never claim an old PID is still the same job without evidence. Initially stop managed services on clean application exit and document that policy in the UI.

## 7. Terminal experience

Design against the captured OMP reference with the user's Kitty font, theme, and density. Prioritize legible Chinese, compact vertical spacing, recognizable Nerd Font glyphs, clear ownership of tool activity, and a stable input editor. Preserve the user's terminal configuration.

| View | Interaction and visible state |
| --- | --- |
| Main | Streaming Markdown, compact tool cards, long paste handling, multiline editing, history, attachments, and a status line with model, effort, activity, and available usage data. Show unknown usage as unknown. |
| Agent Hub | A live roster with task, role, model, activity, unread count, and completion state. Open the selected transcript read-only. Escape returns to Main without cancellation. Restore Main's draft and scroll anchor. |
| Worker / Advisor | Inspect full messages, IRC direction and body, tool calls, outputs, attachments, and errors. No input target or direct user steering. Keep full tool output available even when the model received a bounded result. |
| History / rewind | Configure compact, expanded, and full-detail history. Display branch ancestry, available checkpoints, original prompts, and the consequence of restoring. Separate selection, edit, submit, and cancel. |
| `/btw` | Ask a side question while work continues. Snapshot available context into an isolated read-only conversation. Store the answer separately. Only an explicit user action forwards a conclusion to Main. |
| Jobs | Inspect command progress, scroll logs, move a process to the background, and stop one job independently. |

Maintain per-view scroll anchors, unread positions, and expansion state. Follow new text only when already at the bottom. Handle CJK, combining marks, emoji clusters, tabs, and icon widths at cell boundaries. Render Kitty images with per-view placement ownership. Clip to the viewport, remove obsolete placements on overlays and view switches, and reposition on resize. Keep image bytes available for redraw. Provide a useful text fallback outside Kitty.

### Mandatory OMP reference capture

Before implementing each matching view, capture the installed OMP in **Xvfb + real Kitty** with `kitten @ screenshot`. Repeat with Shunter under matching settings. Text dumps are useful for synchronization and assertions. PNGs are required to evaluate glyphs, colors, images, clipping, and spacing.

The local development environment already provides OMP, Codex, agy, Xvfb, and Kitty.

1. Record OMP, Kitty, and kitten versions, theme, font and fallbacks, font size, DPI, window padding, cell dimensions, terminal rows and columns, locale, and fixture revision. Use a private fixture workspace with synthetic data. Start at 2560 × 1440 display resolution and include a narrower terminal. Match the actual terminal grid between applications.
2. Confirm Kitty has X11 support. On Gentoo check the `X` USE flag for `x11-terms/kitty`. Verify `kitten @ screenshot --help` and that a test window opens on the virtual display. If X11 support is absent, report the missing dependency and use an X11-capable test build. Leave the desktop configuration untouched.
3. Allocate a private display and socket for each run. Clear inherited Wayland variables and force Kitty's X11 backend. Target that instance with remote control. Avoid global key injection, desktop screenshots, and the user's active IME. Wait for the desired state and a stable frame before capture.
4. Keep paired PNGs, grid metadata, and a short review under `artifacts/tui/<case>/<grid>/`. Compare alignment, line wrapping, hierarchy, colors, and image placement. Mask volatile clocks and IDs for automated diffs. Review actual images and document intentional differences, especially read-only worker views.

The following is the capture pattern for a test runner. Run it inside `xvfb-run -a -s "-screen 0 2560x1440x24 -nolisten tcp"` with a private directory, absolute paths, a controlled Kitty config, and one visible window. Set `app` to the OMP or Shunter executable and `case_name` to the scenario ID. The runner supplies the executable `fixture_driver` for input and readiness checks. This is an integration template.

```bash
set -eu
: "${DISPLAY:?use xvfb-run}" "${run_dir:?}" "${fixture_conf:?}" "${app:?}"
unset WAYLAND_DISPLAY WAYLAND_SOCKET KITTY_LISTEN_ON
export XDG_SESSION_TYPE=x11
addr="unix:$run_dir/kitty.sock"
kitty --config "$fixture_conf" -o linux_display_server=x11 \
  -o allow_remote_control=socket-only --listen-on "$addr" \
  "$app" >"$run_dir/kitty.log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' EXIT
timeout 15s bash -c 'until kitten @ --to "$1" ls >/dev/null 2>&1; do sleep 0.1; done' _ "$addr"
# This project-supplied driver must exit successfully only once the frame is ready.
timeout 45s "$fixture_driver" "$addr" "$case_name"
kitten @ --to "$addr" ls >"$run_dir/windows.json"
kitten @ --to "$addr" screenshot "$run_dir/frame.png"
test -s "$run_dir/frame.png"
```

Capture an empty prompt, a multiline Chinese draft with Nerd Font icons, streaming Markdown, collapsed and expanded tool output, parallel workers, a worker transcript, a long IRC message, a side question, and progress updates. Exercise multiple images, scroll out and back, switch views, open and dismiss overlays, and resize while streaming. For Shunter-only states such as the checkpoint picker, record the nearest OMP interaction and a dedicated acceptance screenshot. Teardown must release the socket, X server, and all test-owned child processes.

## 8. Delivery order and acceptance

Each milestone should leave a reproducible demo. Start the terminal prototype and the real ACP/MCP integration probe independently. Keep model-free fixtures available for UI and failure tests.

| Milestone | Evidence required |
| --- | --- |
| 1. Reference and terminal prototype | OMP capture pack, matching Shunter screenshots, two concurrent simulated streams with distinct images, preserved scroll and draft, and a read-only worker viewer. Choose the scrollback strategy from these results. |
| 2. Real Main and rewind | Hydrogen calls a harmless MCP echo tool. Run the A/B/C test below, restart Shunter and agy, edit B again from the saved checkpoint, and call echo on each new branch. Record actual IDs, method results, and any tool restrictions. |
| 3. GPT compatibility | Record the upstream revision and active provider profile. Pass the shell, stdin, patch, and image fixtures. Demonstrate one real GPT worker completing a tool call and continuing from its result. |
| 4. Team workflow | A discussion prompt launches zero workers. An explicit implementation request launches two independent workers concurrently. One reports a blocker while Main is busy. Another completes while Main is idle. Verify both deliveries and a follow-up to the original owner. Exercise Luna for routine work, Sol when Main judges that Luna cannot resolve the task, and direct Astra routing for a complex architecture or modeling task. |
| 5. Advisor and branch isolation | Delay Advisor deliberately. Main still dispatches and processes results. Verify every Main IRC body in sequence, including a message longer than the UI preview. Deliver one correction without a feedback loop. Rewind during active work and inject a late old-branch reply. It must remain outside the new branch. |
| 6. Long-running use | Verify `/btw` isolation, behavior search, backgrounding without restart, service readiness, independent cancellation, and restart recovery. Inspect the paired Kitty images under simultaneous message, log, and image updates. |

### Permanent rewind regression

Generate independent random strings K, D, and N outside the model. In A give Main `KEEP=K`. Before B save the checkpoint. In B give it `DROP=D`. In C ask for all known labels and verify K and D. Rewind to B and replace the entire draft with `NEW=N` and a request for all known labels. Verify K and N are present and D is absent. Inspect the submitted payload, replay the edited history, and confirm only A and B′ appear as user turns. Verify the original still contains A, B, C and the checkpoint still ends after A. Do not leak the discarded value through the test instructions, tool responses, or Advisor.

For the active-worker variant, send a distinct random marker over old-branch IRC after the checkpoint. Delay a second message until after restoration. Neither marker may reach the restored Main, a resumed worker, or Advisor. Keep audit records on the original branch. Test a failed restore and cancellation of the draft separately.

### Completion criteria

Deliver the executable, minimal configuration example, setup notes, automated fixtures, and a short run report with commands, actual versions, screenshots, observed deviations, and remaining limitations. Distinguish mock results from live provider and terminal results. The release requires a real end-to-end run on Linux with Kitty. Do not substitute an ACP-only probe for the full team test.

## 9. Implementation references

Use these as starting points. Record the exact source revision or installed version used for compatibility tests and screenshot baselines.

- **Antigravity** — [ACP setup](https://antigravity.google/docs/cli/acp/), [agent skills](https://antigravity.google/docs/skills/), [session control, steering, and MCP flags](https://antigravity.google/docs/ide/extensions/acp/), [CLI changelog](https://github.com/google-antigravity/antigravity-cli/blob/main/CHANGELOG.md).
- **ACP** — [Prompt turns](https://agentclientprotocol.com/protocol/v1/prompt-turn), [fork proposal](https://agentclientprotocol.com/rfds/session-fork), [cursor proposal](https://agentclientprotocol.com/rfds/session-cursors). Check capabilities at runtime.
- **Codex** — [Collaboration specs](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/multi_agents_spec.rs), [shell specs](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/shell_spec.rs), [unified exec](https://github.com/openai/codex/tree/main/codex-rs/core/src/tools/handlers/unified_exec), [patch handler](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/apply_patch.rs), [image handler](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/view_image.rs).
- **OMP** — [TUI](https://github.com/can1357/oh-my-pi/blob/main/docs/tui.md), [Agent Hub](https://github.com/can1357/oh-my-pi/blob/main/docs/agent-hub.md), [Advisor](https://github.com/can1357/oh-my-pi/blob/main/docs/advisor-watchdog.md), [side questions](https://github.com/can1357/oh-my-pi/blob/main/docs/rpc.md#side-questions-btw), [find](https://github.com/can1357/oh-my-pi/blob/main/docs/tools/find.md), [Bash runtime](https://github.com/can1357/oh-my-pi/blob/main/docs/bash-tool-runtime.md).
- **Kitty** — [Remote control and screenshot](https://sw.kovidgoyal.net/kitty/remote-control/), [command-line options](https://sw.kovidgoyal.net/kitty/invocation/), [graphics protocol](https://sw.kovidgoyal.net/kitty/graphics-protocol/).

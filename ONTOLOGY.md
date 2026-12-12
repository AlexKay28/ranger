# ranger — ontology: the vocabulary registry

ranger's own domain terms, one line each, in the agent-ontology contract
shape: **meaning | where it lives | pinned by**. This registry is a
pointer table, not a re-statement — the full prose lives in
[docs/PARADIGM.md](docs/PARADIGM.md) (design laws, plan→act→check) and
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (layers, file map). Every
"where it lives" symbol and every "pinned by" test below is verified
mechanically by `tests/test_ontology_doc.py` — a term that drifts from
the code reddens the suite the same way an uncited claim does.

Intended use: resolve task terms against THIS registry before composing
goals, so a goal's words mean what the code means (see SKILL.md,
"Work in a project ontology").

| Term | Meaning | Where it lives | Pinned by |
|---|---|---|---|
| run | One call = one process = one contract: a single headless harness CLI invocation; every command converges on the one seam (PARADIGM law 1) | `ranger/_engine.py:EngineMixin._run` | `test_quote_matches_the_real_prompt_byte_for_byte` |
| prompt | The composed bytes actually sent to the harness — recall block, grants, board block, effort directive and all (ARCHITECTURE, "One seam") | `ranger/_engine.py:EngineMixin._compose_prompt` | `test_costs_prompt_chars_track_the_real_prompt` |
| frozen prompt template | A prompt contract in the frozen layer: changing it is a breaking change, pinned by the suite (PARADIGM law 2) | `ranger/_contracts.py:_do_prompt` | `test_command_prompt_contents` |
| composition seam | Where a run's options are resolved and the prompt assembled — one place, shared by sync, async, and quote | `ranger/_engine.py:EngineMixin._prepare_run` | `test_prose_grant_injected_into_prompt` |
| act | The statement half of plan → act → check: make the change, report narration the caller never branches on | `ranger/_commands.py:CommandsMixin.do` | `test_do_snapshots_best_effort` |
| plan | The expression half: an open-ended answer or one small step produced before acting | `ranger/_commands.py:CommandsMixin.ask` | `test_recording_keeps_raw_prompt_and_pairing` |
| gate | Deterministic acceptance boiled down to a bool: the shell exit code, no model opinion | `ranger/_commands.py:CommandsMixin.gate` | `test_gate_exit_code_booleans` |
| verdict | A grammar-parsed, raise-on-ambiguity decision — never trusted prose (PARADIGM law 2) | `ranger/_contracts.py:_parse_check_verdict` | `test_check_parses_verdicts` |
| check | Agent-verified fact with a YES/NO verdict; ambiguous, contradictory, or uncertain replies raise | `ranger/_commands.py:CommandsMixin.check` | `test_check_rejects_unparseable_verdicts` |
| claim | One agent's words about another's work — kept an unverifiable statement until checked against the repository | `ranger/_multi.py:MultiMixin.verify_claims` | `test_claims_get_per_claim_check_verdicts` |
| budget_exhausted | The honest red-flag on a spend-stopped loop: the budget — not `max_iter` — stopped it; never success | `ranger/_loops.py:LoopsMixin._budget_guard` | `test_budget_stops_loop_with_honest_flag` |
| last_gate | The failing gate's own clipped evidence `{"kind", "ok", "output"}` — read this, not the report, on failure | `ranger/_loops.py:LoopsMixin._gate_evidence` | `test_string_gate_last_gate_stays_three_keys` |
| board row | One `{name, ts, label, text}` a completed dialogue run posts to the opt-in shared board | `ranger/_board.py:Board.rows` | `test_completed_ask_posts_exactly_one_row` |
| board block | The prompt fragment latest-first board rows are read back through, framed NOT-verified and bounded by `board_budget` | `ranger/_board.py:board_block` | `test_board_block_is_empty_for_every_default_agent` |
| attach | Board membership: a `with_config` clone sharing ONLY the board, posting and reading under one name | `ranger/_board.py:Board.attach` | `test_attach_is_sugar_for_with_config` |
| runlog row | One honest JSONL record per completed run and gate evaluation — timestamp, label, backend+model, prompt DIGEST only, `last_gate`, error class, `costs_delta` | `ranger/_runlog.py:run_record` | `test_non_loop_rows_keep_today_exact_key_set` |
| digest | Honest absence-proof of a text: char count + SHA-256 prefix, never the text itself | `ranger/_runlog.py:digest_prefix` | `test_predicate_over_budget_clips_marked_and_digests_full` |
| chain | The tamper-evidence spine: each row's `prev` digest links to its predecessor; the caller audits with `ranger.verify_chain` | `ranger/_runlog.py:verify_chain` | `test_verify_chain_is_exported_caller_tooling` |
| snapshot / rollback | Recoverable mutation: a hidden-ref git snapshot before, a restore of every touched path after | `ranger/_snapshots.py:SnapshotMixin.snapshot` `ranger/_snapshots.py:SnapshotMixin.rollback` | `test_rollback_on_fail_restores_on_red` |
| costs ledger | The cumulative per-agent spend `{"calls", "chars_in", "chars_out", "tokens_in", "tokens_out", "wall_s"}` — real tokens once the backend reports them | `ranger/_engine.py:EngineMixin.costs` | `test_costs_ledger_is_per_agent` |
| quote | Price a run BEFORE paying: zero model calls, byte-identical composition, chars/tokens/segments breakdown | `ranger/_commands.py:CommandsMixin.quote` | `test_quote_never_spawns_or_mutates` |
| recall | Bounded recent dialogue history prepended to a prompt — colors dialogues, never facts (PARADIGM law 4 corollary) | `ranger/_engine.py:EngineMixin._recall_block` | `test_recall_is_skipped_for_pure_commands` |
| purity (history-free call) | Fact commands and judges run memory- and session-free: a verdict must not be a function of chat | `ranger/_contracts.py:_PURE_LABELS` | `test_pure_commands_drop_harness_session` |
| backend / adapter | One small class per harness CLI — `build_cmd()` + `parse_output()` over the same control flow (ARCHITECTURE, decision 2) | `ranger/_backends.py:register_backend` | `test_register_custom_backend_and_run_it` |
| effect (already-applied) | The run_log-backed replay verdict on a retried effectful command: landed → honest no-op, target changed → loud refusal | `ranger/_effect.py:replay_verdict` | `test_edit_retried_after_post_write_death_noops` |
| retry ladder | The fixed escalating backoff (2.0 → 8.0 → 30.0 s) infra failures sleep; pacing is not capacity | `ranger/_util.py:CAPACITY_BACKOFF_S` | `test_capacity_retries_sleep_the_escalating_schedule` |
| clipped row | A run_log payload over the frozen byte cap: clamped with an honest marker (best-effort) or refused quoting the bound (strict) — digest still over the full text | `ranger/_runlog.py:_MAX_ROW_BYTES` | `test_strict_over_cap_row_refuses_and_quotes_the_bound` |
| verification step | The issue-#92 caller-side protocol: one immutable goal + zero-arg mechanical gate + `max_iter` goal-call budget; gate first, a green pre-gate passes at zero agent calls, the first exhausted step skips every downstream one | `ranger/_steps.py:Step` | `test_green_pre_gate_passes_at_zero_agent_calls` |

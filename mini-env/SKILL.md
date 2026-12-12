# Mini-env practice

## Answer the task

Read the prompt and its fixtures; satisfy its requested fields and types. Return
exactly one valid JSON object, with no status text or Markdown fences. Include a
nonempty, concise `explanation` grounded in the supplied facts. For a Python
task, put the complete runnable source in the JSON string `program`; escape it
as JSON. Do not invent observations or claim a check passed without evidence.
Do not use network or git, modify files, or inspect outside the task workspace
while answering. The program requested by a task may perform the file operations
the task specifies when the evaluator runs it.

Use `from rangers import Ranger`. `Ranger(cwd=...)` sets the agent's working
directory; `ask(prompt)` returns text, while `do(goal)` requests filesystem work.
An `ask` prompt and a working directory alone do not enforce isolation. Use the
backend and configuration specified by the task; use `memory=False` when calls
must not recall earlier answers. `check(condition)` returns an agent judgment,
not a command's exit status, and can raise `RangerError` if its verdict cannot
be parsed.

For mechanical verification, `agent.gate(command)` runs a shell command in the
agent's cwd. Its result is truthy only for exit code zero and exposes `ok`,
`code`, and `output`; a timeout is false with `code=None`. Inspect and report
failure output, and make a required failure exit nonzero. When invoking the
current Python interpreter in a shell command, use `shlex.quote(sys.executable)`;
`python` is not necessarily available. A successful gate establishes only what
its command actually checks.

For triage, use the specified fixture backend, ask once per ticket in input
order with its text in the prompt, and use the stripped response as the priority.
Write exactly the requested records, then gate a real JSON validity check. Do
not hardcode fixture answers. Handle a failed gate with a diagnostic and nonzero
exit. The fixture backend is supplied by the evaluator, not a general backend.

## Iterate and learn from evidence

The runner gives each task a separate workspace and calls `ask` with
`auto=False`, `memory=False`, and `retries=0`. It permits at most the configured
attempts per task, stops on a pass or agent-call error, and sends failed check
details on the next attempt. Correct the reported failure rather than asserting
success. The task-call ceiling is selected tasks × attempts; optional analysis
adds one call. Ranger `retries` handles harness failures, not task improvement.
For other workflows, keep improvement loops bounded and verify after each change;
`loop(instruction, gate, max_iter=...)` checks the gate before work and after
each attempt, returning an `achieved` result rather than guaranteeing success.

Review the saved `skill.md`, `tasks.json`, and `results.json` together: distinguish
wrong answers or program failures from agent-call errors and inadequate checks.
An empty checks list means the implemented checks passed, not that the explanation
or solution is generally correct. Triage executes generated code against three
fixtures; its gate check does not prove JSON validation or exercise the failure
branch. The workspace, read-only backend request, and temporary execution
directory are not a security sandbox; use trusted backends and code in suitable
isolation.

Change guidance only when observed failures support it; preserve prior results,
rerun the same tasks with the same model and settings, and compare responses,
checks and explanations across multiple runs. A proposed or applied change is not
proof of improvement. Reproduce suspected library bugs separately and test fixes;
correct benchmark expectations only when they are wrong. See `mini-env/README.md`
for runner options, analysis, and evaluation limits.

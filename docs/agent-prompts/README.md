# Agent Prompts

The system prompts live in **`packages/orchestrator/app/prompts/`** — that is the
only copy, and the one shipped in the npm package.

(Copies used to be kept here too; they drifted out of sync with the real ones
and were removed. Edit prompts in `app/prompts/`, bump the `# Version:` line,
and measure the change with `packages/orchestrator/eval/`.)

# Practice app

A small to-do API with one good release and five broken ones. Pulse Guard is developed and tested on it.

| Release | What goes wrong |
|---|---|
| `good` | Nothing |
| `code-error` | Ticking off a task fails with a `TypeError` (run `traffic` to trigger it) |
| `crash-loop` | Crashes every time it starts |
| `bad-config` | Stops because a setting is missing |
| `memory-leak` | Uses 1 MB more every second until Docker stops it |
| `frozen` | Runs, but stops answering after 8 seconds |

Docker must be running. From this folder, with the orchestrator's Python:

```
python practice.py release good
python practice.py release code-error
python practice.py traffic
python practice.py remove
```

Watch it with `pulse guard practice-app`. Add `--act` to let Guard restart it or roll it back. Guard goes back only to a release that it has seen run without problems for 2 minutes, so start with `good`.

The app listens on http://127.0.0.1:4100, on this computer only. `faults/` holds the one file that each broken release changes.

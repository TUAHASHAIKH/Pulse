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

Each release is also committed to a small git repository of its own, `.pulse/practice-app` in the Pulse folder, and its image is labelled with that commit. That is how `pulse heal` finds the code that crashed:

```
pulse heal --code .pulse/practice-app
```

It writes a fix with your own AI key (`pulse init`), tests it in Docker and puts it on a local branch. For `crash-loop` the app's tests show the crash, so the fix can be verified. For `code-error` they don't, so Pulse first writes a test that fails like the live app, proves the fix with it and puts both on the branch.

The app listens on http://127.0.0.1:4100, on this computer only. `faults/` holds the one file that each broken release changes.

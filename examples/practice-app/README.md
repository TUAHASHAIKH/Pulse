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

## With GitHub

Guard can also report a crash as an issue, and GitHub then writes and tests the fix by itself:

1. Create an empty **private** repository. Guard refuses public ones, because crash logs would be readable by everyone.
2. In that repository, add the secret `PULSE_AI_KEY` with your own AI key (Settings, Secrets and variables, Actions). For another provider than Anthropic, also add the variable `PULSE_AI_PROVIDER`.
3. In Settings, Actions, General, allow GitHub Actions to create pull requests. Without it, Pulse gives you a link to open the pull request yourself.
4. `python practice.py connect <owner/name>` puts the app and the workflow `pulse-heal.yml` in it.
5. Create a fine-grained token for only that repository with read and write access to Issues, and set it as `GITHUB_TOKEN` in the terminal that runs Guard.
6. `pulse guard practice-app --github <owner/name>`, then release a broken version.

For your own app, copy `pulse-heal.yml` to `.github/workflows/`, and build its image with the label `org.opencontainers.image.revision` set to the commit.

## On Kubernetes

Guard can also watch an app on Kubernetes. To try it on your own computer, install [Minikube](https://minikube.sigs.k8s.io) and start it with Docker running:

```
minikube start --driver=docker --memory=2200 --cpus=2
python practice.py release good --on kubernetes
pulse guard practice-app --on kubernetes --context minikube --act
python practice.py release crash-loop --on kubernetes
python practice.py traffic --on kubernetes
python practice.py remove --on kubernetes
minikube stop
```

- An app is a Deployment. StatefulSets and DaemonSets are not supported.
- Guard uses `kubectl` with your own access, always on the cluster it started with, and only ever runs `rollout restart` and `rollout undo` (plus a note on the Deployment that it did).
- A rollback also brings back the settings in the Deployment, but not a changed ConfigMap, Secret or database. If a tool such as Argo CD manages the Deployment, that tool may undo the rollback.
- Memory use is not measured there. A leak is noticed when Kubernetes stops the app for using too much.
- For `pulse heal`, put the commit in the annotation `org.opencontainers.image.revision` of the pod template.

The app listens on http://127.0.0.1:4100, on this computer only. `faults/` holds the one file that each broken release changes.

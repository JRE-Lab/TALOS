# TALOS

TALOS uses AI agents to plan a software update for a group of Windows servers, and fixed code to check each step and roll back if something breaks.

![The Critic rejects a plan that would take down both servers in a pair](docs/images/critic-blocks-plan.png)

*From [talos-sandbox](https://github.com/JRE-Lab/talos-sandbox), a browser demo with scripted scenarios and a simulated fleet. It shows the same flow as this repo but is not a recording of it.*

## Why it matters

AI models are good at planning and explaining, but they can be wrong. TALOS does not let a model run commands or decide whether a server is healthy. The model proposes. Ordinary, testable code decides.

## Who does what

| Agent (AI model) | Job |
|---|---|
| Planner | Turns an update request into ordered steps, starting with one test server |
| Critic | Reviews the plan against the server layout and can reject it |
| Diagnostician | After a rollback, suggests the likely cause and a build to try |
| Reporter | Writes a report from the event log |

| Fixed code | Job |
|---|---|
| Orchestrator | Runs the approved plan and waits for human approval where the plan asks for it |
| Health gates | Compare live readings with the numeric limits in the approved plan |
| Deployer | Runs one fixed script over WinRM and accepts only version numbers such as `2.1.4` |
| Audit log | Links each entry to the one before it with SHA-256, so an edited entry shows up |

## How it works

```
request -> Planner -> Critic -> deploy to one ring -> watch health
              ^          |                              |        |
              +- revise -+                           healthy   unhealthy
                                                        |        |
                                                   next ring   roll back -> Diagnostician -> report
```

1. The Planner writes a plan. If the Critic rejects it, the Planner tries again, up to three rounds. After that the run stops for a person.
2. TALOS records each server's starting health and version.
3. It updates one ring of servers and samples their health for a set time.
4. If a check fails, that ring goes back to its last good version.
5. A fixed build is deployed automatically only if the request allows it, the diagnosis is at least medium confidence, and that build exists.

## Run the tests

You need Python 3.12 and [uv](https://docs.astral.sh/uv/). The tests use stand-ins for the servers and the AI model, so no lab or API key is needed.

```bash
uv sync
uv run pytest
uv run talos --help
```

## Run it on a lab

You need Hyper-V, three Windows Server VMs, the .NET SDK and an OpenAI API key. Follow [lab/README.md](lab/README.md) to set up the VMs, then:

```bash
cp .env.example .env          # add your API key and lab login
uv run talos verify-lab
uv run talos run demo/directives/s1.yaml
uv run talos audit verify
```

The dashboard opens at http://127.0.0.1:8765 during a run.

## Status

A working prototype, built for a three-VM Hyper-V lab.

- The offline tests pass and run on every push.
- The lab run was not repeated for this release, and no run logs are published here.
- The audit check finds edited, inserted or reordered entries. It cannot tell if entries were cut from the end of the file.
- It has not been used in production. The lab uses HTTP WinRM on a private network, which is not suitable for a real one.

Designed, directed and tested by James Elliott, built with AI coding tools.

## Use it responsibly

TALOS changes services on Windows machines. Use it only on systems you own or are allowed to manage.

## License

[MIT](LICENSE)

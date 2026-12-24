# Sandbox

A simulated openWB 2.4 with made-up data, for trying the integration without a
real one. It starts its own Mosquitto container, reachable only from this
computer, and removes it at the end. It cannot connect to anything else.

It needs the test environment from `AGENTS.md`, Docker, and the image named in
`broker.py` (`docker pull` it once; the sandbox does not download anything).

```sh
.venv/bin/python -m dev                        # one element of each kind
.venv/bin/python -m dev --user-management      # with a login that may do everything
.venv/bin/python -m dev --role chargepoint-2-access --role support-access   # and few rights
.venv/bin/python -m dev --prefix home/openwb --missing 'consumer/#'   # as behind a bridge
```

Set up the integration in a test Home Assistant on the same computer with the
address `127.0.0.1` and the port that is shown. Elements can be added, renamed and
removed while it runs; enter `help` for the commands.

| File | Content |
|---|---|
| `openwb.py` | The simulated openWB: its topics and its reaction to writes |
| `broker.py` | The container, with a new certificate and new passwords at each start |
| `roles.py` | What the roles of openWB's user management allow |
| `simulator.py` | Connects the two |

Tests use the same simulation, with a fake broker or with the real one.

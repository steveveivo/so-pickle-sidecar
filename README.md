# so-pickle-sidecar

ShareOpen ↔ **Pickle** bridge sidecar (B-tier). Runs on your always-on machine
(the one that hosts Pickle). Relays ShareOpen messages into Pickle's task-slot
and Pickle's replies back into ShareOpen.

- Zero third-party deps (Python stdlib only) — same engine family as
  `pickle-telegram-connector` (supervisor / watcher / 2min pre-spawn / 25s
  safety-net / zero-trust owner-id whitelist / `NoRedirectHandler` anti-SSRF).
- Credentials enter via `install.sh` `getpass` prompt → stored in a **0600 env
  file**, never in the systemd unit, repo, or chat. Outbound-only — no public
  port needed on your side.

## Install
```bash
bash so-pickle-sidecar-install.sh <so_agent_token> [so_base]
#   so_agent_token = the so_live_* token ShareOpen issued for your Pickle agent
#   so_base        = https://shareopen.com  (default; localhost:3021 for dev)
```

See `docs/pickle-shareopen-bridge.md` in the ShareOpen repo for the full design.

# Remote access

See [docs/remote-access.md](../docs/remote-access.md).

Set `TS_HOSTNAME`, `REMOTE_HOST`, `REMOTE_USER`, `REMOTE_HOME`, and `TS_TAILNET` from [env.example](env.example) before using these helpers. Example values are `workstation`, `100.64.0.10`, `operator`, `/home/operator/offline-ai`, and `<your-tailnet>.ts.net`.

Keep the Ubuntu machine powered on and on the tailnet. Unlock the encrypted disk at the workstation after a reboot before connecting.

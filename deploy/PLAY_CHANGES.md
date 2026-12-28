# Public play server

The release runs `play.py` directly. The installer binds the service to
`0.0.0.0:8080`. Local runs default to `127.0.0.1`.

On a public bind, the app suppresses request logs that would include
paths and peer addresses. `GET /api/peer-headers` lists the names of
recognized address headers present in the request. The response is limited
to names from a fixed list. Presence alone cannot establish who set a header.

See the [deployment runbook](README.md) for staging, runtime settings and
measurement.

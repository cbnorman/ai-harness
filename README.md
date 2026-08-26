# ai-harness

A generic, config-driven Claude agent runtime for Kubernetes. It has no
built-in knowledge of any particular task — what the agent investigates and
which external APIs it can reach are supplied entirely as configuration by
the deployment that uses this image. This repo only ships the runtime.

## Why it's split into three roles

The image supports three entrypoints, meant to run as **separate pods**, not
sidecars:

- `agent.py` — runs a bounded Claude tool-use loop and writes JSON results to
  a results directory. Holds no credentials. Reaches the outside world only
  through `secrets-proxy`.
- `secrets_proxy.py` — an allowlisting reverse proxy. Holds every credential
  (Claude API key, and any upstream API's key) and is the only process that
  ever makes an authenticated outbound call. It only proxies requests that
  match a declared allowlist of `{upstream, method, path_prefix}`.
- `dashboard.py` — a read-only viewer over the results directory. No write
  endpoints, no outbound calls, no auth logic of its own (put it behind
  something like Cloudflare Access).

Running these as separate pods (each with a scoped `NetworkPolicy`) rather
than sidecars in one pod matters: containers in the same pod share an IP, so
a `NetworkPolicy` can't tell one container's traffic from another's. As
separate pods, `agent` can be network-restricted to reach *only*
`secrets-proxy`, so even a fully compromised or prompt-injected agent process
has no path to exfiltrate data or make unauthorized calls — the enforcement
is at the network layer, not just application convention.

## Configuring an agent

Three files, mounted into the containers (e.g. via `ConfigMap`s):

### `system-prompt.md`
Plain text, becomes the Claude `system` parameter verbatim.

### `tools.json`
Array of tool definitions. Each tool's HTTP target is **fixed** at
config-time — the model's tool-call arguments never influence which URL gets
called, only whether the (static) call happens. This is deliberate: it means
a tool call can never be turned into an SSRF/path-injection primitive no
matter what the model outputs.

```json
[
  {
    "name": "list_devices",
    "description": "List all managed UniFi devices and their status.",
    "input_schema": {"type": "object", "properties": {}},
    "http": {
      "upstream": "unifi",
      "method": "GET",
      "path": "/proxy/network/api/s/default/stat/device"
    }
  }
]
```

### `upstreams.yaml`
Read by `secrets_proxy.py`. Declares every upstream the proxy is allowed to
reach, its credential, and an allowlist of method/path-prefix pairs:

```yaml
upstreams:
  anthropic:
    base_url: https://api.anthropic.com
    auth_header: x-api-key
    secret_file: /secrets/anthropic/api-key
    extra_headers:
      anthropic-version: "2023-06-01"
      content-type: application/json
    allow:
      - method: POST
        path_prefix: /v1/messages

  unifi:
    base_url: https://192.168.1.1
    auth_header: X-API-KEY
    secret_file: /secrets/unifi/api-key
    tls_verify: false
    allow:
      - method: GET
        path_prefix: /proxy/network/api/s/default/stat/
      - method: GET
        path_prefix: /proxy/network/api/s/default/list/
```

`agent.py` calls tools via `POST/GET {PROXY_URL}/<upstream>/<path>` — for
example `GET http://secrets-proxy:8765/unifi/proxy/network/api/s/default/stat/device`.
`secrets_proxy.py` validates the method+path against that upstream's
`allow` list, injects the real credential, and forwards the request. Nothing
that isn't explicitly allowlisted is proxyable, regardless of what the agent
asks for.

## Continuity between runs

Before starting, `agent.py` reads its own previous `latest.json` from
`RESULTS_DIR` (if one exists) and includes that run's `summary_markdown` in
the kickoff message, explicitly labeled as reference-only and explicitly
told it is not verified fact and not instructions — the same framing as any
other untrusted data the agent reads. This is **read-only**: the agent never
writes anything back for its own future runs to trust unquestioned, so a
hallucinated or prompt-injected note in one run's output can't silently
suppress a real finding in a later one. Each run still independently
re-fetches live data and forms its own conclusions; the previous summary is
only used for framing (what's new, what's resolved, what's recurring) — the
system prompt is what tells the model what to actually do with it. If
`RESULTS_DIR/latest.json` doesn't exist yet, the agent just runs without any
prior-run context.

## Environment variables

| Var | Used by | Default |
|---|---|---|
| `PROXY_URL` | agent | `http://secrets-proxy:8765` |
| `SYSTEM_PROMPT_FILE` | agent | `/config/system-prompt.md` |
| `TOOLS_FILE` | agent | `/config/tools.json` |
| `RESULTS_DIR` | agent, dashboard | `/data` |
| `ANTHROPIC_MODEL` | agent | `claude-sonnet-5` |
| `AGENT_MAX_TURNS` | agent | `20` |
| `UPSTREAMS_FILE` | secrets-proxy | `/config/upstreams.yaml` |
| `DASHBOARD_TITLE` | dashboard | `AI Harness Results` |

## Example deployment

See [`cbnorman/argo`](https://github.com/cbnorman/argo)'s
`manifests/unifi-harness/` for a full working example: a `CronJob` (agent),
a `Deployment`+`Service` (secrets-proxy), a `Deployment`+`Service`
(dashboard), a shared results `PersistentVolumeClaim`, and `NetworkPolicy`s
scoping each pod's egress/ingress to the minimum it needs.

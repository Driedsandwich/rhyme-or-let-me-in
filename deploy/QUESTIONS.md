# Questions for deployment day

Run these checks only after the account, credit and authorization are in
place. The first-hour checks use one Sprite. A second is optional for the
private network test. Count all existing Sprites, including stopped ones,
before creating anything. **[Credit]** marks runtime, requests and retained
storage that can draw on the welcome credit.

## Resource floor and observed performance

**Not documented / measure after deployment.** The smallest accepted
CPU, RAM and durable disk settings and the smallest caps that serve this
app are open. Start with the README's 1 vCPU / 1 GiB trial and query what
Fly accepted. The flags describe resource caps, and the documented
defaults and maxima do not establish a minimum.
[Create flags](https://docs.fly.io/flyctl/cmd/fly_sprites_create) · [Limits](https://docs.fly.io/sprites/sprites-2/overview#limits)

```sh
fly sprites config -o "$ORG" "$SPRITE"
fly sprites services status -o "$ORG" "$SPRITE" http
```

**[Credit]** Run the README's one-command measurement. If registration,
app startup and the 20-client sample pass, keep the accepted caps. If
creation rejects the caps, follow the README's documented-size fallback.
If the target accepts the caps but shows application errors, first check
the service state and read the HTTP error counts. A 503 from SQLite or
a failed transport is not by itself evidence of insufficient CPU or RAM.
Prefer the size that passes under the same workload within the credit.

## Checkpoint and restore from inside

Fly says to run `sprite-env checkpoints create --comment` “from a shell
or a service” and documents a 409 through the HTTP exec API. It documents
external SSH and flyctl restore commands. **Not documented / measure after
deployment.** A native, in-guest restore command for Sprites 2 and its
behavior on this image are open. The Sprites 1 documentation is versioned
separately.
[Sprites 2 checkpoints](https://docs.fly.io/sprites/concepts/checkpoints#restore-a-sprite) · [Sprites 1 checkpoints](https://docs.fly.io/sprites/sprites-1/concepts/checkpoints)

**[Human]** Approve a destructive test on the disposable demo before sharing
its address. Close public access and stop the game service to quiesce writes.
**[Script] [Credit]** Open the README console. Work inside that console
for creation. Capture the checkpoint ID, change a disposable file, and
leave the console before the external comparison.

```sh
printf '%s\n' before > "$HOME/rhyme/checkpoint-probe"
sprite-env checkpoints create --comment "inside checkpoint probe"
# After the command succeeds and prints the ID:
printf '%s\n' after > "$HOME/rhyme/checkpoint-probe"
```

Search the image's documented agent notes before trying a native restore.
The connectors guide locates the notes at `/.fly/AGENTS.md`. If the installed
image documents a native restore, run its exact documented invocation with the
recorded checkpoint ID. An in-guest caller that already has **authorized**
SSH control-plane access can separately test the documented control-plane
restore from within the shell. Use the recorded ID and immediate human
approval. Use the laptop fallback if no such SSH access has been approved.
[Agent notes](https://docs.fly.io/sprites/sprites-2/connectors) · [SSH control plane](https://docs.fly.io/sprites/sprites-2/ssh#the-two-ssh-addresses)

```sh
# Inside the Sprite, only with existing control-plane SSH authorization:
ssh "$ORG@sprites.dev" restore "$SPRITE" "$CHECKPOINT"

# Laptop fallback, with a human confirming the restore:
fly sprites restore -o "$ORG" -s "$SPRITE" "$CHECKPOINT"
```

For either path, set `ORG`, `SPRITE` and `CHECKPOINT` in the shell that
runs it. Re-enter the Sprite after restore and run
`test "$(cat "$HOME/rhyme/checkpoint-probe")" = before`. Then remove the
probe file, check the service state and restart the service when appropriate.
If creation returns 409 via exec, repeat once in a console. If the native
operation is absent, the SSH operation is denied, or the file stays at
`after`, record that outcome and use the outside restore after verifying
the checkpoint ID. If restore succeeds, record which path succeeded and
which state was restored. A checkpoint rewinds the SQLite file.
[Restore syntax and confirmation](https://docs.fly.io/sprites/concepts/checkpoints#restore-a-sprite)

## Managed OpenRouter without a card

Fly's OpenRouter instructions say “Where managed access is enabled” and
“buy prepaid credits before making requests.” Managed access varies by
organization. **Not documented / measure after deployment.** The documents
do not establish that a cardless welcome-credit organization will see
the managed option or that any promotion would cover paid inference.
The $1 Sprites welcome credit is insufficient evidence of an OpenRouter balance.
[OpenRouter setup](https://fly.io/sprites/ecosystem/#openrouter) · [Sprites welcome credit](https://fly.io/sprites/)

**[Script] [Credit]** In the Sprite console, use the documented connector
keyword lookup, keeping its output in the operator's terminal.

```sh
sprite-env connectors find openrouter
```

Fly shows `sprite-env connectors find github` and says it can search “by
keyword, hostname or URL.” **[Human]** Inspect the organization's Sprites
→ Connectors → Add connector → OpenRouter screen. If the managed option is
missing, asks for prepaid credit, a card or payment, stop and record the
reason. If a managed connection is already funded or the organization
explicitly shows a no-payment balance for a request, approve access for
this Sprite only and save the policy. Run the authorized connector's own
**API Usage** example inside the Sprite for a single minimal inference.
Use the dashboard's current example and offered model. Record the HTTP
status, whether it returned a completion, and the balance change. Do not
include credentials, connector URLs, or model output in the measurement
report. A lookup that says `connected` establishes connector access.
A restriction calls for reviewing the policy. A balance/payment error or
missing option leaves inference out of this cardless run. A successful
completion with the audited balance answers the question for that organization.
[Connector discovery](https://docs.fly.io/sprites/sprites-2/connectors#find-a-connector) · [OpenRouter API Usage example](https://fly.io/sprites/ecosystem/)

## Sprite-to-Sprite names and permissions

Fly documents default denial, label-based grants, and the HTTP address
`http://SERVICE--SPRITE.sprite.internal/`. **Not documented / measure after
deployment.** Check the observed failure mode without a grant and the
latency and result of an allowed call from this specific organization.
[Internal network](https://docs.fly.io/sprites/sprites-2/internal-network)

**[Human]** Approve one optional caller Sprite only if another slot is free,
the labels below are unique to these participants, and the credit suffices.
Keep the receiver's URL private. **[Script] [Credit]** Create the caller
on the same organization, using the accepted caps from the first Sprite.
Here the example assumes the 1 / 1 trial passed. The primary Sprite must have
the `rhyme-target` label from the README. Run the same caller probe before
the grant, after the grant, and after removal. Use a laptop shell for the
following blocks.

```sh
CALLER=rhyme-caller
fly sprites config update -o "$ORG" "$SPRITE" --url-auth sprite
fly sprites create -o "$ORG" "$CALLER" --max-cpus 1 --max-ram-gb 1 \
  --label rhyme-caller --skip-console

probe() {
    fly sprites exec -o "$ORG" -s "$CALLER" -- \
      curl --max-time 15 -fsS -w '\nHTTP %{http_code} in %{time_total}s\n' \
      "http://http--$SPRITE.sprite.internal/api/horse"
}
probe
```

The first outcome should be a denial or no route. If it works, inspect
existing grants and label matches before continuing.

```sh
fly sprites grants create -o "$ORG" rhyme-caller-to-http --service http \
  --source-label rhyme-caller --target-label rhyme-target
probe
```

An allowed probe should return HTTP 200 and game JSON. If it fails, check
the grant's exact service and labels, and verify that the receiver has a
registered, running HTTP service on its declared port. **[Human
confirmation] [Script]** Remove the test grant, probe for denial, then
delete the disposable caller. The grants guide says delete asks for
confirmation by default.

```sh
fly sprites grants delete -o "$ORG" rhyme-caller-to-http --service http
probe
fly sprites destroy -o "$ORG" "$CALLER"
```

Fly's examples use `--label` at creation, `--source-label` and
`--target-label` on a named service grant, and `--service` on grant deletion.
[Grant examples](https://docs.fly.io/sprites/sprites-2/internal-network#manage-grants) · [Remote exec](https://docs.fly.io/sprites/quickstart)

## Client-address headers

**Not documented / measure after deployment.** The Sprites service docs
list platform identity headers. They do not specify which client-address
header arrives on this public route or any guarantee that its value is
authenticated. Observe the names from the app boundary after publication.
**[Script] [Credit]** Read the constrained response from a client outside
Fly. Use the exact URL printed by flyctl. The same observation is included
in `measure.json` at `peer_headers.names`.
[Documented service identity headers](https://docs.fly.io/sprites/concepts/services#things-to-know-about-public-urls)

```sh
curl -fsS "${URL%/}/api/peer-headers"
```

A present name establishes only presence. Leave it as diagnostic data
unless Fly documents its trust and rewrite semantics. An empty list means
none of the chosen candidates were present on that path. A 404 from the
unpatched app is unavailable. Where authorized, repeat on the documented
long service URL to compare the two paths. Record names only.

## Sleep state and cost

Fly says a sleeping Sprite “costs only its stored data.” Cold storage
covers checkpoints and saved suspend images at $0.000027 per GiB-hour, and
storage writes/listings are $0.005 per 1,000 requests. CPU, memory and hot
storage apply while awake. **Not documented / measure after deployment.**
The stored GiB, realized idle cost, and behavior when this cardless
organization exhausts or loses its welcome credit require account-specific
verification. Avoid consuming the last of the credit just to test exhaustion.
[Sprites pricing](https://docs.fly.io/sprites/sprites-2/overview#pricing) · [Sleep lifecycle](https://docs.fly.io/sprites/concepts/lifecycle)

**[Script] [Credit while data is retained]** Record the quiet test window
and whether Fly reports `suspended`, `warm` or `cold`. Close console
sessions, external tabs and monitors. To corroborate the first measurement,
run `fly sprites info` from another local shell during the last 10 seconds
of the script's 45-second quiet period, as in Fly's sleep-check example.
If it reports `running`, the first response is simply the first after the
wait. Repeat with a quiet URL if a wake sample is needed.

```sh
fly sprites info -o "$ORG" "$SPRITE"
fly billing usage -o "$ORG" --sprite "$SPRITE" --from "$UTC_FROM" --to "$UTC_TO" --json
fly billing credits -o "$ORG"
```

Set `UTC_FROM` and `UTC_TO` to dates in YYYY-MM-DD around the observation.
Fly documents “Today’s usage is what Fly.io’s billing system had up to a
few hours ago.” Compare a quiet window and an active window using available
billing detail and record the retrieval time. If the data is rounded or
combined by day, record the measured idle cost as inconclusive and estimate
cold cost using stored GiB × idle hours × the documented rate. If idle CPU
or hot storage remains visible, check for traffic, active shells, leases
and billing-window overlap. If credit is too low or nearing expiry, close
and stop the service, or delete after approval to end retained-storage costs.
[Billing usage flags](https://docs.fly.io/flyctl/cmd/fly_billing_usage) · [Credit balance](https://docs.fly.io/flyctl/cmd/fly_billing_credits)

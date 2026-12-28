# Deploy Rhyme or Let Me In on Sprites 2

Use this runbook once a human can sign in. Start with one Sprite and keep the
organization at three Sprites or fewer, including stopped ones. Fly advertises
“$1 welcome credit” that “lasts 7 days.” The monthly $5 allowance requires a
card. Check the actual credit and expiry before creating the Sprite. If a
screen requires a card, payment, or a paid plan, stop there. Hack-mas points to
Fly's Free plan and lists a connector requirement for entries. This server
deployment is independent of any entry.
[Sprites FAQ](https://fly.io/sprites/) · [Free limits](https://docs.fly.io/sprites/sprites-2/overview#limits) · [Hack-mas](https://fly.io/hackmas/)

**[Human]** means a person signs in, approves exposure, or confirms an
irreversible operation. **[Script]** means a command can run using that
authorization. **[Credit]** means the step starts, wakes, uses, exposes, or
retains metered resources that can draw down the $1. The default service restart
policy keeps the app supervised. Leave Sprite sleep enabled for the first test.

## 0–10 min · Tools, login and budget

**[Script]** On Linux or macOS, install or update flyctl with Fly's installer.
Use the PATH setup printed by the installer and check the version. Use v0.5.39
or later for the file-transfer path in this runbook. The local staging commands
use a POSIX shell, Git and tar. Run from the repo root. The Sprite needs Python
3.11 or later with SQLite.

```sh
curl -L https://fly.io/install.sh | sh
fly version
```

Fly shows “`curl -L https://fly.io/install.sh | sh`” and says “Check with
`fly version`.” Its upload guide specifies “v0.5.39 or later” for larger files.
[Install flyctl](https://docs.fly.io/flyctl/install#linux) · [Quickstart](https://docs.fly.io/sprites/quickstart)

**[Human]** Complete the browser sign-in and any account consent. Use the slug
of the organization with the welcome credit. New Sprites organizations start on
Sprites 2. If this is an existing Sprites 1 organization, an admin can use
**Turn on Sprites 2** in Settings after reviewing its effect on new Sprites.
Keep the card field empty and decline payment.
[Fly login](https://docs.fly.io/flyctl/cmd/fly_auth_login) · [Get access](https://docs.fly.io/sprites/sprites-2/overview#get-access)

```sh
fly auth login
```

**[Script]** Read the remaining credit, expiry and Sprite count.

```sh
ORG=your-org-slug
SPRITE=rhyme-play
fly billing credits -o "$ORG"
fly sprites list -o "$ORG"
```

Fly says “what is left and when it expires” and shows `fly billing credits -o my-org`.
The quickstart shows `fly sprites list -o my-org` after logging in.
Use a free name and stop if the credit is unavailable or the organization
already has three Sprites.
[Credit reference](https://docs.fly.io/flyctl/cmd/fly_billing_credits) · [Quickstart](https://docs.fly.io/sprites/quickstart)

## 10–20 min · Create one small Sprite

**[Script] [Credit]** Try a 1 vCPU / 1 GiB cap with the default durable disk.
Smallest accepted CPU, RAM and durable disk combination — **Not documented /
measure after deployment.** The documented default is 8 CPUs, 8 GB RAM and
100 GB disk. The following resource values are a trial. The flags are
documented. Storage pricing meters data retained, and memory up to 16 GB is
metered by use.

```sh
fly sprites create -o "$ORG" "$SPRITE" --max-cpus 1 --max-ram-gb 1 \
  --label rhyme-target --skip-console
fly sprites config -o "$ORG" "$SPRITE"
```

Fly describes “Number of vCPUs the sprite can use,” “Memory the sprite can
use,” `--label` and `--skip-console`. The lifecycle example uses
`--max-cpus 2 --max-ram-gb 4`. If the smaller request is rejected for size,
list again to confirm the name does not exist, then retry the **same name**
with that documented 2 / 4 combination. If the Sprite exists, inspect it
before rerunning any creation command.
[Create flags](https://docs.fly.io/flyctl/cmd/fly_sprites_create) · [Lifecycle](https://docs.fly.io/sprites/concepts/lifecycle#create-sleep-and-wake-a-sprite) · [Defaults and rates](https://docs.fly.io/sprites/sprites-2/overview#limits) · [Show config](https://docs.fly.io/sprites/concepts/services#check-the-settings)

## 20–35 min · Stage, upload and register

**[Script] [Credit for upload]** Pick a Git commit and stage its tracked runtime
files and installer. The staged app already includes the public bind and
peer-header diagnostic. Run this block in your local shell.

```sh
RELEASE=$(git rev-parse --verify 'HEAD^{commit}')
printf 'Release: %s\n' "$RELEASE"
(
    set -eu
    stage=$(mktemp -d)
    trap 'rm -rf -- "$stage"' 0
    mkdir -p "$stage/app"
    git archive "$RELEASE" play.py mari static data deploy/install.sh > "$stage/source.tar"
    tar -xf "$stage/source.tar" -C "$stage/app"
    tar -czf "$stage/release.tgz" -C "$stage/app" .
    fly sprites file push -o "$ORG" -s "$SPRITE" "$stage/release.tgz" "/tmp/rhyme-$RELEASE.tgz"
)
```

**[Script] [Credit]** Open a console, then run the second block inside it.
Use the same release ID printed above. If the root-owned upload cannot be read
by the console user, use `sudo chmod 0644 "/tmp/rhyme-$RELEASE.tgz"` inside
the Sprite after verifying the exact path and the contents of the reviewed
upload. The staging directory is renamed into place only after extraction.

Export the runtime settings in the Sprite console before running the installer.
Set `MARI_PUBLIC_ORIGIN` to the public URL's scheme and host with no path or
trailing slash. If you publish at two addresses, set it to a comma-separated
list such as `MARI_PUBLIC_ORIGIN=https://mari.example,https://play.example`.
Browser POSTs carrying an `Origin` must match one of those addresses.
When a Sprite connector is available, export `MARI_GATEWAY` with its
`http://sprite.internal/v1/gateway/…` base and `MARI_MODEL` with the model
name. Set `MARI_REASONING` to `none` for a model that otherwise thinks past the
nine-second limit. The app starts with the songbook when either setting is absent. The
connector supplies the model credential. The installer saves the non-secret
settings as JSON in `$HOME/rhyme/state/mari.env` with mode 600 and passes them to
the registered command. Later installs reuse that file. Exported settings take
precedence over the saved values.

| Environment variable | Default | Limit |
| --- | ---: | --- |
| `MARI_MAX_CONNECTIONS` | 32 | Open app connections at once |
| `MARI_POSTS_PER_MINUTE` | 240 | State-changing POSTs in a rolling minute across the app |
| `MARI_DAILY_VISITS` | 3,000 | New visits per UTC day, saved in SQLite |
| `MARI_DAILY_CALLS` | 300 | Model calls per UTC day, saved in SQLite and including retries |
| `MARI_HOUSE_COOLDOWN_SECONDS` | 600 | Seconds between starts at the same house |
| `MARI_DAILY_HOUSE_VISITS` | 40 | Night visits started per UTC day, saved in SQLite |

A finished visit keeps its songbook verses, result, awards and counts. Visitor
lines and model-written verses are erased when the visit ends. The server
expires visits idle for more than ten minutes at startup and checks every
minute while running. For local replay recording, run
`python3 play.py --keep-words` on the default loopback bind.

```sh
fly sprites console -o "$ORG" -s "$SPRITE"
```

```sh
RELEASE=paste-the-commit-id-here
(
    set -eu
    releases="$HOME/rhyme/releases"
    mkdir -p "$releases"
    if [ ! -d "$releases/$RELEASE" ]; then
        incoming=$(mktemp -d "$releases/.incoming.XXXXXX")
        trap 'rm -rf -- "$incoming"' 0
        tar -xzf "/tmp/rhyme-$RELEASE.tgz" -C "$incoming"
        mv -T "$incoming" "$releases/$RELEASE"
    fi
    sh "$releases/$RELEASE/deploy/install.sh"
)
```

After successful registration, remove the temporary upload. Fly says
flyctl copies belong to root, and the base image supports sudo. Then exit the
console to release its idle hold.

```sh
sudo rm -f -- "/tmp/rhyme-$RELEASE.tgz"
exit
```

Fly shows `fly sprites file push -o my-org -s dev ./app.tar /tmp/app.tar`
and `fly sprites console -o my-org -s dev`. It describes the in-guest
registration as doing “the same.” The repo installer registers one endpoint
named `http` with `--port 8080 --protocol http --restart always` and
passes the Python command after `--`. Fly says “A service of the same name
is replaced.” The service uses the same durable
`$HOME/rhyme/state/visits.sqlite3` on each release. Fly documents HTTP and
`always` as the service defaults.
[Quickstart](https://docs.fly.io/sprites/quickstart) · [Service flags and defaults](https://docs.fly.io/sprites/concepts/services#service-options) · [Replacement behavior](https://docs.fly.io/flyctl/cmd/fly_sprites_services_register) · [Disks](https://docs.fly.io/sprites)

## 35–55 min · Publish, verify and measure

**[Human]** Approve unauthenticated access to the game and a synthetic visit.
Public callers can read and add game state through its API. Use a disposable
demo database and close any active browser and terminal sessions before the
idle test.

**[Script] [Credit for public traffic and measurement]** Get the exact short
URL from Fly and make it public. The short URL and the long URL for `http`
both open. Check that the service has the expected command and endpoint.
Open the configured origin in a signed-out browser, then close the tab.
The curl checks cover liveness and the horse and brain summary.

```sh
URL=$(fly sprites url -o "$ORG" "$SPRITE")
fly sprites services status -o "$ORG" "$SPRITE" http
fly sprites config update -o "$ORG" "$SPRITE" --url-auth public
curl -fsS "${URL%/}/healthz"
curl -fsS "${URL%/}/api/horse"
```

Fly says `url` “prints it” and the status command shows the service's
“runtime state.” Its public setting uses `--url-auth public`.
[Service URLs](https://docs.fly.io/sprites/concepts/services) · [Service status](https://docs.fly.io/flyctl/cmd/fly_sprites_services_status) · [Public URL](https://docs.fly.io/sprites/quickstart#put-a-web-page-online)

**[Script] [Credit]** In one local command, collect all five results. The
supplied restart command performs a graceful cold stop and explicitly
starts the Sprite again. A cold stop discards process memory. The next
public read checks the SQLite ornament. Treat a failed restart or
subsequent read as a failed or inconclusive check.

```sh
python3 deploy/measure.py "$URL" --restart-command \
  sh -c 'fly sprites stop -o "$1" "$2" --cold && fly sprites start -o "$1" "$2"' \
  sh "$ORG" "$SPRITE" > measure.json
```

The JSON goes to stdout and the short table to stderr. Use `--dry-run`
before `--restart-command` for a preview with zero requests. The initial
read primes the service. Fly documents “30 seconds by default” (0.5 min);
the default wait is 45 seconds (0.75 min), including a 15-second margin, with
no script traffic in the interval. The first subsequent request includes
connection setup and runs once. The baseline and wake probes use a 105-second
socket timeout, allowing for Fly’s documented 100 seconds to the first byte.
Other probes use 15 seconds. A quiet public URL is required to attribute
the first response to sleep. Close other browser tabs and stop automated probes
during the wait. Record the wait and the first-response time with the results.
Warm timings use 30 sequential reads, their median and nearest-rank p95
for successful responses. The load test sends one read per client from 20
clients concurrently. The persistence probe adds one visit and lets it in to
pin one ornament. There are at most 63 app HTTP attempts with the restart
command. Exit 0 means all five checks completed and the ornament survived.
Any error or omitted check yields exit 1 and a report. For the restart command,
Fly documents “releases the runtime but keeps the filesystem” and that the
next request can wake the Sprite.
[Sleep, wake and stop](https://docs.fly.io/sprites/concepts/lifecycle) · [URL request limits](https://docs.fly.io/sprites/sprites-2/overview#limits)

## Put a house on Mari’s list

On the house’s own Sprite, run `python3 house.py --name 'The Kettle' --port 8080 --host 0.0.0.0`
as its HTTP service. Stage `house.py`, `play.py`, `mari` and `data` for that service.
The house reads the same `MARI_GATEWAY`, `MARI_MODEL` and `MARI_REASONING` settings as the game.
Without a working gateway, or after `MARI_DAILY_CALLS` model calls in a UTC day, the house
answers from its written excuses. It keeps that count in `--db` (default `house.sqlite3`).

Put this roster in the game’s `data/houses.json` and restart the game to load the list.

```json
[
  {"id":"kettle","name":"The Kettle","base_url":"https://your-house.example","intro":"The kettle keeps a light on."}
]
```

For a local trial, leave off `--host` and use `http://127.0.0.1:8080` in the roster.
The game’s `/llms.txt` describes the door contract. Night visit replies are saved
in SQLite and can be read from the game page. One night visit runs at a time.

## 55–60 min · Decide whether to keep it open

**[Human]** Record the result and approve keeping it exposed, closing it,
or deletion. **[Script]** Run the appropriate commands below. Recheck
`fly billing credits -o "$ORG"` when deciding. Billing updates can lag.
[Billing usage](https://docs.fly.io/flyctl/cmd/fly_billing_usage)

## Change release or roll back

**[Human]** Schedule a pause in public writes if a filesystem checkpoint will
be used. Approve any restore that would rewind the database.

**[Script] [Credit]** Before a risky update, make the URL private as shown
below, then checkpoint. Record the returned ID. Repeat the stage, upload and
install steps with the new commit ID. Keep the prior release directory for
code rollback. Validate the expected command and endpoint with
`fly sprites services status -o "$ORG" "$SPRITE" http` and repeat the
external check after reopening access.

```sh
fly sprites checkpoint create -o "$ORG" -s "$SPRITE" --comment "before release update"
fly sprites services restart -o "$ORG" "$SPRITE" http
```

Run the restart line **after** installing the replacement. For a code-only
rollback, open a console and run
`sh "$HOME/rhyme/releases/$PREVIOUS/deploy/install.sh"` with `PREVIOUS` set
inside the Sprite to the known-good commit, exit, and run the restart line
again. The shared database and `mari.env` stay in the state directory.
Re-export the settings when rolling back to an installer that predates
`mari.env`. If the application has changed its SQLite schema incompatibly,
use a tested compatible release or a checkpoint restore with explicit
approval of the data rewind.

**[Human confirmation] [Script] [Credit]** For a full rollback, set
`CHECKPOINT` locally to the recorded ID and confirm the restore in flyctl.
It replaces files and services, including the database. Restoring an earlier
database also restores the AI call count for that UTC day and any text erased
since the checkpoint. On startup the game expires idle visits and erases their
text. Verify the restored service and check URL access before reopening.

```sh
fly sprites restore -o "$ORG" -s "$SPRITE" "$CHECKPOINT"
fly sprites services status -o "$ORG" "$SPRITE" http
fly sprites config -o "$ORG" "$SPRITE"
```

Fly shows `checkpoint create` with `--comment` and `fly sprites restore`
with a checkpoint ID. It says “Anything written since the checkpoint is gone.”
The services guide lists `fly sprites services restart`.
[Checkpoint and restore](https://docs.fly.io/sprites/concepts/checkpoints#restore-a-sprite) · [Service options](https://docs.fly.io/sprites/concepts/services#service-options)

## Close, stop, or delete

**[Script] [Credit while resources are retained]** Close public access, stop
the service, then cold-stop the Sprite. Leaving it parked still incurs cold
storage billing. To resume, use the documented `fly sprites services start
-o "$ORG" "$SPRITE" http`, then follow the publish step if public access is
approved again. A control command from an authorized operator can wake the
Sprite.

```sh
fly sprites config update -o "$ORG" "$SPRITE" --url-auth sprite
fly sprites services stop -o "$ORG" "$SPRITE" http
fly sprites stop -o "$ORG" "$SPRITE" --cold
```

Fly's app-closing example uses `--url-auth sprite`. It documents the
`services stop` and `services start` commands beside the service options.
[Private access](https://docs.fly.io/sprites/concepts/services#switch-services-between-public-and-private) · [Services](https://docs.fly.io/sprites/concepts/services#service-options) · [Cold stop](https://docs.fly.io/sprites/concepts/lifecycle#stop-and-start-a-sprite-yourself) · [Storage pricing](https://docs.fly.io/sprites/sprites-2/overview#pricing)

**[Human confirmation] [Script]** Delete once the data can be discarded.
Confirm the named Sprite in flyctl and list again to verify. Fly says
“Deleting a Sprite is permanent.” The command asks for confirmation.

```sh
fly sprites destroy -o "$ORG" "$SPRITE"
fly sprites list -o "$ORG"
```

[Quickstart cleanup](https://docs.fly.io/sprites/quickstart#delete-it)

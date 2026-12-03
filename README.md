# cytario-cli

CLI for working with [Cytario](https://github.com/cytario) storage connections
as the signed-in user — designed for AI agents and analysts who need to work
with connection data using the workstation's standard AWS tooling.

## What it does

- **`cytario auth login --host <url>`** — browser sign-in (OAuth 2.0
  Authorization Code + PKCE against the deployment's identity service; a
  loopback redirect receives the result). The refresh grant is stored
  user-private (`~/.config/cytario/cli`, `0600`).
- **`cytario connections list [--json]`** — the connections visible to you,
  with the storage role and access level your grant resolves to.
- **`cytario connections setup [--all | <name>]`** — writes one AWS CLI profile
  per connection into `~/.aws/config` (`[profile cytario-<org>-<name>]`) with
  `web_identity_token_file`, so `aws` / boto3 / pandas perform
  `AssumeRoleWithWebIdentity` themselves — with exactly your grant's
  authorization, never wider. RustFS-backed connections additionally get
  `endpoint_url` (federation and data calls both go to the provider's own
  S3-compatible endpoint) and a placeholder `role_arn` — RustFS has no role
  ARNs; the entitlement is your Cytario grant, mapped from the OIDC token.
  Public (credential-less) connections are skipped — no profile can express
  anonymous reads; `rclone setup` covers them. Connections are listed
  across all your organizations; the org qualifier in the profile name keeps
  same-named connections from different orgs distinct (single-org setups
  are unaffected). With `--aws-config-file <path>` the profiles (and the
  token files, under `<dir>/cytario/`) go to a file of your choosing — for
  runs where `~/.aws` is not writable (see Sandboxed environments).
- **`cytario rclone setup [--all | <name>]`** — writes one rclone remote per
  connection (`[cytario-<org>-<name>]`, `env_auth = true` + `profile`, no
  credentials stored) into the rclone config, refreshing the AWS profile it
  federates through, and prints a ready-to-run mount command for your OS —
  so the bucket can be mounted locally with `rclone mount`/`nfsmount` and
  browsed as a local folder (Linux/macOS) or drive letter (Windows, needs
  WinFsp). A public (credential-less) connection gets an anonymous remote
  instead (blank credentials, rclone's documented public-bucket shape):
  listing and copying work, uploading is impossible — matching the
  read-only grant.
- **`cytario auth status [--json]`** — the signed-in host, user (Keycloak
  `sub`, email, name), and token state; `--json` emits it machine-readable
  (agents need the `sub` to address per-user files such as
  `settings.<sub>.json` view presets).
- **`cytario image describe s3://<bucket>/<key>`** — an image's metadata and
  per-channel contrast limits as JSON, computed by the web app's real viewer
  code: opens the `/agent/describe` route in the browser under your signed-in
  session and receives the result on a loopback redirect. Requires a
  cytario-web deployment that ships the route.
- **`cytario auth token` / `cytario auth refresh`** — a fresh ID token on
  stdout, and a rewrite of all managed token files. Tokens are short-lived
  (300 s in the shipped deployments), so `auth refresh` is what keeps the AWS
  token files ahead of expiry; a cached token is reused until it is close to
  expiry and concurrent invocations share one refresh rather than racing the
  single-use grant.
- **`cytario connections env <name>`** — prints `export AWS_ROLE_ARN=…`,
  `AWS_WEB_IDENTITY_TOKEN_FILE=…`, `AWS_ROLE_SESSION_NAME=…` (plus
  `AWS_ENDPOINT_URL` for S3-compatible providers) for one connection, after
  writing its token file. `eval "$(cytario connections env <name>)"` gives
  boto3, the AWS CLI v2, and DuckDB's credential chain everything they need
  with no AWS profile — the environment-variable route when `~/.aws` is not
  readable or writable.

### Sandboxed environments (read-only `~/.aws` or `~/.config`)

Command sandboxes and restricted containers often deny writes to `~/.config`
and `~/.aws`. The CLI runs there without weakening the sandbox:

```bash
export CYTARIO_STATE_DIR="$TMPDIR/cytario"   # reads the existing session from
                                              # ~/.config/cytario/cli; writes
                                              # refreshed state and token files
                                              # ($TMPDIR/cytario/tokens/) there
cytario connections setup --all --aws-config-file "$CYTARIO_STATE_DIR/aws/config"
export AWS_CONFIG_FILE="$CYTARIO_STATE_DIR/aws/config"
export AWS_SHARED_CREDENTIALS_FILE="$CYTARIO_STATE_DIR/aws/credentials"  # may stay empty

# or, with no profile at all:
eval "$(cytario connections env my-connection)"
```

A permission-denied on any CLI-owned path exits with one actionable line
(`cannot write … (sandboxed?)`) naming the override to set, never a
traceback. Under a `CYTARIO_STATE_DIR` redirect the rotated refresh grant is
also written back to `~/.config/cytario/cli` whenever that is writable, so
the sandbox run never invalidates the user's normal sign-in.

Agents: see the packaged skill file ([`src/cytario_cli/skills/cytario-cli.md`](src/cytario_cli/skills/cytario-cli.md))
for the tool-neutral agent workflow shipped with this repo — what Cytario is,
how its data (annotations, view settings, results, job configs) is laid
out in your buckets, and the CLI workflow on top.

## Installing the skill

The skill file ships inside the PyPI package and is installed for your AI
tooling with one command (no network fetch — the copy always matches the
installed CLI version):

```bash
cytario skill install
```

The command probes the config directories of common AI tools (Claude Code,
OpenCode, Cursor, Codex CLI) and writes the skill where each tool discovers
it: `<skills>/cytario-cli/SKILL.md` for Claude Code, OpenCode, and Codex CLI
(per-skill directory convention), a flat rule file for Cursor. Re-running it
after a CLI update refreshes stale copies (a locally modified copy is never
overwritten without `--force`). Useful variations:

```bash
cytario skill list --json   # what is detected, and the install state
cytario skill install --tool claude-code
cytario skill install --path ~/.my-agent/skills
```

For tools without a skills mechanism, paste the file's contents into your
agent's system prompt or project instructions — the file is self-contained
(`cytario skill install --path <dir>` writes it anywhere).

## Install

```bash
uv tool install cytario-cli   # or: pip install cytario-cli
```

Python ≥ 3.10. The CLI is a public OIDC client — no secrets are shipped or
stored beyond your own refresh grant.

## Usage

```bash
cytario auth login --host https://app.cytario.com
cytario connections list
cytario connections setup --all
cytario rclone setup --all
cytario image describe s3://mybucket/prefix/slide.ome.tif
aws s3 ls --profile cytario-<org>-<slug>
# mount a connection locally (command printed by `cytario rclone setup`):
rclone mount cytario-<org>-<slug>:<bucket> ~/mnt/<org>-<slug> --vfs-cache-mode writes --daemon
```

Host resolution order: `--host`, then `CYTARIO_HOST`, then the last
signed-in host. The host is the **cytario web app** (e.g.
`https://app.cytario.com`) — not the identity host (`https://auth.cytario.com`);
the CLI derives the identity endpoints from it automatically.

## Security model

- Your authorization is exactly your Cytario grant on each connection
  (`read-only` / `annotate` / `read-write` / `admin`); bucket sharing stays
  confined to the web app.
- No long-lived AWS keys are written; the AWS CLI federates per operation
  from the token file, and the CLI refreshes tokens before expiry.
- Revocation: revoking the CLI session in the identity service (or removing
  your group membership) ends the CLI's access within one token lifetime.

## Development

```bash
uv sync
uv run ruff format --check && uv run ruff check
uv run pytest
```

Releases are cut by [python-semantic-release](https://python-semantic-release.readthedocs.io/)
on Conventional Commits and published to PyPI via trusted publishing.

## License

MIT — see [LICENSE](LICENSE).

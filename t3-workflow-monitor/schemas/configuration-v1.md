# Private configuration v1

`cli.py` owns writes. `ConfigurationStore.load()` and the monitor are read-only.
The server loads a fixed generation after Landlock and before database opens or
HTTP threads. Only an absent default pointer allows the bundled Firstpick
fallback. Loading an existing configuration from an explicitly selected missing pointer, or any corrupt existing state, fails closed. Draft `validate --pack`, `--pin` or `--settings` may target a missing pointer to check a proposed first setup without writing it; `configure` may create that destination.

For pointer `/private/config.json`, the store is `/private/config.json.d/`.
All writers sharing `/private/` contend on `.t3-workflow.lock` using nonblocking
exclusive POSIX `flock`. Linux is the tested writer platform. The lock import is
lazy so portable validation/export do not require `fcntl`. No live server is
supported without Linux Landlock ABI 3 or newer.

The pointer is UTF-8 JSON, at most 1 KiB:

```json
{"schemaVersion":1,"generation":"64-lowercase-hex-sha256"}
```

Each `generations/DIGEST` is normalized UTF-8 JSON, at most 4 MiB:

```json
{
  "schemaVersion": 1,
  "previous": null,
  "registry": {"firstpick@1.0.0": "snapshot-sha256"},
  "effective": {
    "enabled": ["snapshot-sha256"],
    "activeVersions": {"firstpick": "1.0.0"},
    "selectedSource": "t3-local",
    "sources": {"t3-local": {"bindings": {}}},
    "projects": []
  },
  "instructions": "instruction-sha256"
}
```

The hashes above are placeholders. Actual digests are SHA-256 hex of the complete
file bytes. `snapshots/DIGEST` contains canonical pack JSON, at most 1 MiB;
`instructions/DIGEST` contains deterministic UTF-8 reporting Markdown, at most
4 MiB. Hash checks apply even to pre-existing content-addressed files. Snapshot
bytes must equal the canonical validated definition, and its pack ID/version
must equal the registry key. Unknown fields, duplicate keys, non-finite JSON and
unsupported schemas are rejected. Files must be regular; final-component
symlinks are rejected where the platform supplies `O_NOFOLLOW`.

The registry holds up to 4096 activated pack/version identities, including every
disabled or rolled-back version. Load verifies every registry snapshot and the
immediate previous generation's full content. The current registry must retain
all previous entries unchanged. Snapshots may have the same definition bytes
only when their embedded identity matches. No writer removes immutable files or
registry entries. First activation writes a complete bundled baseline as its
previous generation, so rollback works from the first custom activation.

Effective configuration permits at most 16 enabled versions and one active
version per pack. An enabled version need not be active, so old exact pins work.
Catalog validation enforces 3 MiB normalized enabled JSON; assembly validates
both reference and full live documents against the 6 MiB escaped page gate.
The complete live document includes a pristine offline copy, so checking only
reference size is insufficient. Validation and all size gates precede activation.

There are 1..64 sources. Source keys and `selectedSource` use the pack-ID grammar;
the selected source must exist. A source has `bindings` and optional absolute
`database`/`userdata` strings, each at most 4096 characters without control or
surrogate characters. There are at most 1024 project registrations, each with
exact fields `sourceId`, `projectId`, `bindings`. Project IDs use the adapter's
1..200 Unicode-scalar opaque-ID contract. Source/project pairs are unique and
must refer to registered sources. Bindings allow only `rootDefault` and
`childDefault`, with full catalog references or explicit null. Missing fields
inherit. Precedence and explicit marker behavior belong to `EvidenceResolver`.

`--settings` reads a bounded private authoring document with exactly
`selectedSource`, `sources`, `projects` and replaces those effective fields.
It is an input, not another live config format. Draft pack paths are never
persisted; later draft edits do not change a snapshot. Suggestions are inert
unless explicitly copied by `--use-suggestions PACK`. Configuration data and
local paths never enter catalog HTML, the state wire contract or exports.

## Transactions and Python interfaces

`ConfigurationStore(path).load(allow_missing=False)` returns
`LoadedConfiguration(catalog, effective, registry, snapshots, generation,
previous, instructions)`. Its `.source_bindings` and `.project_bindings` are the
fixed inputs expected by W3's `StateSampler` and `EvidenceResolver`.
`source_paths(loaded, source_id=None, *, database=None, userdata=None,
default_userdata=...)` owns the common single-source and path precedence for
monitor startup and deliberate doctor diagnosis.

`prepare(old, packs=(), *, pins=(), disable=(), active=(), settings=None,
suggestions=None)` is read-only. It validates drafts, ledger identity,
compatibility, bindings and both assemblies, then returns
`(effective, snapshots, registry, warnings)`. `packs` become active; `pins` only
become enabled. Disabled identities stay in the ledger. Changed common workflow
content/nodes produce review warnings. Removed workflow/node IDs require a
higher major number for new definitions and migration warnings. An explicit switch
to an already registered version warns about removals without rewriting its
immutable identity. Meaning reuse cannot be detected
semantically and still needs human review.

The CLI holds `with store.lock():` across loading, preparation and
`store.publish(old, effective, snapshots, registry)`. Publish revalidates the
candidate before writing. It writes snapshots, reporting instructions and a
generation with file `fsync`, atomic temporary-file rename and containing-directory
`fsync`. It publishes the pointer last with the same sequence. The old pointer
continues to reference complete content throughout. Temporary files use mode
0600 and new store directories use 0700. Existing parent-directory permissions
are not rewritten. No-op repeated setup retains the same pointer and instruction
bytes. Unreferenced files left by interruption are harmless.

`checkpoint(phase)` in `publish` is an in-process test injection seam at
`before-publish` and `after-publish`, not an environment variable or server flag.
Tests kill a subprocess at these seams and load/rollback through a fresh store.
They also reject concurrent CLI writers and corrupt orphan immutable content.
These checks cover process interruption; they do not simulate hardware failure.

`store.rollback()` acquires its own lock, verifies current and previous content,
restores the previous effective fields and publishes a new generation with the
current permanent registry. It never modifies project/global instruction files.
No automatic corruption fallback, garbage collection or history migration exists.
Future config schema changes must provide an explicit migration.

## Fast local setup

`cli.py setup` composes the existing validation and publication interfaces; it
does not change generation v1 or the immutable reporting format. It preserves
effective settings unless an explicit pack, workflow or source-path override is
supplied. Optional `--project-id` scopes an explicit workflow binding; project
paths are never used as T3 IDs. For reporting references, setup can look up one
exact registered `workspace_root` in the selected source through a Landlock
subprocess. Missing, ambiguous or unreadable registrations do not select an ID.
An explicit `--project-id` takes precedence. `--no-start` skips that lookup.
Optional `--project` installs managed blocks
in that project's AGENTS.md/CLAUDE.md, pointing to the immutable reporting file
and naming the selected root/child references. Other text is preserved; original
contents are saved at `project-backups/DIGEST` before replacement. Symlink final
components and malformed managed blocks are refused. These project backups are
private setup artifacts, not workflow snapshots or registry entries.

Under the directory lock, setup manages `setup.json` (schemaVersion 1, pid,
identity with Linux process start ticks and boot ID, launchPort, url, fingerprint)
and `setup.log`. The fingerprint covers the configuration generation, source
paths, checkout path and monitor source bytes. These files never enter the HTTP
API or offline exports. Only a matching live process identity and exact monitor
command authorize reuse/restart/stop; pidfd signalling prevents PID reuse races.
Missing or foreign ownership records never authorize stopping another process.
An occupied port gets an OS-assigned alternative, not a replacement process.

Setup verifies the actual page and schema-2 state response against the expected
catalog revision. `ready` requires a connected live source; `reference-ready`
exposes unavailable data while the page remains usable. Neither status proves
that an agent reports workflow steps. The JSON result reports plan/marker
observation, project changes/backups and a stop command separately. `--no-start`
returns `configured`; `--stop` stops only the owned process without changing
configuration or reporting blocks. Setup enables no autostart or remote access.

Setup also creates a separate private local observation store and preserves
project-local native hook/extension settings with backups. These artifacts do
not change the immutable configuration-v1 generation or its instruction hash.
See [local-reports-v1.md](local-reports-v1.md) for provider contracts, execution
tokens, independent source health and observation limits.

`configuration_diff` supplies an exact private CLI summary of added/removed
versions, new ledger entries and effective-field before/after values. The publication result includes its own immutable instruction path, including for no-op setup and rollback. The CLI does not reload the mutable pointer after releasing the lock to construct that result. Doctor
never emits this private summary. CLI `--config` precedes the command name;
`monitor.py --config` is a startup flag and takes precedence over the XDG default.

`selected_export(catalog, selections)` takes explicit `pack@version` roots and
closes over typed workflow references. `reference_catalog(packs, active)` omits
inert `suggestedBindings` from detached portable copies and recomputes their
public digests. Neither reads source paths or runtime state. CLI export then
calls the existing `assemble.export_reference`; it adds no renderer or server.

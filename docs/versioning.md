# Versioning

The package uses semantic versioning, `MAJOR.MINOR.PATCH`.

## Rules

- **Release version.** `pyproject.toml` holds the release version. A release tag `vX.Y.Z` must
  equal it. `tools/check_release_tag.py` checks this before building a tagged release.
- **Schema changes.** A new `schema_version` for the run-report CSV ships in at least a minor
  release. Consumers pin a tag, so a new schema reaches them only when they choose to move.
- **Breaking changes.** Removing support for an old `schema_version`, or removing or renaming a
  public name, is a major release.
- **Public API.** The public API is the set of names exported from `hpc_core.contract`,
  `hpc_core.transport` and `hpc_core.slurm` (their `__all__`). A name not in those lists is an
  internal detail and may change in any release.
- **Team folder records.** Every record of the team folder protocol (manifest, node, profile,
  lease, message, the task offer, claim and state, and the segmented dataset's group manifest and
  segment) carries `schema_version`, which is `1` in this release. A change that renames,
  removes or changes the meaning of a field, or that changes its size limit or identifier rule,
  needs a new `schema_version`. A reader that meets a version it does not support reports the
  record as unreadable and skips it; it never guesses. The pinned field lists are in
  `tests/snapshots/cluster_records.json`, and the protocol is described in
  [`cluster-coordination.md`](cluster-coordination.md).
- **Test kit.** `hpc_core.testing` is not part of the public API. Its names and fixture files may
  change in any release, and each change to a golden case is listed in the release notes.
- **Command-line surface.** The commands, sub-commands and options of `hpc-core` are public API.
  They are pinned in `tests/snapshots/cli_surface.txt`. Removing or renaming one is a major release;
  adding one is a minor release. The skills shipped with the package follow the same version.

## Version notes

- **0.10.0** (minor, additive). Adds the `collector` node kind. `KINDS` gains `collector`, and
  `collector_identity` builds the identity of a node that collects and publishes the shared datasets:
  kind `collector`, the shared collector mark always set, no quota. A `NodeSession` for it writes only
  the node record (no profile record, no limits, no node quota, no lease), so it counts in no profile's
  nodes or slots. `elect_collector` now reads `collector` records only: a console, skill or command-line
  node is never elected, whatever its id and whatever it marks. A reader older than this release treats
  a `collector` record as unreadable and skips it. The `cluster beat` command still offers only the
  `console`, `skill` and `cli` kinds. Nothing is removed or renamed. `pyproject.toml` and the skills'
  `metadata.version` are set to 0.10.0 with this change.
- **0.9.0** (minor, additive). Adds segmented shared datasets: a top manifest in
  `shared/<dataset>.txt` with the shared-file envelope, group manifests and immutable segments in
  `shared/<dataset>.d/`. Every top manifest, group manifest and segment is limited to 48 KiB, below
  the executor's 64 KiB input, and the names follow a 1 to 48 character rule. The records are
  `GroupManifestRecord` and `SegmentRecord` at record `schema_version` 1, decoded by
  `decode_group_manifest` and `decode_segment`. The `hpc_core.coordination` names are new
  (`write_segment`, `write_group_manifest`, `read_segment`, `read_group_manifest`,
  `remove_segmented_file`, `publish_segmented_top`, `validate_segment_name`, `FileRef`,
  `SegmentConflict`, `SegmentedCopy`, `SegmentedMissing`, `SegmentedResult` and `SEGMENT_LIMIT`).
  The test kit gains `FaultyFolderStore.fail_on_write` and the golden record examples
  (`RECORD_EXAMPLES`, `check_record_examples`). It also adds capability classes for fixed commands
  and the forbidden error kind, so an executor can refuse a command by the token that sent it.
  `hpc_core.scopes` exports `classify` (which returns a `CommandClass`: `read`, `folder-write`, `submit` or
  `unknown`), `allows` (whether a `Scope`, `console` or `profile`, may run a class) and
  `SCOPE_CLASSES`. `classify` never raises and does no I/O. The `read` class is the fixed programs
  `squeue`, `sacct`, `sinfo`, `sstat`, `du`, `df`, `ls`, `cat`, `realpath` and `date`, the
  store's `find` listing and bulk-read forms and the store's `--version` probes; the
  `folder-write` class is the command store's `dd`, `ln`, `mv`, `rm` and `mkdir` forms; `submit`
  is the `sbatch` shape of `sbatch_submit`. The console scope allows `read` and `folder-write`;
  the profile scope allows all three writing and reading classes. `ErrorKind.FORBIDDEN` (HTTP 403)
  joins the wire kinds; a client raises the plain transport error for it and does not retry.
  `PROTOCOL_VERSION` stays 1, the request and result shapes are unchanged, and the golden examples
  gain one forbidden error. The test kit's `FakeTransport` takes an optional `scope` and refuses
  what the scope does not allow. Nothing is removed or renamed, and the existing record fields are
  unchanged. `pyproject.toml` and the skills' `metadata.version` are set to 0.9.0 with this change.
  Version 0.9.0 was never published before it, so it carries both additions.
- **0.8.0** (minor, additive). Adds team tasks: an owner offers a command, one node claims it
  exclusively and reports its state, and the folder keeps at most 500 unfinished tasks. The files
  are `tasks/<task_id>.offer.json`, `tasks/<task_id>.claim.json` and `tasks/<task_id>.state.json`,
  with `schema_version` 1 and a 16 KiB limit each. The `tasks` folder is created by the first offer,
  not by `init`. The package exports the task functions from `hpc_core.coordination`
  (`offer`, `withdraw`, `claim`, `release_stale_claim`, `write_state`, `list_tasks`, `cleanup_tasks`
  and the record and error types). The Slurm command builders for a task (`sbatch_submit`,
  `submit_script`, `squeue_named`, `sacct_named`, `realpath_folder`) live in
  `hpc_core.slurm.commands` and are not part of the public API yet. Nothing is removed or renamed. `pyproject.toml` and the skills' `metadata.version`
  are set to 0.8.0 with this change.
- **0.7.0** (minor, additive). Adds the JSON wire contract for one command sent to an executor, in
  `hpc_core.transport`: the request, result and error shapes (`CommandRequest`, `ErrorBody`,
  `encode_request`, `decode_request`, `encode_result`, `decode_result`, `encode_error`,
  `decode_error`), the error kinds (`ErrorKind`), the HTTP status of each kind (`STATUS_BY_KIND`),
  the protocol version and path (`PROTOCOL_VERSION`, `COMMANDS_PATH`), `raise_for_error` and
  `WireFormatError`. `InputTooLarge` is now exported from `hpc_core.transport` as well. The test
  kit gains `check_wire_conformance`, `WireCodec` and `REFERENCE_WIRE_CODEC`. Nothing is removed or
  renamed. `pyproject.toml` and the skills' `metadata.version` are set to 0.7.0 with this change.
- **0.6.0** (minor, additive). Adds shared datasets: the `shared` folder with one file per dataset
  (`shared/<dataset>.txt`), the optional node field `shared_collector`, and the envelope
  `SharedRecord` at record `schema_version` 1. The `hpc_core.coordination` names are new
  (`elect_collector`, `should_collect`, `publish_shared`, `read_shared`, `shared_ages`, `decode_shared`,
  `validate_dataset`, `SharedCopy`, `SharedMissing`, `SharedResult`, `SharedRecord`,
  `SHARED_RECORD_LIMIT`), as are the events `shared.published`, `shared.read_failed` and
  `shared.collector_changed`, and the commands `cluster collector` and `cluster shared`. Nothing is
  removed or renamed, and the existing record fields are unchanged. `pyproject.toml` and the skills'
  `metadata.version` are set to 0.6.0 with this change.
- **0.5.0** (minor, additive). Adds the profile set model (`ProfileEntry`, `ProfileSet`, `parse_profile_set`, `identities_for` and the mode names in `hpc_core.coordination`) and the `cluster profiles` command. Nothing is removed or renamed, and the record `schema_version` is unchanged. `pyproject.toml` and the skills' `metadata.version` are set to 0.5.0 with this change. Version 0.4.0 is the release of per-accelerator node quotas.
- **Unreleased, planned for 0.3.0** (minor, additive). Adds the `hpc-core` command and
  `python -m hpc_core`, with the `parse`, `report`, `commands`, `skills` and `cluster` groups, and
  the two skills `hpc-scheduler-output` and `hpc-run-report` in the package and the wheel. The
  `cluster` group and the `hpc_core.coordination` names are new, at record `schema_version` 1 (see
  [`cluster-coordination.md`](cluster-coordination.md)). The `cli` layer
  is new; the contract, transport and slurm layers, the public names and the run-report schema are
  unchanged, so nothing is removed or renamed. `pyproject.toml` and the skills' `metadata.version`
  are set to 0.3.0 with this change.
- **0.2.0** (minor, additive). Adds `squeue.CONSOLE_MONITOR`, the extended job id rule
  (`is_extended_job_id`, `validate_extended_job_id`), and the `JobRecord` fields `node_count`,
  `dependency_text` and `command`, which are keyword-only and unset unless a profile names them.
  Exports `parse_squeue`, `SQUEUE_CONSOLE_MONITOR` and the id functions from `hpc_core.contract`.
  Nothing is removed or renamed. The run-report columns and `schema_version` are unchanged. The
  serializer in `hpc_core.testing` leaves the three new fields out of a record only when they are
  unset, so existing golden files are byte-identical.

## Releasing

The release draft workflow runs on pushes to `main` and can also be started manually on `main`.
Hagicode's release drafter generates notes from commits and suggests a version; it does not publish
the release or create a tag.

After CI succeeds for a push to `main`, the release workflow also builds that exact commit and
publishes a development release to PyPI. It derives the version by incrementing the patch component
of `pyproject.toml` and appending `.devN`, where `N` is the CI run number multiplied by 1000 plus
its attempt number. For example, `0.2.0` becomes `0.2.1.dev42001` for run 42, attempt 1. This patch
number is a snapshot identifier, not a promise about the next release version. The version change
exists only in the build checkout; it is not committed. CI reruns get a new version, while rerunning
the release workflow for the same CI attempt skips files already on PyPI.

1. Review the draft and set `version` in `pyproject.toml` to the draft version. Merge the version
   change to `main` once CI is green, then review the updated draft and its target commit. If the
   suggested version changed, update the project version again before tagging.
2. Push a `vX.Y.Z` tag pointing to that commit. The release workflow fails if the tag and project
   version differ. It builds and checks the sdist and wheel, stores them as a workflow artifact, and
   publishes them to PyPI with Trusted Publishing.
3. Check that the release workflow succeeded, then publish the GitHub draft manually. Use the
   already-pushed tag when publishing it.

Before the first release, register a PyPI pending trusted publisher for project `hpc-core`, owner
`NEU-DataSpark`, repository `hpc-core`, workflow `release.yml`, and environment `pypi`. If the
project already exists, add the same trusted publisher in its PyPI settings instead. Configure the
GitHub `pypi` environment's protection rules as needed. A pending publisher does not reserve the
project name until the first upload.

## Consumers

Once published, consumers can pin a PyPI release, for example `hpc-core==X.Y.Z`, or continue to
install a Git tag. They move to a new version by changing that pin, and run the contract test in
[`consumer-contract-test.md`](consumer-contract-test.md) before they do.

To opt into development releases, use `python -m pip install --pre --upgrade hpc-core`, or pin a
specific development version with `python -m pip install "hpc-core==X.Y.Z.devN"`. Without `--pre`
or an explicit development-version pin, pip normally selects stable releases.

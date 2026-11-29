# Node profiles: pinning a node's share-queue limits

A node can pin its share-queue limit for each accelerator type, so that a node with less capacity
than its account gets exactly the value it was given. The model is in
[`cluster-coordination.md`](cluster-coordination.md#explicit-node-profiles); this page is the
command reference and a local walk-through.

The examples use placeholders only: a team folder at `TEAM`, the profile `alice` and the node
`alice-console-a1`. Replace them with your own values. Nothing here needs a cluster or an account.

## Set the account quota

The account quota is the most a profile may use per type. Set it once per profile; a node cannot pin
more than it.

```sh
hpc-core cluster limits --root TEAM --profile alice --node-id alice-console-a1 --share-queue h200=2
```

The output is JSON with the new `share_queue_account`. A value outside 0 to 1024, a malformed pair or
more than 16 types exits with status 1 and writes nothing.

## Pin a node

Pin the node's values when it beats. Each type must be at most the account quota for that type.

```sh
hpc-core cluster beat --root TEAM --node-id alice-console-a1 --profile alice --kind console --share-queue h200=1
```

A pin above the account quota exits with status 1 and writes no node record. A beat without
`--share-queue` keeps the values the node already has, so pinning once is enough.

## Show a node

```sh
hpc-core cluster limits --root TEAM --profile alice --node-id alice-console-a1 --show-node
```

The output holds the account quota, the node quota (or `null`), the effective limits and the
`profile_source`, which is `explicit` for a pinned node and `default` otherwise.

## Reset a node

Reset removes the node's explicit values, so its effective limits equal the account quota again.
Resetting a node that has no explicit values changes nothing and reports `unchanged`.

```sh
hpc-core cluster limits --root TEAM --profile alice --node-id alice-console-a1 --reset-node
```

## Usage per type

`cluster limits --root TEAM --profile alice` lists, for each accelerator type, the account quota, the
valid and stale typed leases, and each node's held count and effective limit.

## Three nodes on one machine

The three-node suite runs the same team with two nodes that pin `h200=1` and one that pins
`h200=0`, under an account quota of `h200=2`. You can follow it by hand against a temporary folder.
Setting the account quota creates the profile when it does not exist yet, so the account is set
first and the three nodes pin their values after it.

```sh
TEAM=$(mktemp -d)
hpc-core cluster init --root "$TEAM"
hpc-core cluster limits --root "$TEAM" --profile alice --node-id alice-console-a1 --share-queue h200=2
hpc-core cluster beat --root "$TEAM" --node-id alice-console-a1 --profile alice --kind console --share-queue h200=1
hpc-core cluster beat --root "$TEAM" --node-id alice-console-a2 --profile alice --kind console --share-queue h200=1
hpc-core cluster beat --root "$TEAM" --node-id alice-console-a3 --profile alice --kind console --share-queue h200=0
```

Each node then takes a typed slot through the library or the console. The first two nodes get one
H200 slot each; the node with a limit of 0 is refused with `node_limit`, and no file is created for
it. Remove the folder when you are done.

```sh
rm -rf "$TEAM"
```

A node that pins a value higher than the account quota is refused, and a lowered account quota does
not release a slot that is already held.

## Profile sets: one node or several from one file

A profile set describes the node profiles one program acts for. It is a JSON document with an
optional `mode` and a list `profiles`. Each entry stands for one node of the team. The examples use
placeholders only.

```json
{
  "mode": "multi",
  "profiles": [
    {"profile_id": "alice", "node_id": "alice-console-a1", "share_queue": "h200=1", "concurrency_limit": 2},
    {"profile_id": "alice", "node_id": "alice-console-a2", "share_queue": "h200=1"},
    {"profile_id": "bob", "node_id": "bob-console-b1", "enabled": false}
  ]
}
```

- **Modes.** `single` is the default and holds exactly one entry; it is the same node a configuration
  without a set gives. `multi` holds from 1 to 16 entries, and each *enabled* entry is one node. The
  mode is case-insensitive; any other value is refused.
- **Fields.** `profile_id` is required. `node_id`, `display_name`, `share_queue` (the same
  `type=number` pairs as `--share-queue`), `concurrency_limit` (1 to 1024) and `enabled` are optional.
  An entry with any other field is refused, so a key path, a host name or a secret cannot be stored
  by accident.
- **`enabled`.** It defaults to `true`. A disabled entry keeps its quota and limit but produces no
  node. A `multi` set needs at least one enabled entry. A `single` set ignores `enabled`, because its
  one entry is always the node.
- **Node ids.** Give each entry a `node_id` to keep the same node record across runs. An entry without
  one gets a generated id of the form `<profile>-console-<8 hex digits>`, which changes each time the
  file is read.
- **Rules across entries.** Node ids are unique within the set, including disabled entries. Entries
  may share a `profile_id` (several nodes of one person), but they must agree on `concurrency_limit`
  because the profile has one limit. Each node keeps its own `share_queue`.

Check a file without touching a team folder:

```sh
hpc-core cluster profiles --file profiles.json
```

The output holds `mode` and `profiles`, one object per entry with its `node_id` and, for a
`single` set, `enabled` set to `true`. A refused file prints nothing on standard output, names the
problem on standard error and exits with status 1.

## Command classes and scopes

Every fixed command the package builds belongs to one class, and an executor decides by the class
of the command and by the scope of the token that sent it. `hpc_core.scopes.classify` returns one
of four classes:

| Class | What it contains |
| --- | --- |
| `read` | `squeue`, `sacct`, `sinfo`, `sstat`, `du`, `df`, `ls`, `cat`, `realpath` and `date`, with an optional `env LC_ALL=C` or `env TZ=UTC` and an optional `timeout` wrapper. The command store's `find` listing and bulk-read forms are `read` too. |
| `folder-write` | The command store's file writes, each in its exact shape: `dd`, `ln`, `mv -f` or `mv -n`, `rm -f`, `rm -r -f` and `mkdir -p`. |
| `submit` | The `sbatch` arguments of one team task, with the script on standard input. |
| `unknown` | Everything else, including a malformed list. No scope allows it. |

A wrapper does not change the class of the command it wraps. A look-alike such as `find -delete`, an
`env` with another variable or an extra `mv` option is `unknown`.

Two scopes use the classes:

- **Console scope** (the `HPC_EXECUTOR_CONSOLE_TOKEN` of the executor): `read` and `folder-write`.
  A console token cannot submit a job. It can still write files under the paths the command store
  builds, which the team folder's own permissions and path rules bound.
- **Profile scope** (the `HPC_EXECUTOR_TOKEN` of the executor): `read`, `folder-write` and
  `submit`. Only a Profile node holds this token.

An executor refuses a command outside its scope with the `forbidden` error (HTTP 403) before it takes
a command slot, so a refused command never runs and is not retried.

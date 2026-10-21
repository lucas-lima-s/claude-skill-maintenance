# Scope `docker`: images, volumes and build cache

Read `SKILL.md` and `references/machine.md` (cross-cutting rules) first. This
scope is never part of `all` and starts as a report. It removes by identifier
from an approved plan and never with a collective prune of images or volumes;
the only prune it may run is the age-filtered build-cache step below.

The scope needs a reachable engine (`docker info` answers). When it does not
(engine stopped, Docker not installed, no permission), report
`docker: not covered (engine unavailable)`. That is "not measured", never zero,
and every Docker candidate would be `unknown`. `config.docker_keep_images` lists
image references (`name:tag` or a digest) that are never offered for removal.

## Plan items

Every removal is an item of an approved plan (`New-CleanupPlan`, schema 2; see
`SETUP.md`, sections 11 and 12) with `decision` set from the owner's answer and
`evidence_state` `ok`; an item whose evidence is `unknown` is a question, not a
removal. Build one plan per lot after the owner's answers, with only decided
items: any `pending` item refuses the whole plan. The item's `approved_identity`
is the thing that was approved:

| Action | `approved_identity` | Executor |
|---|---|---|
| `docker-rmi` | the full image id, `sha256:` plus 64 lowercase hex characters (a short id is refused) | `Invoke-PlannedDockerRmi` |
| `docker-volume-rm` | `<volume name>\|<UTC creation time>`, the creation time as canonical UTC such as `2026-10-20T12:00:00.1234567Z` (`ConvertTo-EngineUtc` converts the engine's `CreatedAt`); a bare name is refused (`identity-not-pinned`) | `Invoke-PlannedDockerVolumeRm` |
| `docker-builder-prune` | the absolute UTC cutoff time that bounds the age filter | `Invoke-PlannedDockerBuilderPrune` |

The executors are in `scripts/executors.ps1`, which is dot-sourced on its own
(`. "<skill-dir>/scripts/executors.ps1"`). Each takes `-Plan <plan> -ItemId <id>
-ExecutionLog <log> -ExpectedPlanSha256 <plan_sha256>` (plus `-Stage5` and `-Lot`),
requires the log and the token even when `config.require_execution_log` is
`false`, and refuses a changed plan or hash, an item that is not `approved`,
and a plan with a pending item. It then compares the approved identity with the
live engine, writes an `attempt` line, runs the one fixed command (an argument
array, never `-f`) and writes the `result` line, with the log action name
`docker-rm`. The result has `Status` (`removed`, `refused`, `failed` or
`unknown`) and `Reason`; a `failed` or `unknown` outcome stops the lot, and
`refused: engine-unavailable` is `not covered`, never success.

The token is not optional in apply mode: pass back exactly the `plan_sha256`
the owner confirmed (`(Test-CleanupPlan -Plan <plan>).ComputedSha256` shown
before the approval) as `-ExpectedPlanSha256`. A call without it, or with the
hash of a plan rebuilt after the approval, is refused before the engine is
touched; a rebuilt plan needs the owner's confirmation of its new hash.

## 1. Report (read-only)

Inventory without changing anything: containers with `docker ps -a` (stopped
ones count), images with `docker image ls --digests`, volumes with
`docker volume ls`, sizes with `docker system df -v`, and the build cache with
`docker buildx du` (or `docker builder du`). Write down every source examined:
the Docker context, the compose projects from `docker compose ls -a` and any
compose file found in the resolved repositories (read as data, never run).
Absence from two compose files is not proof that an image is unused.

## 2. Anonymous volumes, one by one

A volume is anonymous when its name is a 64-character hexadecimal id. For each
one record: id, size, creation date, labels, the containers that reference it
(`docker ps -a --filter volume=<id>`, stopped containers included) and the
detected content. In the `docker` scope itself, content is detected by listing
the top-level names through a read-only mount in a throwaway container:
`docker run --rm --network none --entrypoint ls -v <volume>:/v:ro <local image> -A /v`.
The image must already be present locally, never a pulled one, and `--rm`
removes the container as soon as it exits, so nothing is left behind that would
keep the volume "in use". With no such image the content is `unknown`. In
`report` no container is created at all: the content of every volume is
`unknown`.

- A volume referenced by any container, running or stopped, is in use and is not
  offered.
- A volume whose content is `unknown`, or that holds database files (for example
  `PG_VERSION`, `ibdata1`, `mysql`, `*.rdb`), stays. Named volumes are handled
  the same way, one at a time.
- An anonymous volume that holds data of any kind is never removed because it
  is anonymous or unreferenced: the owner decides it explicitly, item by item,
  after seeing its size, dates, labels and top-level names. A batch answer such
  as "remove the dangling volumes" does not cover a volume with data.
- A database volume is offered only after its owner made a dump and a restore of
  that dump was tested in an isolated container; the image needed for that
  restore stays protected from the image step.
- Each approved volume is removed by `Invoke-PlannedDockerVolumeRm`, which runs
  `docker volume rm <id>` (no `-f`) for the name pinned in the plan, only after
  re-reading the volume's name and creation time and finding no container that
  references it. A volume that is still in use (`volume-in-use`) is reported and
  left alone.

## 3. Images, by a fixed list

The candidate list is fixed before anything runs:

    inventory of images
    minus the images of every compose project, resolved
    minus the images of every container, stopped ones included
    minus config.docker_keep_images

The compose images come from `docker compose -f <file> --profile '*' config --images`
for every compose file, so that profiles, `include` entries, variables from env
files and the environment, and tags (an image without a tag is `:latest`) are
resolved by compose itself. A reference that cannot be resolved (a missing
variable, a missing include, a config error) blocks the list for that project:
report `blocked`, offer no image removal and ask the user. Build-only services
that name an image count as references.

Each approved image is removed by `Invoke-PlannedDockerRmi`, one at a time,
which runs `docker rmi <id>` (no `-f`) for the full image id in the plan, after
re-reading the id and finding no container, stopped ones included, created from
it. "Image in use" (`image-in-use`) or a dependent child is reported, never
forced.

## 4. Build cache, with an age filter

Record the builder name and an absolute cutoff time (the item's
`approved_identity`, by default now minus 720 hours), and the eligible size
(`docker buildx du --filter until=<age>`). `Invoke-PlannedDockerBuilderPrune`
refuses a cutoff in the future and refuses while a docker build or bake process
is running (`build-in-progress`). It then derives the relative filter from the
approved cutoff at execution time, the whole seconds between the cutoff and now
plus a 60 second margin, and runs
`docker builder prune --filter until=<age>s --force` (never `--all` unless the
user asks), so the filter always covers what was approved; the margin means
cache written in the minute after the cutoff may also go. The `docker buildx du`
totals before and after are written into the log entry's reason. Put
`docker system df` before and after in the report, with the time window. This is
the only prune the skill runs.

## 5. Compacting the virtual disk: a separate plan

The engine's data disk does not shrink after removals until it is compacted. The
immediate gain on the host drive is zero until then. Compaction is its own plan,
never part of a round by default and never run by the skill: it needs the
virtual disk detached, so the user must quit Docker Desktop and stop the WSL
distributions themselves, and every container, databases included, goes down
until restart. State this and report the file and its size. If the user wants
it, hand over the command to run in an elevated terminal of their own,
`Optimize-VHD -Path <vhdx> -Mode Full`, on the exact file they confirmed, and
stop if the file is in use. The skill does not move or relocate the disk.

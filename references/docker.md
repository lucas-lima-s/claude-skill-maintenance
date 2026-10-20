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
detected content. Content is detected by listing the top-level names through a
read-only mount (`:ro`, no network) in a container created from an image that is
already present locally, never a pulled one; with no such image the content is
`unknown`.

- A volume referenced by any container, running or stopped, is in use and is not
  offered.
- A volume whose content is `unknown`, or that holds database files (for example
  `PG_VERSION`, `ibdata1`, `mysql`, `*.rdb`), stays. Named volumes are handled
  the same way, one at a time.
- A database volume is offered only after its owner made a dump and a restore of
  that dump was tested in an isolated container; the image needed for that
  restore stays protected from the image step.
- Each approved volume is removed with `docker volume rm <id>` (no `-f`), by
  the identifier recorded in the plan. A volume that is still in use is
  reported and left alone.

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

Each approved image is removed with `docker rmi <id>` (no `-f`), one at a time,
by the identifier in the plan. "Image in use" or a dependent child is reported,
never forced.

## 4. Build cache, with an age filter

Record the builder name and an absolute cutoff time, the eligible size
(`docker buildx du --filter until=<age>`), and that no build is running. Then
run `docker builder prune --filter until=<age>` (default age 720h, never
`--all` unless the user asks). Put `docker system df` before and after in the
report, with the time window. This is the only prune the skill runs.

## 5. Compacting the virtual disk: a separate plan

The engine's data disk does not shrink after removals until it is compacted. The
immediate gain on the host drive is zero until then. Compaction is its own plan,
never part of a round by default: it needs the virtual disk detached, so the
user must quit Docker Desktop and stop the WSL distributions themselves (the
skill does not stop them), and every container, databases included, goes down
until restart. State this before asking. With the user's confirmation and an
elevated session, run `Optimize-VHD -Path <vhdx> -Mode Full` on the exact file
the user confirmed. If the file is in use, stop and report.

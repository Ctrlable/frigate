# Ctrlable Frigate

Upstream Frigate with the fixes we run in production. Branch `ctrlable/0.18.4`
is upstream `v0.18.4` plus one commit per fix; the image is upstream's
release image with this branch's `frigate/` source on top, published as
`ghcr.io/ctrlable/frigate:<docker/ctrlable/VERSION>` (amd64, arm64).

## Fixes

| Commit | What | Measured at habitat (79 cameras) |
|---|---|---|
| fix(video): back off ffmpeg restarts | restarts wait retry_interval, doubling to 60 s; reset after 30 s up | dead camera: record 3600/h → 61/h, detect 360/h → 61/h |
| fix(video): no config subscriber per capture thread | upstream #23999 zmq leak, ~16 kB per detect restart | leak scan 74k frames → 166 (main RSS was 12.4 GB after ~4 days; growth after the fix still being measured) |
| feat(video): reconnect when reachable | TCP probe every 5 s while failing; restart at once when it answers | reconnect 11–50 s → 0–3 s (tests) |
| fix(video): stagger region-grid rebuild | crc32(name) % 3600 s after 02:00 | nightly "No new recording segments" on 72 cameras → gone |
| perf(db): 64 MB SQLite cache | per connection, ~18 connections | cache cap ~9 GB → ~1.2 GB |
| perf(api): bounded recording queries | `start_time >= after - 3600` uses the index | /recordings 13–20 s → 0.2–2 s |
| perf(api): cheaper /events/summary | group by the keys the UI reads; coalesced, 60 s cache | |
| perf(api): /recordings/unavailable per camera, gap walk | backport of upstream #24011/#25068: one bounded lookup per camera, work proportional to recordings | wide range 6.6 s → ms (tests) |
| perf(api): latest frame off the event loop | stays async; frame fetch, resize and encode via `asyncio.to_thread` (upstream discussion #25111) | |

## Install (Docker)

In the compose file, replace the image line:

    image: ghcr.io/ctrlable/frigate:0.18.4-ctrlable.1

Config, volumes and the database are unchanged; going back is the same
one-line change to `ghcr.io/blakeblackshear/frigate:0.18.4`.

## Release

1. Commit to `ctrlable/0.18` (one commit per fix, with a test under
   `frigate/test/test_ctrlable_*.py` that fails on upstream; add it to the
   list in `.github/workflows/ctrlable.yml`).
2. Bump `docker/ctrlable/VERSION` (`0.18.4-ctrlable.N`). A version that is
   already published is never overwritten.
3. CI runs upstream's whole unittest suite on our image, then publishes.

New upstream release: branch `ctrlable/<x.y>` from its tag, cherry-pick the
fixes upstream hasn't merged, set `BASE` in the workflow.

0.18.4-ctrlable.2 dropped "blocking DB work off the event loop" (sync handlers):
upstream rejected it in #25205 (threadpool tokens, a 512 MB cache per worker
connection) and fixed the slow queries themselves in 0.19.

Upstream PRs are written and opened by Ron (Frigate's AI policy).

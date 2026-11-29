# Live Validation Notes

## Context

These notes come from validating the repo against the local Resolume instance running on this laptop on `2026-04-02`.

Scope note:

- This validation was performed on a macOS machine.
- Your intended production targets are Windows media servers, so filesystem-backed findings in this document should be treated as macOS-specific unless revalidated on Windows.

## Confirmed

- REST webserver reachable on `http://127.0.0.1:8080`
- WebSocket endpoint reachable on `ws://127.0.0.1:8080/api/v1`
- Composition REST endpoint works:
  - `/api/v1/composition`
- Layer REST endpoint works:
  - `/api/v1/composition/layers/1`
- Column REST endpoint works:
  - `/api/v1/composition/columns/1`
- Deck REST endpoint works:
  - `/api/v1/composition/decks/1`
- Deck list is embedded inside `/api/v1/composition`
- Layer groups are exposed as `layergroups` in the REST API, not `groups`
- Selected-object read endpoints confirmed on this machine:
  - `/api/v1/composition/layers/selected`
  - `/api/v1/composition/clips/selected`
- Direct collection endpoints for some core surfaces returned `404` on this machine:
  - `/api/v1/composition/layers`
  - `/api/v1/composition/columns`
  - `/api/v1/composition/layergroups`
  - `/api/v1/composition/layers/1/clips`
- Those collections are still available in embedded form through:
  - `/api/v1/composition`
  - `/api/v1/composition/layers/{n}`
- The named list/snapshot/audit helpers now fall back to the embedded payloads on this build.
- The following binary-visible paths returned `404` on this machine during safe live reads:
  - `/api/v1/composition/layergroups/selected`
  - `/api/v1/composition/layers/1/clips/active`
  - `/api/v1/composition/layergroups/1/columns/1`
- Advanced Output candidate HTTP paths probed on this machine returned `404`, including:
  - `/api/v1/advancedoutput`
  - `/api/v1/advancedoutput/screens`
  - `/api/v1/output`
  - `/api/v1/screens`

## Important websocket behavior

- On connect, Resolume sends an initial bootstrap stream before action-specific responses.
- The client drains that bootstrap before sending and reports only `bootstrap_message_count`; the bootstrap is no longer embedded in tool results.
- Parameter websocket actions are valid against `/parameter/by-id/{id}`.
- Using websocket `get` or `subscribe` directly on paths like `/composition/tempocontroller/tempo` returned:
  - `{"path":"...","error":"Invalid parameter path"}`
- The named composition, layer, clip, and deck parameter helpers resolve IDs from the REST payload first. Reads return the value already in that payload (no websocket call); sets use `/parameter/by-id/{id}` over websocket and then verify by reading the value back over REST.

## Important action-path behavior

- Trigger-style websocket actions use REST-like action endpoints.
- Example patterns observed in Resolume's own bundled example app:
  - `/composition/columns/by-id/{id}/connect`
  - `/composition/columns/by-id/{id}/select`
  - `/composition/decks/by-id/{id}/select`
  - `/composition/layers/by-id/{id}/select`
  - `/composition/clips/by-id/{id}/connect`

## Advanced Output status on this local build

- Advanced Output endpoints were not present in the exposed REST spec on the validated local build.
- The current repo's Advanced Output wrappers therefore remain experimental until verified against a build that exposes those surfaces, or against a different control method.
- Advanced Output is persisted locally on this machine as XML:
  - `~/Documents/Resolume Arena/Preferences/AdvancedOutput.xml`
  - `~/Documents/Resolume Arena/Preferences/slices.xml`
- Those exact filesystem paths are macOS-local findings, not assumed Windows defaults.
- The repo now has read-only XML tools for:
  - summary
  - screen inspection
  - slice inspection
  - backup
  - diff

## Practical implication for the repo

- REST is the safest current source of truth for composition, layers, columns, decks, clips, and layer groups.
- The validated deck schema currently exposes `selected` and `scrollx`, but not deck transport fields.
- WebSocket is confirmed for:
  - bootstrap state stream
  - parameter-by-id actions
  - trigger-style action endpoints
- Any named websocket helper that assumes arbitrary parameter paths should be treated carefully until it is converted to parameter-id resolution or verified live.
- On a real loaded media clip (`layer 1 / clip 1`) on this machine:
  - `trigger_clip` moved the clip from `Disconnected` to `Connected`
  - `set_clip_speed` resolved and wrote through `/parameter/by-id/{id}`
  - `set_clip_transport_position` resolved through `transport/position` and wrote successfully, but position naturally advances during playback so exact post-write equality should not be expected while the clip is running
  - on `2026-04-02`, disconnect was rechecked after first triggering the clip to `Connected`
  - positional `POST /composition/layers/1/clips/1/connect` with `body=false` returned `204` but the clip stayed `Connected`
  - selected `POST /composition/clips/selected/connect` with `body=false` returned `204` but the clip stayed `Connected`
  - by-id `POST /composition/clips/by-id/{id}/connect` with `body=false` returned `204` but the clip stayed `Connected`
  - on `2026-04-02`, the focused clear matrix was rechecked with short post-call polling:
  - positional `POST /composition/layers/1/clips/1/clear` returned `204` and the clip settled to `Empty`
  - selected `POST /composition/clips/selected/clear` returned `204` and the selected clip settled to `Empty`
  - by-id `POST /composition/clips/by-id/{id}/clear` returned `204` and the clip settled to `Empty`
  - layer `POST /composition/layers/1/clearclips` returned `204` and the layer slot settled to `Empty`
  - selected-layer `POST /composition/layers/selected/clearclips` returned `204` and the selected layer slot settled to `Empty`
  - the first immediate post-clear read can still show stale `video` and `audio` nodes even after `connected` flips to `Empty`, so clear verification should poll briefly before declaring failure
  - clip video effect inspection is reliable through the embedded clip payload when the clip exposes a populated `video.effects` list
- On an empty target slot (`layer 1 / clip 2`) on this machine:
  - `insert_clip` works when the body is an array of `file://` URIs
  - bare filesystem paths and non-array insert payloads failed with `400`
  - `open` works when the request body is sent as raw `text/plain` containing a single `file:///...` or `source:///...` URL
  - the previous `open` failures were caused by sending quoted JSON strings instead of raw `text/plain`
  - `openfile` shares the same documented `text/plain` contract, but was not revalidated after the client transport fix because `open` is the preferred non-deprecated path
  - `effects/video/add/{offset}` works when the request body is sent as raw `text/plain` with an effect URI such as `effect:///video/Blow`
  - `effects/video/{offset}` delete works on the same slot after the add test
  - `GET /effects`, `GET /sources`, and `POST /files` all work and are now wrapped by named tools
- Selected clip reads still work on this machine:
  - `/api/v1/composition/clips/selected`
- Selected layergroup and group-column endpoints are still not exposed on this build:
  - `/api/v1/composition/layergroups/selected`
  - `/api/v1/composition/layergroups/{group}/columns/{column}`

## Windows, Arena 7.23.2 (2026-10-12)

Run of `scripts/live_probe.py --write-checks` against the AvoidRafa Live composition (24 layers, nothing playing; opacity and selection were restored afterwards, nothing was saved).

- All REST reads in the probe return `200`, including `/composition/layers/selected` and `/composition/clips/selected`.
- WebSocket `get` on `/parameter/by-id/{id}` is answered with a message whose `path` is the plain parameter path (`/composition/layers/1/video/opacity`), not the by-id path. The client matches replies on the numeric `id`, so `get` and watch replies are matched with no timeouts or skipped messages. The bootstrap is 3 messages.
- A single WebSocket `set` is delivered even though the connection closes right after sending: layer 1 opacity `1.0 -> 0.5 -> 1.0` verified by REST read-back each time.
- Selection:
  - WebSocket `set` on `<path>/selected` with `true` does **not** move the selection. `selected` is a `ParamTrigger`, not a boolean.
  - REST `POST <path>/select` moves it for layers, clips and columns, returns `204`, and does not trigger the clip or column.
  - WebSocket `trigger` on `/composition/{layers|clips}/by-id/{id}/select` also works.
  - The `select_layer`, `select_clip`, `select_column` and batch `select_*` tools now use REST `POST <path>/select` and were rechecked live.
- Columns expose `selected` in their payload (`/composition/columns/{n}` and the embedded `/composition` columns), so column selection can be read back.
- Still `404`, same as the macOS build: the `/composition/layers`, `/composition/columns`, `/composition/layergroups` and `/composition/layers/1/clips` collections, and the Advanced Output candidates `/advancedoutput`, `/advancedoutput/screens`, `/output`, `/screens`.
- Inconclusive here: `/composition/layergroups/selected` and `/composition/layergroups/1/columns/1` returned `404`, but this composition has no layer groups; `/composition/layers/1/clips/active` returned `404`, but no clip was playing.

## Windows, Arena 7.29.0 (2026-11-29)

Run of `scripts/live_probe.py --write-checks` plus a tool sweep against a blank untitled composition (3 layers, nothing playing; a scratch layer was bypassed while a clip played, everything was restored, nothing was saved). The `swagger.yaml` Arena ships in `rest/docs/` was also compared with the paths the server uses.

- Unchanged from 7.23.2: all REST reads, WebSocket `get` / watch / `set` with id-matched replies, selection through REST `POST <path>/select`, clip open / connect / clear, BPM, bypass and opacity.
- Still `404`: the `/composition/layers`, `/composition/columns`, `/composition/layergroups`, `/composition/decks` and `/composition/layers/1/clips` collections, and every Advanced Output candidate (`/advancedoutput`, `/advancedoutput/screens`, `/output`, `/screens`). Advanced Output is not in the shipped spec either.
- Resolved from the 7.23.2 run: `/composition/layers/{n}/clips/active` returns `200` while a clip is connected on that layer, and `/composition/layergroups/selected`, `/composition/layergroups/{g}` and `/composition/layergroups/{g}/columns/{c}` (read, `connect`, `select`) return `200` / `204` once a group exists. Their earlier `404` meant nothing was playing and there were no groups.
- Effects are addressed by a 0-based offset in the path. On a clip with `Transform` and `Hue Rotate`, `effects/video/0/set-display-name` renames `Transform`, `effects/video/1` deletes `Hue Rotate`, and offset `2` is `404`. `remove_effect` and `rename_effect` keep a 1-based `effect_index` (matching `get_effect`) and subtract one on the wire.
- `set-display-name` takes the name as `text/plain`. A JSON object body is stored verbatim as the display name.
- `effects/video/add/{offset}` inserts at the 0-based offset (`0` puts the effect before `Transform`). An offset past the end returns `204` and adds nothing. `add_effect` passes its `effect_index` through as that raw offset.
- `effects/video/move[/{offset}]` takes the effect to move as a `text/plain` path in the body. A JSON object is rejected with `400 Invalid effect URI`.
  - Accepted source forms: `/effects/by-id/{id}` and the indexed path, e.g. `/composition/layers/3/clips/1/effects/video/2`. The index inside that body path is 1-based (`video/1` is `Transform`), unlike the 0-based offsets in the URL.
  - Rejected with `400`: `effects/by-id/{id}` without the leading slash (the form the shipped spec shows), `/composition/effects/by-id/{id}`, an indexed path without its leading slash, and a `selected` path as the source. A `selected` scope in the URL is fine.
  - The offset is a 0-based insert-before position in the current chain, counted before the effect is taken out. With `Transform, Hue Rotate, Invert RGB, Blow`: `Hue Rotate` to offset `3` gives `Transform, Invert RGB, Hue Rotate, Blow`; to offset `2` changes nothing; to offset `4`, or with no offset, puts it last; `Blow` to offset `1` gives `Transform, Blow, Hue Rotate, Invert RGB`.
  - An offset past the end returns `204` and **deletes the effect**. `move_video_effect` reads the chain first and rejects such a target.
  - `Transform` can be moved like any other effect.
  - `move_video_effect` now takes a 1-based `effect_index` and `to_index`, sends `/effects/by-id/{id}`, and verifies the new order.
- There is no `/composition/clear` route: `GET` returns the route-not-found `404`, while POST-only routes such as `/composition/disconnect-all` return `405`, and the path is not in the shipped spec. `clear_composition` now posts `clearclips` to every layer and verifies from `/composition`.
- Composition transport is `tempocontroller/play_state`, a `ParamChoice` of `Play`, `Pause`, `Stop`. A WebSocket `set` round trip `Play -> Pause -> Play` verified by REST read-back. There is no `transport/playing` on the composition. `set_composition_playing` now sets `play_state`.
- `/composition/save`, `/composition/open`, `/composition/new` and `/composition/action` (undo / redo) answer `GET` with `405`, so the routes exist on this build. They were not posted to.
- New in the REST API since 7.26 and not wrapped by named tools yet: `/composition/monitors` with PNG / JPEG snapshots (a `200` JPEG was read back), `/composition/action`, `/parameter/by-id/{id}/phase-source`, clip / column swap, merge and insert-move, layer `move` and `remove-from-group`, `copy-effects`.
- The Advanced Output XML readers still parse `Preferences/AdvancedOutput.xml`, but that file was last written by 7.23.2. A file saved by 7.29 has not been checked.

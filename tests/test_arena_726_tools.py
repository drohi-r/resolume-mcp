"""Tools for the REST surface Arena added around 7.26: monitor snapshots, undo/redo, parameter animation,
and swap / move / merge / copy-effects.

FakeArena reproduces what Arena 7.29.0 did in the live probes (docs/LIVE-VALIDATION.md), including the calls
it mishandles: it never replies to a move or swap that changes nothing, and a column insert-move that changes
nothing leaves a stray column behind. The tools must never send those calls.
"""

import json
import re
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from mcp.server.fastmcp import Image
from mcp.types import ImageContent

from resolume_mcp import server
from resolume_mcp.client import ResolumeClient
from resolume_mcp.config import ResolumeConfig
from resolume_mcp.server import _destructive_reason

JPEG = b"\xff\xd8\xff\xe0fake-jpeg-bytes\xff\xd9"
MONITORS = [
    {"id": 1, "name": "Composition", "associated_object": None},
    {"id": 2, "name": "Preview", "associated_object": None},
    {"id": 805306368, "name": "Layer 3", "associated_object": "/composition/layers/by-id/103"},
]


class ArenaWouldHang(AssertionError):
    """The tool sent a call that Arena 7.29.0 never answers."""


class FakeArena:
    def __init__(self, layers=3, columns=5):
        self.layers = [
            {"id": 100 + n, "clips": [{"name": f"L{n}C{m}" if (n + m) % 2 == 0 else "", "video": ["Transform"], "audio": []} for m in range(1, 4)]}
            for n in range(1, layers + 1)
        ]
        self.columns = [200 + n for n in range(1, columns + 1)]
        self.undo_stack = ["Add Column"]
        self.redo_stack = []
        self.phase = {"phase_source": "static", "dial": None}
        self.sent = []
        self.request = AsyncMock(side_effect=self._request)
        self.request_bytes = AsyncMock(side_effect=self._request_bytes)

    # -- helpers -------------------------------------------------------------------------------------
    def layer_order(self):
        return [layer["id"] - 100 for layer in self.layers]

    def column_order(self):
        return [column - 200 if column < 300 else "STRAY" for column in self.columns]

    def writes(self):
        return [(method, path, body) for method, path, body in self.sent if method != "GET"]

    def _clip(self, path):
        match = re.fullmatch(r"/composition/layers/(\d+)/clips/(\d+)", path)
        if not match:
            return None
        layer, clip = int(match[1]), int(match[2])
        if layer > len(self.layers) or clip > len(self.layers[layer - 1]["clips"]):
            return None
        return self.layers[layer - 1]["clips"][clip - 1]

    def _layer_index(self, ref):
        match = re.fullmatch(r"/composition/layers/(?:by-id/(\d+)|(\d+))", ref)
        if match and match[1]:
            return [layer["id"] for layer in self.layers].index(int(match[1]))
        return int(match[2]) - 1

    def _column_index(self, ref):
        match = re.fullmatch(r"/composition/columns/(?:by-id/(\d+)|(\d+))", ref)
        if match and match[1]:
            return self.columns.index(int(match[1]))
        return int(match[2]) - 1

    @staticmethod
    def _clip_body(clip):
        body = {"name": {"value": clip["name"]}, "connected": {"value": "Disconnected" if clip["name"] else "Empty"}}
        if clip["name"]:
            body["video"] = {"effects": [{"id": 900 + i, "name": name} for i, name in enumerate(clip["video"])]}
            body["audio"] = {"effects": [{"id": 950 + i, "name": name} for i, name in enumerate(clip["audio"])]}
        return body

    @staticmethod
    def _reply(status, body=None):
        return {"ok": 200 <= status < 300, "status_code": status, "body": body}

    # -- routes --------------------------------------------------------------------------------------
    async def _request_bytes(self, path, **kwargs):
        self.sent.append(("GET", path, None))
        match = re.fullmatch(r"/composition/monitors/(\d+)/snapshot\.(jpg|png)", path)
        if match and int(match[1]) in {m["id"] for m in MONITORS}:
            return {"ok": True, "status_code": 200, "content_type": "image/jpeg" if match[2] == "jpg" else "image/png", "content": JPEG}
        return {"ok": False, "status_code": 404, "content_type": "text/plain", "content": b"not found"}

    async def _request(self, method, path, body=None, **kwargs):
        self.sent.append((method, path, body))
        if method == "GET":
            return self._get(path)
        if path == "/composition/action":
            stack, other = (self.undo_stack, self.redo_stack) if body == "undo" else (self.redo_stack, self.undo_stack)
            if body not in ("undo", "redo"):
                return self._reply(400, "Invalid action")
            if not stack:
                return self._reply(412, f"Nothing to {body}")
            other.append(stack.pop())
            return self._reply(200, other[-1])
        if path.endswith("/phase-source"):
            self.phase = {"phase_source": body["phase_source"], "dial": body.get("dial")}
            return self._reply(204)
        if path == "/composition/clips/swap":
            first, second = (self._clip(ref) for ref in body)
            if first is None or second is None:
                return self._reply(400, "Unknown clip URL")
            if first is second:
                raise ArenaWouldHang("swap of a clip with itself")
            snapshot = dict(first)
            first.update(second)
            second.update(snapshot)
            return self._reply(204)
        if path == "/composition/columns/swap":
            a, b = (self._column_index(ref) for ref in body)
            if a == b:
                raise ArenaWouldHang("swap of a column with itself")
            self.columns[a], self.columns[b] = self.columns[b], self.columns[a]
            return self._reply(204)
        if match := re.fullmatch(r"/composition/columns/(\d+)/insert-move", path):
            target, source = int(match[1]) - 1, self._column_index(body)
            if target >= len(self.columns):
                return self._reply(404)
            if target in (source, source + 1):
                self.columns.insert(target, 300 + len(self.columns))  # Arena leaves a stray column on a no-op
                return self._reply(204)
            column = self.columns[source]
            self.columns.insert(target, column)
            self.columns.pop(source if target > source else source + 1)
            return self._reply(204)
        if match := re.fullmatch(r"(/composition/layers/(?:by-id/\d+|\d+))/move", path):
            source = self._layer_index(match[1])
            target = len(self.layers) if not body else self._layer_index(body)
            if target in (source, source + 1):
                raise ArenaWouldHang("layer move that changes nothing")
            layer = self.layers[source]
            self.layers.insert(target, layer)
            self.layers.pop(source if target > source else source + 1)
            return self._reply(204)
        if re.fullmatch(r"/composition/layergroups/\d+/move-layer", path):
            return self._reply(204 if isinstance(body, str) else 400, None if isinstance(body, str) else "Unknown object URL")
        if match := re.fullmatch(r"/composition/layers/(\d+)/remove-from-group", path):
            return self._reply(412, "canceled") if match[1] == "3" else self._reply(204)
        if match := re.fullmatch(r"(/composition/layers/\d+/clips/\d+)/merge", path):
            target, source = self._clip(match[1]), self._clip(body["source"])
            target["name"] = source["name"]
            if body["clear_source"]:
                source.update(name="", video=[], audio=[])
            return self._reply(204)
        if match := re.fullmatch(r"(/composition/layers/\d+/clips/\d+)/copy-effects", path):
            target, source = self._clip(match[1]), self._clip(body)
            if source is None:
                return self._reply(400, "Unknown source URL")
            target["video"] = target["video"] + [name for name in source["video"] if name != "Transform"]
            target["audio"] = target["audio"] + source["audio"]
            return self._reply(204)
        return self._reply(404)

    def _get(self, path):
        if path == "/composition":
            return self._reply(200, {
                "layers": [
                    {"id": layer["id"], "name": {"value": f"Layer {layer['id'] - 100}"}, "video": {"opacity": {"id": 7000 + layer["id"], "valuetype": "ParamRange", "value": 1.0}},
                     "clips": [self._clip_body(clip) for clip in layer["clips"]]}
                    for layer in self.layers
                ],
                "columns": [{"id": column, "name": {"value": f"Column {column - 200}"}} for column in self.columns],
                "layergroups": [],
            })
        if path == "/composition/monitors":
            return self._reply(200, [dict(m) for m in MONITORS])
        if match := re.fullmatch(r"/composition/layers/(\d+)", path):
            layer = self.layers[int(match[1]) - 1]
            return self._reply(200, {"id": layer["id"], "video": {"opacity": {"id": 7000 + layer["id"], "valuetype": "ParamRange", "value": 1.0}}})
        if clip := self._clip(path):
            return self._reply(200, self._clip_body(clip))
        if path.endswith("/phase-source"):
            body = dict(self.phase)
            if body["phase_source"] != "static":
                body["parameters"] = {"Speed": {"id": 8001, "valuetype": "ParamRange", "value": 1.0}}
            # Arena 7.29.0 sends this JSON without a content type, so the client hands it over as text.
            return self._reply(200, json.dumps(body))
        return self._reply(404)


@pytest.fixture
def arena():
    fake = FakeArena()
    with patch("resolume_mcp.server._client", return_value=fake):
        yield fake


@pytest.fixture(autouse=True)
def _no_reread_delay(monkeypatch):
    monkeypatch.setattr("resolume_mcp.server._REREAD_DELAY_S", 0)


# -- client ------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_request_bytes_returns_the_raw_image():
    client = ResolumeClient(ResolumeConfig())
    response = MagicMock(status_code=200, is_success=True, content=JPEG, headers={"content-type": "image/jpeg"})
    async_client = MagicMock()
    async_client.get = AsyncMock(return_value=response)
    async_client.__aenter__ = AsyncMock(return_value=async_client)
    async_client.__aexit__ = AsyncMock(return_value=False)

    with patch("resolume_mcp.client.httpx.AsyncClient", return_value=async_client):
        result = await client.request_bytes("/composition/monitors/1/snapshot.jpg")

    async_client.get.assert_awaited_once_with("http://127.0.0.1:8080/api/v1/composition/monitors/1/snapshot.jpg")
    assert result == {
        "path": "/api/v1/composition/monitors/1/snapshot.jpg",
        "status_code": 200,
        "ok": True,
        "content_type": "image/jpeg",
        "content": JPEG,
    }


@pytest.mark.asyncio
async def test_request_bytes_names_the_url_when_resolume_is_unreachable():
    from resolume_mcp.client import ResolumeConnectionError

    client = ResolumeClient(ResolumeConfig())
    async_client = MagicMock()
    async_client.get = AsyncMock(side_effect=httpx.ConnectError("refused"))
    async_client.__aenter__ = AsyncMock(return_value=async_client)
    async_client.__aexit__ = AsyncMock(return_value=False)

    with patch("resolume_mcp.client.httpx.AsyncClient", return_value=async_client), pytest.raises(ResolumeConnectionError, match="127.0.0.1:8080"):
        await client.request_bytes("/composition/monitors/1/snapshot.jpg")


# -- monitors ----------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_monitors(arena):
    payload = json.loads(await server.list_monitors())
    assert [m["name"] for m in payload["body"]] == ["Composition", "Preview", "Layer 3"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("monitor", "expected_id"), [("Composition", 1), ("layer 3", 805306368), ("2", 2)])
async def test_get_monitor_snapshot_returns_the_image_inline(arena, monitor, expected_id):
    info_text, image = await server.get_monitor_snapshot(monitor)

    info = json.loads(info_text)
    assert info["monitor_id"] == expected_id
    assert info["content_type"] == "image/jpeg"
    assert info["bytes"] == len(JPEG)
    assert info["saved_path"] is None
    assert isinstance(image, Image)
    assert image.data == JPEG
    assert ("GET", f"/composition/monitors/{expected_id}/snapshot.jpg", None) in arena.sent


@pytest.mark.asyncio
async def test_get_monitor_snapshot_reaches_the_client_as_image_content(arena):
    result = await server.mcp.call_tool("get_monitor_snapshot", {"monitor": "Composition", "image_format": "png"})
    blocks = result[0] if isinstance(result, tuple) else result
    images = [block for block in blocks if isinstance(block, ImageContent)]
    assert len(images) == 1
    assert images[0].mimeType == "image/png"


@pytest.mark.asyncio
async def test_get_monitor_snapshot_unknown_monitor_lists_the_names(arena):
    with pytest.raises(ValueError, match="Composition, Preview, Layer 3"):
        await server.get_monitor_snapshot("Screen 9")
    arena.request_bytes.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_monitor_snapshot_rejects_other_formats(arena):
    with pytest.raises(ValueError, match="jpg or png"):
        await server.get_monitor_snapshot("Composition", image_format="gif")


@pytest.mark.asyncio
async def test_get_monitor_snapshot_save_writes_into_the_snapshot_folder(arena, tmp_path, monkeypatch):
    monkeypatch.setattr("resolume_mcp.server._snapshot_dir", lambda: tmp_path / "shots")

    info_text, image = await server.get_monitor_snapshot("Composition", save=True)

    saved = list((tmp_path / "shots").glob("monitor-1-*.jpg"))
    assert len(saved) == 1
    assert saved[0].read_bytes() == JPEG
    assert json.loads(info_text)["saved_path"] == str(saved[0])
    assert image.data == JPEG


@pytest.mark.asyncio
async def test_get_monitor_snapshot_too_large_to_inline_is_saved_instead(arena, tmp_path, monkeypatch):
    monkeypatch.setattr("resolume_mcp.server._SNAPSHOT_INLINE_MAX_BYTES", 4)
    monkeypatch.setattr("resolume_mcp.server._snapshot_dir", lambda: tmp_path)

    result = await server.get_monitor_snapshot("Composition")

    assert isinstance(result, str)
    info = json.loads(result)
    assert info["inline"] is False
    saved = list(tmp_path.glob("monitor-1-*.jpg"))
    assert [str(path) for path in saved] == [info["saved_path"]]
    assert saved[0].read_bytes() == JPEG
    assert "too large" in info["note"]


# -- undo / redo -------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["undo", "redo"])
async def test_undo_and_redo_need_confirmation(arena, tool_name):
    payload = json.loads(await getattr(server, tool_name)())
    assert payload["requires_confirmation"] is True
    assert arena.writes() == []


@pytest.mark.asyncio
async def test_undo_reports_what_arena_undid(arena):
    payload = json.loads(await server.undo(confirm_destructive=True))

    assert arena.writes() == [("POST", "/composition/action", "undo")]
    assert payload["done"] is True
    assert payload["description"] == "Add Column"


@pytest.mark.asyncio
async def test_redo_with_nothing_to_redo_is_reported_not_raised(arena):
    payload = json.loads(await server.redo(confirm_destructive=True))

    assert payload["done"] is False
    assert payload["description"] is None
    assert payload["note"] == "Nothing to redo"


@pytest.mark.parametrize("path", ["/composition/action", "/api/v1/composition/action", "/composition/layers/1/clips/2/merge", "/composition/clips/selected/merge"])
def test_generic_gate_covers_undo_and_merge(path):
    assert _destructive_reason("post", path)


# -- parameter animation -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_parameter_animation_resolves_the_parameter_id(arena):
    payload = json.loads(await server.get_parameter_animation("/composition/layers/3", "video/opacity"))

    assert ("GET", "/parameter/by-id/7103/phase-source", None) in arena.sent
    assert payload["parameter_id"] == 7103
    assert payload["phase_source"] == "static"


@pytest.mark.asyncio
async def test_set_parameter_animation_sets_and_reads_back(arena):
    payload = json.loads(await server.set_parameter_animation("/composition/layers/3", "video/opacity", "bpm_sync"))

    assert arena.writes() == [("PUT", "/parameter/by-id/7103/phase-source", {"phase_source": "bpm_sync"})]
    assert payload["phase_source_before"] == "static"
    assert payload["phase_source"] == "bpm_sync"
    assert payload["applied"] is True
    assert payload["parameters"]["Speed"]["id"] == 8001


@pytest.mark.asyncio
async def test_set_parameter_animation_dashboard_needs_a_dial(arena):
    with pytest.raises(ValueError, match="dial"):
        await server.set_parameter_animation("/composition/layers/3", "video/opacity", "dashboard")
    assert arena.writes() == []

    await server.set_parameter_animation("/composition/layers/3", "video/opacity", "dashboard", dial=3)
    assert arena.writes() == [("PUT", "/parameter/by-id/7103/phase-source", {"phase_source": "dashboard", "dial": 3})]


@pytest.mark.asyncio
async def test_set_parameter_animation_rejects_unknown_sources(arena):
    with pytest.raises(ValueError, match="bpm_sync"):
        await server.set_parameter_animation("/composition/layers/3", "video/opacity", "wobble")
    assert arena.writes() == []


# -- swap --------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_swap_clips(arena):
    payload = json.loads(await server.swap_clips(1, 1, 2, 3))

    assert arena.writes() == [("POST", "/composition/clips/swap", ["/composition/layers/1/clips/1", "/composition/layers/2/clips/3"])]
    assert payload["before"] == ["L1C1", ""]
    assert payload["after"] == ["", "L1C1"]
    assert payload["swapped"] is True


@pytest.mark.asyncio
async def test_swap_clips_rejects_the_same_slot(arena):
    with pytest.raises(ValueError, match="same clip"):
        await server.swap_clips(2, 2, 2, 2)
    assert arena.writes() == []


@pytest.mark.asyncio
async def test_swap_columns(arena):
    payload = json.loads(await server.swap_columns(1, 4))

    assert arena.column_order() == [4, 2, 3, 1, 5]
    assert payload["swapped"] is True


@pytest.mark.asyncio
async def test_swap_columns_rejects_the_same_column(arena):
    with pytest.raises(ValueError, match="same column"):
        await server.swap_columns(3, 3)
    assert arena.writes() == []


# -- move --------------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("column_index", "to_index", "expected"),
    [
        (1, 3, [2, 3, 1, 4, 5]),
        (4, 2, [1, 4, 2, 3, 5]),
        (5, 1, [5, 1, 2, 3, 4]),
        (2, 4, [1, 3, 4, 2, 5]),
        (2, 5, [1, 3, 4, 5, 2]),
        (4, 5, [1, 2, 3, 5, 4]),
        (1, 5, [2, 3, 4, 5, 1]),
    ],
)
async def test_move_column_lands_on_the_target_without_strays(arena, column_index, to_index, expected):
    payload = json.loads(await server.move_column(column_index, to_index))

    assert arena.column_order() == expected
    assert payload["moved"] is True
    assert payload["column_count_after"] == 5


@pytest.mark.asyncio
async def test_move_column_already_in_place_sends_nothing(arena):
    payload = json.loads(await server.move_column(3, 3))
    assert arena.writes() == []
    assert payload["moved"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("column_index", "to_index"), [(0, 2), (6, 1), (2, 6), (2, 0)])
async def test_move_column_rejects_out_of_range(arena, column_index, to_index):
    with pytest.raises(ValueError, match="1-based"):
        await server.move_column(column_index, to_index)
    assert arena.writes() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("layer_index", "to_index", "expected"),
    [(1, 2, [2, 1, 3]), (1, 3, [2, 3, 1]), (3, 1, [3, 1, 2]), (2, 3, [1, 3, 2]), (3, 2, [1, 3, 2]), (2, 1, [2, 1, 3])],
)
async def test_move_layer_lands_on_the_target(arena, layer_index, to_index, expected):
    payload = json.loads(await server.move_layer(layer_index, to_index))

    assert arena.layer_order() == expected
    assert payload["moved"] is True
    assert payload["layers_after"] == [f"Layer {n}" for n in expected]
    assert payload["order_after"] == expected


@pytest.mark.asyncio
async def test_move_layer_already_in_place_sends_nothing(arena):
    payload = json.loads(await server.move_layer(2, 2))
    assert arena.writes() == []
    assert payload["moved"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("layer_index", "to_index"), [(0, 1), (4, 1), (1, 4), (1, 0)])
async def test_move_layer_rejects_out_of_range(arena, layer_index, to_index):
    with pytest.raises(ValueError, match="1-based"):
        await server.move_layer(layer_index, to_index)
    assert arena.writes() == []


@pytest.mark.asyncio
async def test_move_layer_to_group_sends_the_layer_path_as_text(arena):
    payload = json.loads(await server.move_layer_to_group(1, 2))

    assert arena.writes() == [("POST", "/composition/layergroups/1/move-layer", "/composition/layers/2")]
    assert payload["ok"] is True


@pytest.mark.asyncio
async def test_remove_layer_from_group(arena):
    payload = json.loads(await server.remove_layer_from_group(2))
    assert arena.writes() == [("POST", "/composition/layers/2/remove-from-group", None)]
    assert payload["ok"] is True


@pytest.mark.asyncio
async def test_remove_layer_from_group_explains_a_layer_that_is_not_grouped(arena):
    payload = json.loads(await server.remove_layer_from_group(3))
    assert payload["ok"] is False
    assert "not in a group" in payload["note"]


# -- merge / copy effects ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_merge_clip_needs_confirmation(arena):
    payload = json.loads(await server.merge_clip(1, 1, 2, 2))
    assert payload["requires_confirmation"] is True
    assert arena.writes() == []


@pytest.mark.asyncio
async def test_merge_clip(arena):
    payload = json.loads(await server.merge_clip(1, 1, 2, 2, clear_source=True, confirm_destructive=True))

    assert arena.writes() == [("POST", "/composition/layers/1/clips/1/merge", {"source": "/composition/layers/2/clips/2", "clear_source": True})]
    assert payload["target_before"] == "L1C1"
    assert payload["target_after"] == "L2C2"
    assert payload["source_after"] == ""


@pytest.mark.asyncio
async def test_merge_clip_rejects_merging_a_clip_into_itself(arena):
    with pytest.raises(ValueError, match="itself"):
        await server.merge_clip(1, 1, 1, 1, confirm_destructive=True)
    assert arena.writes() == []


@pytest.mark.asyncio
async def test_copy_effects_appends_the_source_effects(arena):
    arena.layers[0]["clips"][0]["video"] = ["Transform", "HueRotate", "Blow"]
    arena.layers[1]["clips"][1]["video"] = ["Transform", "InvertRGB"]

    payload = json.loads(await server.copy_effects("clip", "clip", layer_index=2, clip_index=2, source_layer_index=1, source_clip_index=1))

    assert arena.writes() == [("POST", "/composition/layers/2/clips/2/copy-effects", "/composition/layers/1/clips/1")]
    assert payload["video_effects_before"] == ["Transform", "InvertRGB"]
    assert payload["video_effects_after"] == ["Transform", "InvertRGB", "HueRotate", "Blow"]
    assert payload["added"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("source_scope", ["selected-clip", "selected-layer", "selected-group"])
async def test_copy_effects_rejects_a_selected_source(arena, source_scope):
    with pytest.raises(ValueError, match="selected"):
        await server.copy_effects("clip", source_scope, layer_index=2, clip_index=2)
    assert arena.writes() == []


@pytest.mark.asyncio
async def test_copy_effects_rejects_copying_onto_itself(arena):
    with pytest.raises(ValueError, match="itself"):
        await server.copy_effects("clip", "clip", layer_index=1, clip_index=1, source_layer_index=1, source_clip_index=1)
    assert arena.writes() == []


# -- audio effect order ------------------------------------------------------------------------------


@pytest.mark.asyncio
@patch("resolume_mcp.server._client")
async def test_move_audio_effect_uses_the_audio_chain(mock_client_factory):
    effects = [{"id": 20, "name": "Bitcrusher"}, {"id": 21, "name": "Distortion"}, {"id": 22, "name": "EQ-3"}]

    async def request(method, path, body=None, **kwargs):
        if method == "GET":
            return {"ok": True, "status_code": 200, "body": {"video": {"effects": [{"id": 1, "name": "Transform"}]}, "audio": {"effects": [dict(e) for e in effects]}}}
        assert (path, body) == ("/composition/layers/3/effects/audio/move", "/effects/by-id/20")
        effects.append(effects.pop(0))
        return {"ok": True, "status_code": 204}

    fake = MagicMock()
    fake.request = AsyncMock(side_effect=request)
    mock_client_factory.return_value = fake

    payload = json.loads(await server.move_audio_effect("layer", 1, layer_index=3))

    assert payload["effects_after"] == ["Distortion", "EQ-3", "Bitcrusher"]
    assert payload["moved"] is True


# -- registration ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_new_tools_are_registered_with_the_right_annotations():
    tools = {tool.name: tool for tool in await server.mcp.list_tools()}
    read_only = {"list_monitors", "get_monitor_snapshot", "get_parameter_animation"}
    destructive = {"undo", "redo", "merge_clip"}
    write = {"set_parameter_animation", "swap_clips", "swap_columns", "move_column", "move_layer", "move_layer_to_group", "remove_layer_from_group", "copy_effects", "move_audio_effect"}

    for name in read_only | destructive | write:
        assert name in tools, name
    assert all(tools[name].annotations.readOnlyHint for name in read_only)
    assert all(tools[name].annotations.destructiveHint for name in destructive)
    assert not any(tools[name].annotations.readOnlyHint or tools[name].annotations.destructiveHint for name in write)

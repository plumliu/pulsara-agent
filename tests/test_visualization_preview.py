from __future__ import annotations

import asyncio
import base64
from hashlib import sha256
from time import monotonic
from unittest.mock import AsyncMock

import pytest

from pulsara_agent.desktop_app.visualization_preview import VisualizationPreviews
from pulsara_agent.conversation_kernel.visualization_screenshot import VisualizationScreenshotOwner


class Bridge:
    def __init__(self, content=b'<h1>Chart</h1>'):
        self.content = content
        self.calls = []
        self.denied = False

    async def read_content(self, connection, body):
        self.calls.append((connection, body))
        if self.denied:
            return {'error': {'code': 'OWNER_MISSING'}}
        offset = body['offset_bytes']
        part = self.content[offset:offset + min(7, body['limit_bytes'])]
        return {'content': {'digest': 'sha256:' + sha256(self.content).hexdigest(),
            'complete_size': len(self.content), 'offset_bytes': offset, 'media_type': 'text/html', 'codec': 'utf-8',
            'content': base64.b64encode(part).decode(), 'complete': offset + len(part) == len(self.content)}}


def target(bridge):
    return {'entry_id': 'entry:2sznqhykjyk6in3xlwrxfuvbze', 'ordinal': 0, 'digest': 'sha256:' + sha256(bridge.content).hexdigest(), 'size': len(bridge.content)}


def test_thumbnail_uses_exact_owner_chunks_and_checks_owner_after_render():
    async def run():
        bridge = Bridge()
        owner = VisualizationPreviews(bridge)
        owner.screenshots.render = AsyncMock(return_value=b'PNG')
        assert await owner.read('connection', target(bridge)) == {'image': 'data:image/png;base64,UE5H'}
        assert owner.screenshots.render.call_args.args == (bridge.content,)
        assert owner.screenshots.render.call_args.kwargs['thumbnail'] is True
        assert bridge.calls[-1][1]['limit_bytes'] == 1
        assert all(call[1]['visualization_ordinal'] == 0 for call in bridge.calls)
        async def revoked(*args, **kwargs):
            bridge.denied = True
            return b'PNG'
        owner.screenshots.render = revoked
        with pytest.raises(ValueError):
            await owner.read('connection', target(bridge))
        assert bridge.denied
        assert bridge.calls[-1] == ('connection', {
            'entry_id': target(bridge)['entry_id'], 'visualization_ordinal': 0,
            'offset_bytes': 0, 'limit_bytes': 1,
        })
        await owner.aclose()
    asyncio.run(run())


@pytest.mark.parametrize('mutation', [dict(ordinal=-1), dict(ordinal=True), dict(size=0), dict(digest='sha256:bad'), dict(size=999), dict(entry_id='')])
def test_invalid_reference_never_starts_browser(mutation):
    async def run():
        bridge = Bridge()
        owner = VisualizationPreviews(bridge)
        owner.screenshots.render = AsyncMock()
        with pytest.raises(ValueError):
            await owner.read('connection', target(bridge) | mutation)
        owner.screenshots.render.assert_not_called()
        await owner.aclose()
    asyncio.run(run())


def test_thumbnail_browser_slot_serializes_and_does_not_reject_more_work():
    async def run():
        bridge = Bridge()
        owner = VisualizationPreviews(bridge)
        active = 0
        peak = 0
        completed = 0
        async def screenshot(*args, **kwargs):
            nonlocal active, peak, completed
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(.002)
            active -= 1
            completed += 1
            return b'PNG'
        owner.screenshots.render = screenshot
        await asyncio.gather(*(owner.read('connection', target(bridge)) for _ in range(100)))
        assert peak == 1 and completed == 100
        await owner.aclose()
    asyncio.run(run())


def test_real_thumbnail_keeps_aspect_and_owner_cancellation_reaps_process():
    async def run():
        from io import BytesIO
        from PIL import Image
        owner = VisualizationScreenshotOwner()
        try:
            result = await owner.render(b'<main pulsara-viz-root style="width:400px;height:100px;background:orange">Test</main>', deadline_monotonic=monotonic()+20, thumbnail=True)
            image = Image.open(BytesIO(result))
            assert image.size == (320, 80)
            pending = asyncio.create_task(owner.render(b'<script>while(true){}</script>', deadline_monotonic=monotonic()+20, thumbnail=True))
            while not owner._processes:
                await asyncio.sleep(.01)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert not owner._processes
        finally:
            await owner.aclose()
    asyncio.run(run())


def test_disconnected_queued_thumbnail_does_not_start_a_browser():
    async def run():
        bridge = Bridge()
        owner = VisualizationPreviews(bridge)
        owner.screenshots.render = AsyncMock()
        with pytest.raises(asyncio.CancelledError):
            await owner.read('connection', target(bridge), cancelled=lambda: True)
        assert not bridge.calls
        owner.screenshots.render.assert_not_called()
        await owner.aclose()
    asyncio.run(run())


def test_thumbnail_http_origin_boundary_and_canonical_response(tmp_path):
    from aiohttp import ClientSession
    from pulsara_agent.desktop_app.http_server import LocalHttpServer
    from tests.test_desktop_http_surface import _Sessions, _model_server_dependencies

    async def run():
        (tmp_path / 'index.html').write_text('Pulsara')
        bridge = Bridge()
        server = LocalHttpServer(sessions=_Sessions(), bridge=bridge, static_root=tmp_path,
            requested_port=0, is_ready=lambda: True, is_draining=lambda: False,
            **_model_server_dependencies())
        renderer = AsyncMock(return_value=b'PNG')
        server._visualization_previews.screenshots.render = renderer
        await server.start()
        try:
            async with ClientSession() as client:
                url = server.origin + '/api/connections/test/visualization-thumbnail'
                async with client.post(url, json=target(bridge), headers={'Origin':'https://other.invalid'}) as response:
                    assert response.status == 403
                renderer.assert_not_awaited()
                async with client.post(url, json=target(bridge), headers={'Origin':server.origin}) as response:
                    assert response.status == 200
                    assert (await response.json())['image'] == 'data:image/png;base64,UE5H'
                bridge.denied = True
                async with client.post(url, json=target(bridge), headers={'Origin':server.origin}) as response:
                    assert response.status == 400
                assert renderer.await_count == 1
        finally:
            await server.aclose()
    asyncio.run(run())


def test_video_reference_never_enters_html_screenshot_worker():
    async def run():
        bridge = Bridge(b'{"path":"/project/demo.mp4"}')
        original = bridge.read_content
        async def read(*args):
            result = await original(*args)
            result['content']['media_type'] = 'application/vnd.pulsara.video-reference+json'
            return result
        bridge.read_content = read
        owner = VisualizationPreviews(bridge)
        owner.screenshots.render = AsyncMock()
        try:
            with pytest.raises(ValueError):
                await owner.read('connection', target(bridge))
            assert len(bridge.calls) == 1 and bridge.calls[0][1]['offset_bytes'] == 0
            owner.screenshots.render.assert_not_called()
        finally:
            await owner.aclose()
    asyncio.run(run())


def test_snapshot_thumbnail_binds_current_media_and_releases_directory_on_failure(tmp_path):
    async def run():
        from pulsara_agent.conversation_kernel.visualization import VISUALIZATION_HTML_SNAPSHOT_MEDIA_TYPE
        from pulsara_agent.primitives.context import canonical_json_bytes
        from tests.test_session_file_preview import bridge_for
        from pulsara_agent.desktop_app.file_preview import FilePreviewError
        files = bridge_for(tmp_path.resolve())
        bridge = Bridge(canonical_json_bytes({'path':str(tmp_path.resolve()/'one/gallery.html'), 'html':'<h1>saved</h1>'}))
        original = bridge.read_content
        async def read(connection, body):
            result = await original(connection, body)
            result['content']['media_type'] = VISUALIZATION_HTML_SNAPSHOT_MEDIA_TYPE
            return result
        files.read_content = read
        owner = VisualizationPreviews(files, lambda:'http://127.0.0.1:8080')
        tokens = []
        failure = ValueError('screenshot failed')
        async def screenshot(html, **kwargs):
            token = kwargs['resource_prefix'].split('/')[-3]
            tokens.append(token)
            assert (await files.require_file_preview('one', token)).resources_only
            assert b'<h1>saved</h1>' in html
            raise failure
        owner.screenshots.render = screenshot
        try:
            with pytest.raises(ValueError) as raised:
                await owner.read('one', target(bridge))
            assert raised.value is failure
            with pytest.raises(FilePreviewError) as expired:
                await files.require_file_preview('one', tokens[0])
            assert expired.value.code == 'PREVIEW_EXPIRED'
        finally:
            await owner.aclose()
            await files.aclose()
    asyncio.run(run())

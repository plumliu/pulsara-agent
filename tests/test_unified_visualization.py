"""Frozen unified visualization contract: publication, shared reads and recovery."""

import asyncio
from datetime import datetime, timezone
from dataclasses import replace
from time import monotonic

import pytest
from psycopg.rows import dict_row

from pulsara_agent.identity import random_id
from pulsara_agent.conversation_kernel.contracts import InlineContent
from pulsara_agent.conversation_kernel.repository import (
    AssistantTextBlock,
    ConversationKernelConflict,
)
from pulsara_agent.conversation_kernel.visualization import (
    FrozenVisualizationOccurrence,
    VisualizationOccurrenceState,
    materialize_visualizations,
)
from pulsara_agent.conversation_kernel.prompt_storage import (
    PostgresCanonicalImageReferenceReadPort,
    CanonicalImageReferenceUnavailable,
)
from pulsara_agent.conversation_kernel.io import KernelSessionIO
from pulsara_agent.conversation_kernel.image_validation import HostPromptImageValidator
from pulsara_agent.conversation_kernel.session_content import (
    SessionContentQuery,
)
from pulsara_agent.conversation_kernel.history_projection import (
    canonical_history_message,
)
from pulsara_agent.ports.session_content import SessionContentRange
from pulsara_agent.llm.input import FrozenPromptContent, HISTORICAL_IMAGE_MARKER
from pulsara_agent.storage.postgres_connection_provider import PostgresConnectionLane
from pulsara_agent.terminal_protocol.canonical_v3 import CanonicalProtocolReader
from pulsara_agent.terminal_protocol.v3_gateway import TerminalKernelProtocolServer
from pulsara_agent.terminal_protocol.generated_v3 import terminal_kernel_v3_pb2 as wire
from tests.test_kernel_image_input_k2_postgres import (
    _repository,
    _bound_session,
    _workspace,
    _image,
    _png,
    _direct_intent,
    _rows,
)
from tests.test_conversation_fork import assert_session_aggregate_deleted, fork


def test_async_preparation_mixed_sources_neutrality_and_timeout(tmp_path):
    async def run():
        io = KernelSessionIO()
        validator = HostPromptImageValidator()
        image = _image()

        class Reader:
            def read_image(self, **kwargs):
                assert kwargs["image_ref"] == image.image_ref
                return image

        (tmp_path / "chart.html").write_text("<h1>chart</h1>")
        (tmp_path / "plot.png").write_bytes(_png())

        async def prepare(body, **kwargs):
            return await materialize_visualizations(
                body,
                lambda x: (tmp_path / x).resolve(),
                io=io,
                validator=validator,
                image_reader=Reader(),
                deadline_monotonic=monotonic() + 20,
                **kwargs,
            )

        try:
            result = await prepare(
                f"```pulsara-viz\nchart.html\nplot.png\n{image.image_ref}\n./plot.png\nmissing.png\nsha256:abcd\nimage:abcd\n```"
            )
            assert [x.state for x in result] == ["READY"] * 4 + ["FAILED"] * 3
            assert result[0].html == b"<h1>chart</h1>"
            assert result[1].image == result[2].image == result[3].image == image
            assert result[1].image is result[3].image
            (tmp_path / "plot.png").unlink()
            assert result[1].image.immutable_bytes == _png()

            # Classify the requested path, not the symlink target. A non-HTML
            # alias must not inherit an HTML result from the preparation cache.
            (tmp_path / "document").write_text("<h1>linked</h1>")
            (tmp_path / "linked.html").symlink_to(tmp_path / "document")
            (tmp_path / "alias.png").symlink_to(tmp_path / "chart.html")
            linked = await prepare(
                "```pulsara-viz\nlinked.html\nchart.html\nalias.png\n```"
            )
            assert linked[0].html == b"<h1>linked</h1>"
            assert linked[1].html == b"<h1>chart</h1>"
            assert linked[2].state is VisualizationOccurrenceState.FAILED

            # SVG has a code-fence/HTML route, not a raw image-file publication
            # route. The separate view_image SVG reader remains supported.
            svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><rect width="20" height="20"/></svg>'
            (tmp_path / "diagram.svg").write_text(svg)
            (tmp_path / "diagram.html").write_text(f"<main>{svg}</main>")
            vectors = await prepare("```pulsara-viz\ndiagram.svg\ndiagram.html\n```")
            assert vectors[0].state is VisualizationOccurrenceState.FAILED
            assert vectors[0].failure_code == "IMAGE_DECODE_FAILED"
            assert vectors[1].state is VisualizationOccurrenceState.READY
            assert vectors[1].html == f"<main>{svg}</main>".encode()
            assert await prepare(f"```svg\n{svg}\n```") == ()

            # A logical watchdog is never an ordinary missing-file item.
            timeout = TimeoutError("watchdog")

            class TimedIO:
                async def run(self, *args, **kwargs):
                    raise timeout

            with pytest.raises(TimeoutError) as raised:
                await materialize_visualizations(
                    "```pulsara-viz\nplot.png\n```",
                    lambda x: tmp_path / x,
                    io=TimedIO(),
                    validator=validator,
                    image_reader=None,
                    deadline_monotonic=monotonic() + 20,
                )
            assert raised.value is timeout
        finally:
            await validator.aclose()
            await io.aclose(deadline_monotonic=monotonic() + 20)

    asyncio.run(run())


@pytest.mark.postgres
def test_shared_publication_history_chunks_fork_and_gc(
    stage2_migrated_postgres_database, monkeypatch
):
    repo = _repository(stage2_migrated_postgres_database)
    a, aruntime, _ = _bound_session(repo)
    workspace = _workspace(repo, a)
    image = _image()
    _direct_intent(repo, a, aruntime, FrozenPromptContent((image,)))
    b, bruntime, _ = _bound_session(repo, workspace_id=workspace)
    intent, _ = _direct_intent(
        repo, b, bruntime, FrozenPromptContent.text("show saved image")
    )
    c, _, _ = _bound_session(repo)
    d, _, _ = _bound_session(repo, workspace_id=workspace)

    def reader(lease):
        return PostgresCanonicalImageReferenceReadPort(
            repo.connection_provider,
        )

    b_reader = reader(b)

    def read(port, lease, ws=workspace):
        return port.read_image(
            image_ref=image.image_ref,
            maximum_encoded_bytes=1 << 20,
            deadline_monotonic=monotonic() + 30,
        )

    assert read(b_reader, b) == image  # B does not own A's image.
    assert read(reader(c), c, _workspace(repo, c)) == image
    cut = repo.prepare_provider_input_cut(
        b.guard, turn_id=intent.turn_id, deadline_monotonic=monotonic() + 30
    )
    entry = random_id("entry")
    candidates = (
        FrozenVisualizationOccurrence(
            "chart.html", VisualizationOccurrenceState.READY, html=b"<h1>chart</h1>"
        ),
        FrozenVisualizationOccurrence(
            "图片", VisualizationOccurrenceState.READY, image=image
        ),
        FrozenVisualizationOccurrence(
            "again.png", VisualizationOccurrenceState.READY, image=image
        ),
        FrozenVisualizationOccurrence(
            "missing.png",
            VisualizationOccurrenceState.FAILED,
            failure_code="IMAGE_READ_FAILED",
            failure_detail="图片不可用",
        ),
    )
    submission = dict(
        cut=cut,
        entry_id=entry,
        blocks=(
            AssistantTextBlock(
                random_id("block"), InlineContent.from_bytes(b"Here is the image.")
            ),
        ),
        visualizations=candidates,
        complete_turn=True,
        occurred_at=datetime.now(timezone.utc),
        actor_id="model:test",
        deadline_monotonic=monotonic() + 30,
    )
    # A forced image identity collision rolls back the entire gallery, including
    # the preceding HTML occurrence and assistant message, without changing A.
    from pulsara_agent.conversation_kernel import blob as blob_module

    original_id = blob_module._blob_id
    conflicting = replace(image, immutable_bytes=_png(size=(8, 6)), width=8, height=6)
    with monkeypatch.context() as patch:
        patch.setattr(
            blob_module,
            "_blob_id",
            lambda *args, **kwargs: (
                image.image_ref if kwargs.get("image") else original_id(*args, **kwargs)
            ),
        )
        with pytest.raises(ConversationKernelConflict):
            repo.commit_assistant_message(
                b.guard,
                **{
                    **submission,
                    "visualizations": (
                        candidates[0],
                        replace(candidates[1], image=conflicting),
                    ),
                },
            )
    assert not _rows(
        repo, "SELECT id FROM pulsara_v3.transcript_entries WHERE id=%s", (entry,)
    )
    assert not _rows(
        repo,
        "SELECT ordinal FROM pulsara_v3.assistant_visualizations WHERE assistant_entry_id=%s",
        (entry,),
    )
    assert read(b_reader, b) == image
    repo.commit_assistant_message(b.guard, **submission)
    assert repo.confirm_assistant_message_winner(b.guard, **submission) is not None
    drifted = replace(candidates[1], image=replace(image, width=image.width + 1))
    with pytest.raises(ConversationKernelConflict):
        repo.confirm_assistant_message_winner(
            b.guard,
            **{
                **submission,
                "visualizations": (candidates[0], drifted, *candidates[2:]),
            },
        )
    protocol = CanonicalProtocolReader(repo.connection_provider)
    snapshot = protocol.snapshot(
        session_id=b.guard.session_id,
        maximum_entries=100,
        maximum_control_items=100,
        deadline_monotonic=monotonic() + 30,
    )
    saved = next(e for e in snapshot.entries if e.entry_id == entry).visualizations
    assert [x.state for x in saved] == ["READY", "READY", "READY", "FAILED"]
    assert (
        saved[1].image_ref == image.image_ref
        and saved[1].width == 7
        and saved[1].codec == "binary"
    )
    assert not saved[0].HasField("image_ref") and saved[0].media_type == "text/html"
    assert_session_aggregate_deleted(repo, a.guard)
    assert read(b_reader, b) == image  # Visualization alone now keeps it readable.
    # History reads canonical metadata only, and generated references are not lexical fields.
    session = _rows(
        repo, "SELECT * FROM pulsara_v3.sessions WHERE id=%s", (d.guard.session_id,)
    )[0]
    query = SessionContentQuery(
        repo,
        session_id=d.guard.session_id,
        memory_domain_id=session["memory_domain_id"],
    )

    def history(**kwargs):
        return query.invoke(
            "read_session_content",
            {
                "target": {"kind": "SESSION_ENTRY", "entry_id": entry},
                "limit": 1,
                **kwargs,
            },
            current_range=SessionContentRange(0),
            deadline_monotonic=monotonic() + 30,
        )

    with monkeypatch.context() as patch:
        patch.setattr(
            PostgresCanonicalImageReferenceReadPort,
            "read_image",
            lambda *a, **k: pytest.fail("history hydrated image"),
        )
        text = history().content[0].value["text"]
        assert text.count(HISTORICAL_IMAGE_MARKER) == 2
        assert image.image_ref not in text
        with repo.connection_provider.connection(
            lane=PostgresConnectionLane.MEMORY_QUERY,
            row_factory=dict_row,
            deadline_monotonic=monotonic() + 30,
        ) as conn:
            row = conn.execute(
                "SELECT * FROM pulsara_v3.transcript_entries WHERE id=%s", (entry,)
            ).fetchone()
            projected = canonical_history_message(conn, row)
            assert text == projected["text"]
            assert [field["text"] for field in projected["fields"]] == ["Here is the image."]
            spans = [text[start:end] for start, end in projected["atomic_ranges"]]
            assert len(spans) == len(set(spans)) == 2
            assert all(HISTORICAL_IMAGE_MARKER in span for span in spans)
            assert projected["body_ranges"] == [[0, len("Here is the image.")]]

    async def chunk(lease, offset, **fields):
        request = wire.ReadContentRequest(
            request_id="request:test",
            image_ref=image.image_ref,
            offset_bytes=offset,
            limit_bytes=20,
            **fields,
        )
        return await TerminalKernelProtocolServer.read_canonical_content(
            connection_provider=repo.connection_provider,
            protocol_reader=protocol,
            session_id=lease.guard.session_id,
            request=request,
        )

    first = asyncio.run(chunk(d, 0))
    assert (
        first.content.image_ref == image.image_ref
        and first.content.width == image.width
    )
    assert first.content.content == image.immutable_bytes[:20]
    invalid = asyncio.run(chunk(d, 0, visualization_ordinal=1))
    assert invalid.error.stable_code == "CONTENT_TARGET_INVALID"
    child = fork(repo, b.guard.session_id, entry)
    assert child.created
    child_entry = _rows(
        repo,
        "SELECT assistant_entry_id FROM pulsara_v3.assistant_visualizations WHERE session_id=%s AND ordinal=1",
        (child.child_session_id,),
    )[0]["assistant_entry_id"]
    assert (
        protocol.resolve_content_reference(
            session_id=child.child_session_id,
            entry_id=child_entry,
            visualization_ordinal=1,
            deadline_monotonic=monotonic() + 30,
        )["image_ref"]
        == image.image_ref
    )
    assert_session_aggregate_deleted(repo, b.guard)
    assert read(b_reader, b) == image
    assert read(reader(d), d) == image
    # Removing the remaining owner leaves neither a readable orphan nor a UI pin.
    with repo.connection_provider.connection(
        lane=PostgresConnectionLane.ARTIFACT,
        row_factory=dict_row,
        deadline_monotonic=monotonic() + 30,
    ) as conn:
        conn.execute(
            "DELETE FROM pulsara_v3.sessions WHERE id=%s", (child.child_session_id,)
        )
    # Removing references makes an asset collectible, not immediately unreadable.
    assert read(reader(d), d) == image
    from pulsara_agent.conversation_kernel.blob import _delete_orphans_in_connection

    with repo.connection_provider.connection(
        lane=PostgresConnectionLane.ARTIFACT,
        row_factory=dict_row,
        deadline_monotonic=monotonic() + 30,
    ) as conn:
        assert image.image_ref in _delete_orphans_in_connection(
            conn, grace_seconds=0, maximum_items=100
        )
    second = asyncio.run(chunk(d, 20))
    assert second.error.stable_code == "CONTENT_REFERENCE_MISSING"
    with pytest.raises(CanonicalImageReferenceUnavailable):
        read(reader(d), d)


def test_cold_image_content_target_is_exclusive():
    from types import SimpleNamespace
    from pulsara_agent.desktop_app.http_server import LocalHttpServer

    calls = []

    async def history(session, request, **kwargs):
        calls.append((session, request))
        return wire.ServerFrame(content=wire.CanonicalContentChunk(content=b"image"))

    server = SimpleNamespace(sessions=SimpleNamespace(history_content=history))
    image_ref = "image:" + "a" * 26
    result = asyncio.run(
        LocalHttpServer._cold_content(
            server, "session:caller", {"image_ref": image_ref}
        )
    )
    assert result["content"]["content"]
    assert calls[0][1].WhichOneof("target") == "image_ref"
    for extra in (
        {"entry_id": "entry:other"},
        {"queue_item_id": "queue:other"},
        {"image_ref_ordinal": 0},
        {"visualization_ordinal": 0},
        {"block_id": ""},
    ):
        with pytest.raises(ValueError):
            asyncio.run(
                LocalHttpServer._cold_content(
                    server, "session:caller", {"image_ref": image_ref, **extra}
                )
            )
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("suffix", "media_type"), [("MP4", "video"), ("mp3", "audio"), ("wav", "audio")]
)
def test_media_publication_freezes_only_absolute_reference(
    tmp_path, suffix, media_type
):
    import json
    from pulsara_agent.conversation_kernel.visualization import (
        VISUALIZATION_VIDEO_MEDIA_TYPE,
    )

    async def run():
        io = KernelSessionIO()
        path = tmp_path / f"demo.{suffix}"
        # Neither size nor video decoding is part of reference publication.
        with path.open("wb") as source:
            source.truncate(32 << 20)
        try:
            result = await materialize_visualizations(
                f"```pulsara-viz\nchart.html\ndemo.{suffix}\nmissing.webm\n```",
                lambda value: (tmp_path / value).resolve(),
                io=io,
                validator=None,
                image_reader=None,
                deadline_monotonic=monotonic() + 10,
            )
            assert [item.state for item in result] == ["FAILED", "READY", "FAILED"]
            video = result[1]
            assert (
                video.media_type
                == VISUALIZATION_VIDEO_MEDIA_TYPE.replace(
                    "video-reference", f"{media_type}-reference"
                )
                and video.codec == "utf-8"
            )
            assert json.loads(video.content) == {"path": str(path)}
            assert (
                len(video.content) < 1024 and video.html is None and video.image is None
            )
            path.unlink()
            assert json.loads(video.content) == {"path": str(path)}
        finally:
            await io.aclose(deadline_monotonic=monotonic() + 10)

    asyncio.run(run())


@pytest.mark.postgres
@pytest.mark.parametrize("kind", ["video", "audio"])
def test_media_reference_commit_confirm_protocol_read_and_fork(
    stage2_migrated_postgres_database, kind
):
    from pulsara_agent.conversation_kernel.visualization import (
        VISUALIZATION_VIDEO_MEDIA_TYPE,
    )
    from pulsara_agent.conversation_kernel.prompt_storage import _read_body

    repo = _repository(stage2_migrated_postgres_database)
    lease, runtime, _ = _bound_session(repo)
    workspace = _workspace(repo, lease)
    intent, _ = _direct_intent(
        repo, lease, runtime, FrozenPromptContent.text("show video")
    )
    cut = repo.prepare_provider_input_cut(
        lease.guard, turn_id=intent.turn_id, deadline_monotonic=monotonic() + 30
    )
    entry = random_id("entry")
    name = "demo.mp4" if kind == "video" else "demo.mp3"
    payload = ('{"path":"/project/' + name + '"}').encode()
    candidate = FrozenVisualizationOccurrence(
        name, VisualizationOccurrenceState.READY, **{kind: payload}
    )
    submission = dict(
        cut=cut,
        entry_id=entry,
        blocks=(
            AssistantTextBlock(
                random_id("block"),
                InlineContent.from_bytes(
                    f"```pulsara-viz\n/project/{name}\n```".encode()
                ),
            ),
        ),
        visualizations=(candidate,),
        complete_turn=True,
        occurred_at=datetime.now(timezone.utc),
        actor_id="model:test",
        deadline_monotonic=monotonic() + 30,
    )
    repo.commit_assistant_message(lease.guard, **submission)
    assert repo.confirm_assistant_message_winner(lease.guard, **submission) is not None
    child = fork(repo, lease.guard.session_id, entry)
    protocol = CanonicalProtocolReader(repo.connection_provider)
    child_entry = _rows(
        repo,
        "SELECT assistant_entry_id FROM pulsara_v3.assistant_visualizations WHERE session_id=%s AND ordinal=0",
        (child.child_session_id,),
    )[0]["assistant_entry_id"]
    for session_id, entry_id in (
        (lease.guard.session_id, entry),
        (child.child_session_id, child_entry),
    ):
        reference = protocol.resolve_content_reference(
            session_id=session_id,
            entry_id=entry_id,
            visualization_ordinal=0,
            deadline_monotonic=monotonic() + 30,
        )
        with repo.connection_provider.connection(
            lane=PostgresConnectionLane.ARTIFACT,
            row_factory=dict_row,
            deadline_monotonic=monotonic() + 30,
        ) as connection:
            assert (
                _read_body(
                    connection,
                    row=reference,
                    workspace_id=workspace,
                    expected_media_type=VISUALIZATION_VIDEO_MEDIA_TYPE.replace(
                        "video-reference", f"{kind}-reference"
                    ),
                    expected_codec="utf-8",
                )
                == payload
            )

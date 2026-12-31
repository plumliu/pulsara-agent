from __future__ import annotations
from tests.support.images import bound_test_image

import psycopg
from psycopg.rows import dict_row

import pytest

from pulsara_agent.conversation_kernel.blob import PostgresCanonicalBlobStore
from pulsara_agent.conversation_kernel.repository import ConversationKernelConflict
from pulsara_agent.llm.input import (
    FrozenPromptContent,
    LLMImagePart,
    LLMTextPart,
)
from pulsara_agent.model_input.contracts import (
    CanonicalInputOriginKind,
    FrozenProviderInputItem,
    FrozenProviderInputItemKind,
)
from pulsara_agent.conversation_kernel.prompt_content import freeze_canonical_prompt



def _image(payload: bytes = b"validated-image") -> LLMImagePart:
    return bound_test_image("image/png", payload, 1, 1)


def _mixed_content() -> FrozenPromptContent:
    return FrozenPromptContent(
        (LLMTextPart("before"), _image(), LLMTextPart("after"))
    )


def test_original_request_images_accept_agent_instruction():
    item = FrozenProviderInputItem(
        item_kind=FrozenProviderInputItemKind.USER,
        source_entry_id="entry:2b6xhmrsvzz7q4sgugd5cuq34a",
        source_entry_sequence=1,
        source_turn_id="turn:lm5ibydqxua377vt3bxuuqgvvu",
        input_origin=CanonicalInputOriginKind.AGENT_INSTRUCTION,
        content=_mixed_content().parts,
    )
    assert item.content == _mixed_content().parts


def test_canonical_expanded_bytes_counts_each_original_image_occurrence():
    image = _image()
    prompt = freeze_canonical_prompt(
        FrozenPromptContent((image, LLMTextPart("again"), image))
    )
    assert prompt.resource_quote.canonical_expanded_bytes == (
        len(prompt.body) + 2 * len(image.immutable_bytes)
    )
    assert prompt.resource_quote.image_occurrences == 2
    assert tuple(part.image for part in prompt.image_occurrences) == (image, image)


@pytest.mark.postgres
def test_blob_exact_read_guards_body_projection_with_expected_metadata(
    stage2_migrated_postgres_database,
) -> None:
    image = _image(b"small")
    projected = []

    def observe_projection(cursor):
        build_row = dict_row(cursor)

        def capture(values):
            row = build_row(values)
            projected.append(row["body"])
            return row

        return capture

    with psycopg.connect(
        stage2_migrated_postgres_database.runtime_dsn, row_factory=dict_row,
    ) as connection:
        PostgresCanonicalBlobStore.publish_in_connection(
            connection, workspace_id=None, validated_image=image,
            content=image.immutable_bytes, media_type=image.media_type, codec="binary",
        )
        expected = dict(
            blob_id=image.image_ref, expected_digest=image.content_digest,
            expected_size=len(image.immutable_bytes),
            expected_media_type=image.media_type, expected_codec="binary",
        )
        connection.row_factory = observe_projection
        read = PostgresCanonicalBlobStore.read_exact_in_connection
        assert read(connection, **expected) == image.immutable_bytes
        assert projected == [image.immutable_bytes]
        for mismatch in (
            dict(expected_digest=_image(b"other").content_digest),
            dict(expected_size=len(image.immutable_bytes) + 1),
            dict(expected_media_type="image/jpeg"),
            dict(expected_codec="utf-8"),
            dict(expected_workspace_id="workspace:wdl6b3mtrkghwnvjo4an3ekbau"),
        ):
            projected.clear()
            with pytest.raises(ConversationKernelConflict):
                read(connection, **(expected | mismatch))
            assert projected == [None]
        connection.rollback()

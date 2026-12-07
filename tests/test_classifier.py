from types import SimpleNamespace

import pytest
from pydantic import SecretStr, ValidationError

from albert import classifier, embeddings
from albert.classifier import classify, contains_likely_secret, heuristic_classify
from albert.config import Settings
from albert.embeddings import HashingEmbedder, OpenAICompatibleEmbedder


def test_secret_detector() -> None:
    assert contains_likely_secret("password: super-secret-value")
    assert not contains_likely_secret("password policy requires fourteen characters")


def test_heuristic_relationship_extraction() -> None:
    result = heuristic_classify(
        "Albert uses PostgreSQL. Albert depends on pgvector. Albert runs on Linux."
    )
    assert {relationship.relation_type for relationship in result.relationships} == {
        "uses",
        "depends_on",
        "runs_on",
    }


def test_hashing_embedder_is_deterministic_and_normalized() -> None:
    embedder = HashingEmbedder(64)
    first = embedder.embed("the same sentence")
    second = embedder.embed("the same sentence")
    assert first == second
    assert abs(sum(value * value for value in first) - 1.0) < 1e-6


def test_openai_embedding_provider_normalizes_and_validates_dimensions(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(
        embeddings,
        "get_settings",
        lambda: SimpleNamespace(
            openai_base_url="https://provider.example/v1",
            openai_api_key=SecretStr("test-secret"),
            embedding_request_dimensions=False,
        ),
    )

    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"data": [{"embedding": [3.0, 4.0]}]}

    monkeypatch.setattr(embeddings.httpx, "post", lambda *args, **kwargs: Response())
    vector = OpenAICompatibleEmbedder("example", 2).embed("hello")
    assert vector == [0.6, 0.8]


def test_provider_configuration_requires_credentials() -> None:
    common = {
        "_env_file": None,
        "api_key_pepper": "test-pepper-that-is-longer-than-thirty-two-characters",
    }
    with pytest.raises(ValidationError, match="ALBERT_OPENAI_API_KEY"):
        Settings(**common, embedding_provider="openai-compatible", openai_api_key=None)

    with pytest.raises(ValidationError, match="ALBERT_CLASSIFICATION_MODEL"):
        Settings(
            **common,
            llm_provider="openai-compatible",
            openai_api_key="test-secret",
            classification_model=None,
        )


def test_model_classifier_parses_typed_graph_output(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(
        classifier,
        "get_settings",
        lambda: SimpleNamespace(
            llm_provider="openai-compatible",
            openai_base_url="https://provider.example/v1",
            openai_api_key=SecretStr("test-secret"),
            classification_model="classifier-model",
        ),
    )

    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"memory_type":"decision","sensitivity":"internal",'
                                '"confidence":0.9,"entities":['
                                '{"name":"Albert","entity_type":"project"},'
                                '{"name":"PostgreSQL","entity_type":"database"}],'
                                '"relationships":[{"source":"Albert",'
                                '"relation_type":"uses","target":"PostgreSQL",'
                                '"confidence":0.95}]}'
                            )
                        }
                    }
                ]
            }

    monkeypatch.setattr(classifier.httpx, "post", lambda *args, **kwargs: Response())
    result = classify("Albert uses PostgreSQL.")
    assert result.memory_type == "decision"
    assert result.relationships[0].relation_type == "uses"
    assert result.relationships[0].target.entity_type == "database"


def _model_settings() -> SimpleNamespace:
    return SimpleNamespace(
        llm_provider="openai-compatible",
        openai_base_url="https://provider.example/v1",
        openai_api_key=SecretStr("test-secret"),
        classification_model="classifier-model",
    )


def test_model_prompt_lists_the_allowed_types_and_sensitivities(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(classifier, "get_settings", _model_settings)
    sent: dict = {}

    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": '{"memory_type":"fact"}'}}]}

    def post(_url: str, **kwargs):  # type: ignore[no-untyped-def]
        sent.update(kwargs["json"])
        return Response()

    monkeypatch.setattr(classifier.httpx, "post", post)
    classifier.classify("Albert uses PostgreSQL.")
    system = sent["messages"][0]["content"]
    for allowed in (*classifier.MEMORY_TYPES, *classifier.SENSITIVITIES):
        assert allowed in system


def test_model_output_outside_the_vocabulary_is_coerced_not_fatal() -> None:
    result = classifier._parse_model_classification(
        {
            "memory_type": "Policy",
            "sensitivity": "secret-ish",
            "confidence": "high",
            "entities": [
                {"name": "Lead Triage", "entity_type": "process", "confidence": None},
                "not-an-object",
                {"name": ""},
            ],
            "relationships": [
                {"source": "Lead Triage", "relation_type": "Runs Every", "target": "Nobody"},
                None,
            ],
        }
    )
    # An unusable label must not fail indexing: the memory keeps a safe default.
    assert result.memory_type == "fact"
    assert result.sensitivity == "internal"
    assert result.confidence == 0.7
    assert [entity.name for entity in result.entities] == ["Lead Triage"]
    assert result.relationships == []  # an edge to an unknown entity is dropped


def test_model_output_is_bounded() -> None:
    entities = [{"name": f"Entity {i}", "entity_type": "thing"} for i in range(200)]
    relationships = [
        {"source": "Entity 0", "relation_type": "links", "target": f"Entity {i}"}
        for i in range(1, 200)
    ]
    result = classifier._parse_model_classification(
        {"memory_type": "fact", "entities": entities, "relationships": relationships}
    )
    assert len(result.entities) == classifier.MAX_ENTITIES
    assert len(result.relationships) <= classifier.MAX_RELATIONSHIPS


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("My name is Dana and I am the platform lead for the billing team.", "identity"),
        ("Dana prefers short PR descriptions and squash merges.", "preference"),
        ("Our goal this quarter is to move every cell onto the native adapter.", "goal"),
        ("Agents must open a pull request; never push to main.", "constraint"),
        ("Danger: this flag wipes the data volume. Must not run it on prod.", "warning"),
        ("Albert uses PostgreSQL for canonical records.", "fact"),
    ],
)
def test_heuristic_labels_standing_facts(text: str, expected: str) -> None:
    assert heuristic_classify(text).memory_type == expected


def test_default_profile_buckets_are_classifier_types() -> None:
    # A profile is built only from these types, so the classifier must be able to
    # emit every one of them or captured conversation can never reach a profile.
    bucket_types = {
        memory_type
        for memory_types in Settings().profile_buckets.values()
        for memory_type in memory_types
    }
    assert bucket_types <= set(classifier.MEMORY_TYPES)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("person", "person"),
        ("Database", "database"),
        ("application", "system"),
        ("API", "service"),
        ("repo", "repository"),
        ("widget", "concept"),
        (None, "concept"),
    ],
)
def test_entity_types_are_a_closed_vocabulary(raw: object, expected: str) -> None:
    assert classifier.entity_type(raw) == expected
    assert expected in classifier.ENTITY_TYPES


def test_model_prompt_lists_the_entity_types() -> None:
    for entity_type in classifier.ENTITY_TYPES:
        assert entity_type in classifier.CLASSIFIER_INSTRUCTION


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("  Albert  Memory ", "albert memory"),
        ("Albert 0.4.4", "albert"),
        ("Neo4j v5.26", "neo4j"),
        ("Python 3", "python 3"),  # a bare major version is part of the name
        ("0.4.4", "0.4.4"),
        ("us-east-1", "us-east-1"),
    ],
)
def test_canonical_name_folds_case_whitespace_and_versions(name: str, expected: str) -> None:
    from albert.graph_store import canonical_name

    assert canonical_name(name) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Can you check the worker logs for the failing job?", True),
        ("Proceed with the TenHost SDR knowledge audit.", True),
        ("Let's pick up the HairMX migration where we stopped.", True),
        ("What does the console show for the dev workspace?", True),
        ("Agreed. I moved ahead of the evidence; ask RJ what exists first.", True),
        # Anything handed over to keep is knowledge, whatever its shape.
        ("Remember that Devon is vegetarian and prefers morning meetings.", False),
        ("Please note that deploys are frozen until the January launch.", False),
        ("From now on, open a pull request instead of pushing to main.", False),
        # Statements that merely start with a question word or verb are not requests.
        ("However the deploy failed because the migration lock was held.", False),
        ("Whatever the cell reports, the gateway owns the session state.", False),
        ("Runbooks live in /srv/docs and are committed with each change.", False),
        ("Albert uses PostgreSQL for canonical records.", False),
        ("We use Postgres 17 on the Spark. The vector index is HNSW. Should we tune it?", False),
    ],
)
def test_request_cue(text: str, expected: bool) -> None:
    assert classifier.is_request_text(text) is expected


def test_heuristic_labels_steering_prompts_as_requests() -> None:
    assert heuristic_classify("Can you check the worker logs?").memory_type == "request"
    # Standing-fact cues win over the request shape.
    assert heuristic_classify("Please remember I prefer squash merges.").memory_type == "preference"

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import httpx

from albert.config import get_settings


@dataclass(frozen=True)
class ExtractedEntity:
    name: str
    entity_type: str = "concept"
    description: str = ""
    confidence: float = 0.7


@dataclass(frozen=True)
class ExtractedRelationship:
    source: ExtractedEntity
    relation_type: str
    target: ExtractedEntity
    confidence: float = 0.7


@dataclass(frozen=True)
class Classification:
    memory_type: str
    sensitivity: str
    confidence: float
    entities: list[ExtractedEntity] = field(default_factory=list)
    relationships: list[ExtractedRelationship] = field(default_factory=list)


_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\b(?:sk|ghp|github_pat|xox[baprs])-[_A-Za-z0-9-]{16,}\b"),
    re.compile(r"\bAKIA[A-Z0-9]{16}\b"),
    re.compile(r"(?i)\b(?:password|passwd|api[_ -]?key|secret)\s*[:=]\s*[^\s]{8,}"),
)


def contains_likely_secret(text: str) -> bool:
    return any(pattern.search(text) for pattern in _SECRET_PATTERNS)


_RELATION_PHRASES = (
    ("depends on", "depends_on"),
    ("integrates with", "integrates_with"),
    ("runs on", "runs_on"),
    ("belongs to", "belongs_to"),
    ("is owned by", "owned_by"),
    ("uses", "uses"),
    ("owns", "owns"),
    ("manages", "manages"),
    ("supports", "supports"),
    ("prefers", "prefers"),
    ("works on", "works_on"),
)
# An entity is one to four bare tokens. Clauses are split on punctuation and
# coordinating conjunctions first so one clause carries at most one relation and
# the captured names cannot swallow neighbouring clauses.
_ENTITY = r"((?:[\w.-]+\s+){0,3}[\w.-]+?)"
_DETERMINER = r"(?:(?:the|a|an|our|their|its)\s+)?"
_TRAILER = r"(?:\s+(?:for|to|in|on|with|as|at|by|since|because|when|via)\b.*)?"
_RELATION_PATTERNS = tuple(
    (
        re.compile(
            rf"^{_DETERMINER}{_ENTITY}\s+{phrase}\s+{_DETERMINER}{_ENTITY}{_TRAILER}$", re.I
        ),
        relation_type,
    )
    for phrase, relation_type in _RELATION_PHRASES
)
_CLAUSE_SPLIT = re.compile(r"[.;:!?\n]+|,\s+|\s+(?:and|but|while|whereas)\s+", re.I)
_MAX_ENTITY_WORDS = 4


def _clean_entity(value: str) -> str:
    value = re.sub(r"\s+", " ", value).strip(" \t\n\r,:()[]{}\"'")
    words = value.split()
    return " ".join(words[:_MAX_ENTITY_WORDS])[:500]


def _clauses(text: str) -> list[str]:
    return [clause.strip() for clause in _CLAUSE_SPLIT.split(text) if clause and clause.strip()]


# A prompt that only asks the agent to do or explain something for the current task.
# Capture stores every user prompt as an episode; without this cue each one also
# became a "fact" memory ("proceed with the audit", "can you check the logs?").
_REQUEST_OPENER = re.compile(
    r"^(?:proceed|let's|lets|please|(?:can|could|would|will|do|did) you|go ahead|agreed|"
    r"continue|carry on|pick up|check|look (?:at|into)|read|review|fix|run|show me|give me|"
    r"tell me|walk me|help me|explain|summari[sz]e|find|search|try|should|shall|"
    r"what|how|why|when|where|which|who)\b",
    re.I,
)
# Prompts that hand the agent something to keep are knowledge, whatever their shape.
_KEEP_CUES = (
    "remember",
    "note that",
    "for the record",
    "fyi",
    "keep in mind",
    "going forward",
    "from now on",
    "always",
    "never",
    "my name",
    "i am ",
    "i'm ",
    "we are ",
    "we're ",
    "prefer",
    "we use ",
    "we decided",
    "decision",
    "the rule",
    "policy",
    "deadline",
    "budget",
)


def is_request_text(text: str) -> bool:
    """Whether a user prompt only steers the agent and states nothing durable.

    Deterministic companion of the model's ``request`` label for installs without
    an LLM, and for the moment before the classifier has answered. It is
    deliberately narrow: a prompt that carries anything worth keeping is not a
    request, and a prompt it cannot read stays whatever the classifier said.
    """
    stripped = " ".join(text.split())
    if not stripped:
        return False
    lowered = stripped.casefold()
    if any(cue in lowered for cue in _KEEP_CUES):
        return False
    if len(stripped) > 600:
        return False
    if stripped.endswith("?") and stripped.count(".") <= 1:
        return True
    return _REQUEST_OPENER.match(stripped) is not None


# Standing facts about a person, agent or organization. These types feed standing
# profiles (see profiles.py), so the cues are deliberately narrow: a wrong "fact" is
# merely unprofiled, a wrong "constraint" becomes a rule the profile asserts.
_CONSTRAINT_CUES = ("must ", "never ", "not allowed", "constraint", "required to")
_GOAL_CUES = ("goal", "objective", "aim to", "aims to", "we want to", "wants to", "milestone")
_IDENTITY_CUES = ("my name is", "i am a ", "i am the ", "i'm a ", "role is", "works as", "works at")
_PREFERENCE_CUES = ("prefers", "preference", "preferred", "likes ", "i prefer")


def heuristic_classify(text: str) -> Classification:
    lowered = text.lower()
    if any(word in lowered for word in ("must not", "danger", "warning", "avoid ")):
        memory_type = "warning"
    elif any(word in lowered for word in ("steps:", "procedure", "runbook", "how to")):
        memory_type = "procedure"
    elif any(word in lowered for word in ("decided", "decision", "we chose")):
        memory_type = "decision"
    elif any(word in lowered for word in _CONSTRAINT_CUES):
        memory_type = "constraint"
    elif any(word in lowered for word in _GOAL_CUES):
        memory_type = "goal"
    elif any(word in lowered for word in _IDENTITY_CUES):
        memory_type = "identity"
    elif any(word in lowered for word in _PREFERENCE_CUES):
        memory_type = "preference"
    elif is_request_text(text):
        memory_type = "request"
    else:
        memory_type = "fact"

    relationships: list[ExtractedRelationship] = []
    entities: dict[str, ExtractedEntity] = {}
    for clause in _clauses(text):
        for pattern, relation_type in _RELATION_PATTERNS:
            match = pattern.match(clause)
            if match is None:
                continue
            source_name, target_name = (_clean_entity(value) for value in match.groups())
            if not source_name or not target_name:
                continue
            if source_name.casefold() == target_name.casefold():
                continue
            source = entities.setdefault(source_name.casefold(), ExtractedEntity(source_name))
            target = entities.setdefault(target_name.casefold(), ExtractedEntity(target_name))
            relationships.append(
                ExtractedRelationship(source, relation_type, target, confidence=0.65)
            )
            break
    return Classification(
        memory_type=memory_type,
        sensitivity="internal",
        confidence=0.65,
        entities=list(entities.values()),
        relationships=relationships,
    )


MEMORY_TYPES = (
    "fact",
    # Standing facts about a person, agent or organization; these four feed the
    # default standing-profile buckets in config.py.
    "identity",
    "preference",
    "goal",
    "constraint",
    "procedure",
    "lesson",
    "warning",
    "project_state",
    "task_result",
    "decision",
    "relationship",
    "recurring_pattern",
    "reminder",
    "summary",
    # A prompt, question or instruction to the agent about the current task that
    # states nothing durable. Capture discards the memory and keeps the episode;
    # an explicit write is never relabelled to it (see services.enrich_memory).
    "request",
)
SENSITIVITIES = ("public", "internal", "confidential", "restricted")
# The closed vocabulary for entity types. A model asked for "one lowercase word"
# answered system, product, tool and service for the same thing; with a fixed list
# the graph stays consistent and the console can group by type.
ENTITY_TYPES = (
    "person",
    "agent",
    "team",
    "role",
    "organization",
    "product",
    "service",
    "system",
    "tool",
    "database",
    "project",
    "feature",
    "file",
    "directory",
    "repository",
    "document",
    "record",
    "process",
    "location",
    "workspace",
    "model",
    "concept",
)
_ENTITY_TYPE_SYNONYMS = {
    "application": "system",
    "app": "system",
    "software": "system",
    "platform": "system",
    "server": "system",
    "component": "system",
    "library": "tool",
    "package": "tool",
    "framework": "tool",
    "cli": "tool",
    "script": "tool",
    "command": "tool",
    "api": "service",
    "endpoint": "service",
    "integration": "service",
    "bot": "agent",
    "assistant": "agent",
    "company": "organization",
    "vendor": "organization",
    "customer": "organization",
    "client": "organization",
    "employee": "person",
    "user": "person",
    "developer": "person",
    "engineer": "person",
    "manager": "person",
    "owner": "person",
    "lead": "person",
    "group": "team",
    "department": "team",
    "folder": "directory",
    "repo": "repository",
    "table": "database",
    "schema": "database",
    "db": "database",
    "doc": "document",
    "page": "document",
    "spec": "document",
    "report": "document",
    "note": "document",
    "dataset": "record",
    "procedure": "process",
    "workflow": "process",
    "task": "process",
    "job": "process",
    "event": "process",
    "place": "location",
    "city": "location",
    "country": "location",
    "site": "location",
    "office": "location",
    "version": "product",
    "release": "product",
    "environment": "workspace",
}


def entity_type(value: object) -> str:
    """Map a model's entity type onto the vocabulary; unknown words become concept."""
    label = _label(value)
    if label in ENTITY_TYPES:
        return label
    return _ENTITY_TYPE_SYNONYMS.get(label, "concept")


MAX_ENTITIES = 40
MAX_RELATIONSHIPS = 60


def _score(value: object, default: float = 0.7) -> float:
    try:
        return min(1.0, max(0.0, float(value)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _label(value: object) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", str(value or "").strip().lower()).strip("_")


def _parse_model_classification(payload: dict) -> Classification:
    """Validate and bound a model's reply.

    A label outside the vocabulary falls back to a safe default instead of
    raising: a model's wording must never be able to fail a memory's indexing.
    """
    memory_type = _label(payload.get("memory_type"))
    if memory_type not in MEMORY_TYPES:
        memory_type = "fact"
    sensitivity = _label(payload.get("sensitivity"))
    if sensitivity not in SENSITIVITIES:
        sensitivity = "internal"

    entities: dict[str, ExtractedEntity] = {}
    for raw in payload.get("entities") or []:
        if not isinstance(raw, dict) or len(entities) >= MAX_ENTITIES:
            continue
        name = _clean_entity(str(raw.get("name") or ""))
        if name:
            entities.setdefault(
                name.casefold(),
                ExtractedEntity(
                    name=name,
                    entity_type=entity_type(raw.get("entity_type")),
                    description=str(raw.get("description") or "")[:10_000],
                    confidence=_score(raw.get("confidence")),
                ),
            )
    relationships: list[ExtractedRelationship] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in payload.get("relationships") or []:
        if not isinstance(raw, dict) or len(relationships) >= MAX_RELATIONSHIPS:
            continue
        source = entities.get(_clean_entity(str(raw.get("source") or "")).casefold())
        target = entities.get(_clean_entity(str(raw.get("target") or "")).casefold())
        relation = _label(raw.get("relation_type"))[:100]
        if not (source and target and relation) or source is target:
            continue
        key = (source.name, relation, target.name)
        if key in seen:
            continue
        seen.add(key)
        relationships.append(
            ExtractedRelationship(source, relation, target, _score(raw.get("confidence")))
        )
    return Classification(
        memory_type=memory_type,
        sensitivity=sensitivity,
        confidence=_score(payload.get("confidence")),
        entities=list(entities.values()),
        relationships=relationships,
    )


CLASSIFIER_INSTRUCTION = f"""You label one memory for an agent memory system and extract a
small knowledge graph from it. Return only a JSON object with these keys:

- memory_type: exactly one of {", ".join(MEMORY_TYPES)}.
  Standing facts about the user, an agent or the organization build its standing
  profile, so label them precisely: "identity" is who someone or something is (name,
  role, team, organization, location, what they own or are responsible for);
  "preference" is how they like things done (tools, style, formats, working habits);
  "goal" is an outcome they are working toward and have not reached; "constraint" is a
  standing rule or limit they operate under (budgets, policies, deadlines, approvals,
  what must always or never happen). Use "warning" for a dangerous behavior or pitfall
  of a system rather than a rule someone set, "decision" for a choice made once with
  its rationale, and "fact" for stable information that is none of the above.
  Use "request" for a prompt, question or instruction addressed to the agent about the
  task at hand ("proceed with the audit", "can you check the worker logs?", "let's pick
  up the migration") that states nothing worth keeping once the task is done. If such a
  prompt also carries a lasting fact, preference, goal, constraint or decision, label it
  by that content instead of "request".
- sensitivity: exactly one of {", ".join(SENSITIVITIES)}. Use "internal" for ordinary
  working notes, plans, procedures and business detail. Use "confidential" only when the
  text contains personal data about named individuals, pay, health, legal or financial
  account detail. Use "restricted" only for material that would cause serious harm if
  shared inside the organization. When unsure, use "internal".
- confidence: a number from 0 to 1.
- entities: at most 15 objects {{name, entity_type, description, confidence}}. Include
  only specific, named things the memory is about: people, teams, roles, products,
  systems, tools, files, places, organizations, recurring processes. Use the name as
  written, without articles. entity_type is exactly one of {", ".join(ENTITY_TYPES)};
  choose the same type for the same thing every time ("system" for software that runs,
  "tool" for something used from the command line or code, "product" for what is sold
  or released, "concept" only when nothing else fits). Skip generic words, dates,
  numbers and one-off phrases.
- relationships: at most 20 objects {{source, relation_type, target, confidence}}.
  source and target must exactly match entity names from your entities list.
  relation_type is a short lowercase snake_case verb phrase such as uses, owns,
  depends_on, part_of, manages, reports_to, located_at, produces, replaces, blocks.
  State only relationships the text supports.

If the memory names nothing specific, return empty lists. Never include credentials or
secrets."""


def classify(text: str) -> Classification:
    settings = get_settings()
    if settings.llm_provider == "openclaw":
        from albert.openclaw_llm import get_openclaw_client

        reply = get_openclaw_client().complete_json(CLASSIFIER_INSTRUCTION, text[:100_000])
        return _parse_model_classification(reply)
    if settings.llm_provider == "chatgpt-oauth":
        from albert.chatgpt_oauth import get_chatgpt_client

        reply = get_chatgpt_client().complete_json(
            CLASSIFIER_INSTRUCTION, [text[:100_000]], schema_name="classification"
        )
        return _parse_model_classification(reply)
    if settings.llm_provider != "openai-compatible":
        return heuristic_classify(text)
    if settings.openai_api_key is None or not settings.classification_model:
        raise ValueError("LLM classification requires an API key and classification model")
    response = httpx.post(
        f"{settings.openai_base_url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {settings.openai_api_key.get_secret_value()}"},
        json={
            "model": settings.classification_model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": CLASSIFIER_INSTRUCTION},
                {"role": "user", "content": text[:100_000]},
            ],
        },
        timeout=120,
    )
    response.raise_for_status()
    content = response.json()["choices"][0]["message"]["content"]
    return _parse_model_classification(json.loads(content))

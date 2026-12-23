"""JSON Schemas (MCP outputSchema) for the structured v2 tools.

Kept permissive where it matters for forward compatibility (additionalProperties
allowed) and strict where a client relies on a field (required lists). MCP
clients validate structuredContent against these, so every tool must return an
object that satisfies its schema -- tests/test_mcp_e2e.py checks that through a
real client session, directly and through the stdio proxy.
"""

_STR = {"type": "string"}
_STR_N = {"type": ["string", "null"]}
_INT = {"type": "integer"}
_NUM = {"type": "number"}
_BOOL = {"type": "boolean"}
_STRS = {"type": "array", "items": _STR}

MEMORY_ITEM = {
    "type": "object",
    "properties": {
        "id": _STR, "rank": _INT, "text": _STR, "truncated": _BOOL, "chars": _INT,
        "score": _NUM, "why": _STRS, "type": _STR, "layer": _STR, "status": _STR,
        "tags": _STRS, "created": _STR, "valid_from": _STR, "valid_to": _STR,
        "source": _STR, "origin": _STR, "confidence": _STR, "pinned": _BOOL, "via": _STR,
        "match": {"type": "string", "enum": ["strong", "weak"]},
        "duplicates": _STRS,
    },
    "required": ["id", "text", "truncated"],
}

RECALL_SCHEMA = {
    "type": "object",
    "properties": {
        "query": _STR,
        "scope": {"type": "object", "properties": {
            "project": _STR_N, "aliases": _STRS, "shared_tags": _STRS, "tags": _STRS,
            "hints": _STRS, "as_of": _STR_N, "view": _STR}},
        "items": {"type": "array", "items": MEMORY_ITEM},
        "omitted": {"type": "object", "properties": {
            "count": _INT, "ids": _STRS, "reasons": {"type": "object"},
            "ids_listed": _INT}},
        "budget": {"type": "object", "properties": {
            "token_budget": _INT, "used_estimate": _INT, "structured_estimate": _INT,
            "estimator": _STR, "applies_to": _STR, "too_small": _BOOL,
            "measured": {"type": ["integer", "null"]}},
            "required": ["token_budget", "used_estimate", "estimator"]},
        "no_answer": _BOOL,
        "candidates": _INT,
        "rejected": _INT,
        "reranker": {"type": "object"},
        "pipeline": _STR,
        "next": _STR,
    },
    "required": ["query", "items", "omitted", "budget", "no_answer"],
}

GET_MEMORIES_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {"type": "array", "items": MEMORY_ITEM},
        "missing": _STRS,
        "omitted": _STRS,
    },
    "required": ["items", "missing"],
}

FEEDBACK_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": _BOOL, "action": _STR, "feedback_id": {"type": ["integer", "null"]},
        "memory_id": _STR, "signal": _STR, "replaced": {"type": "array", "items": _INT},
        "proposal_id": _STR_N, "message": _STR,
    },
    "required": ["ok", "action", "message"],
}

PROPOSAL = {
    "type": "object",
    "properties": {
        "id": _STR, "kind": _STR, "status": _STR, "summary": _STR, "member_ids": _STRS,
        "evidence": {"type": "object"}, "action": {"type": "object"}, "created_at": _STR,
    },
    "required": ["id", "kind", "status", "summary"],
}

PROPOSALS_SCHEMA = {
    "type": "object",
    "properties": {
        "proposals": {"type": "array", "items": PROPOSAL},
        "created": _INT, "pending": _INT, "stale": _INT, "message": _STR,
    },
    "required": ["proposals", "message"],
}

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": _BOOL, "proposal_id": _STR, "status": _STR, "changes": {"type": "array"},
        "message": _STR,
    },
    "required": ["ok", "proposal_id", "status", "message"],
}

RELATION_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": _BOOL, "relation_id": {"type": ["integer", "null"]}, "message": _STR,
        "created": _BOOL,
    },
    "required": ["ok", "message"],
}

EXPLORE_SCHEMA = {
    "type": "object",
    "properties": {
        "entity": _STR, "resolved": _STRS,
        "edges": {"type": "array", "items": {"type": "object", "properties": {
            "hop": _INT, "from": _STR, "relation": _STR, "to": _STR, "evidence": _STRS,
            "kind": _STR, "relation_id": {"type": ["integer", "null"]}}}},
        "memories": {"type": "array", "items": MEMORY_ITEM},
        "message": _STR,
    },
    "required": ["entity", "edges", "memories", "message"],
}

PROJECTS_SCHEMA = {
    "type": "object",
    "properties": {
        "projects": {"type": "object"}, "shared_tags": _STRS, "file": _STR, "message": _STR,
    },
    "required": ["projects", "message"],
}

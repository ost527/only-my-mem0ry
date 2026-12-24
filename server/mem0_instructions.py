"""Server-level MCP instructions: the behavioral contract for connected agents.

Sent to every client in the MCP initialize response; most clients inject it into
the agent's system prompt, making it the strongest in-protocol lever for getting
agents to recall/save *proactively* instead of waiting to be told. Shared by both
the backend and the per-client stdio proxy, because a FastMCP proxy answers
initialize itself and does NOT mirror the backend's instructions. Keep the text
short: it is paid for in context tokens in every session of every client.
"""

INSTRUCTIONS = """\
This server is the user's persistent long-term memory, shared by ALL of their \
LLM clients (IDE agents, CLIs, chat apps). Use it proactively so the user never \
has to repeat or re-explain anything:
- START of any task: call recall_context(query, project=<current project>) to \
recall prior decisions, configs, paths, and preferences within a token budget \
(search_memories still works; get_memories(ids) fetches full text). Korean and \
English are searched together; old project names come along via project_aliases.
- BEFORE asking the user a question: recall first; the answer is often already \
stored. If recall says no_answer, use a weak match only if it states the answer; else \
say it is not stored -- do not guess.
- The MOMENT you learn a durable fact (decision, preference, config value, \
path/identifier, environment quirk, recurring command): call add_memory -- one \
atomic, self-contained fact per call.
- Reconcile instead of duplicating: update_memory refines/merges an existing \
memory; delete_memory removes one that became wrong or obsolete.
- CORE memory: pin_memory the handful of identity-level facts needed in most \
sessions (they mirror to an always-on file); core is bounded -- keep it minimal.
- Periodically, or when memory feels noisy, run propose_consolidation and \
approve/reject its proposals (review_consolidation); nothing changes unapproved.
- When a recalled memory was clearly useful, irrelevant or wrong for the task, \
say so with memory_feedback -- reading a memory is not feedback.
- Never store secrets (passwords, API keys, tokens).
"""


# MEM0_TOOLSET=lean hides project_aliases, propose_consolidation and
# review_consolidation: an agent must not be told to call tools it does not have.
_LEAN = (
    (" old project names come along via project_aliases.",
     " old project names come along."),
    ("- Periodically, or when memory feels noisy, run propose_consolidation and "
     "approve/reject its proposals (review_consolidation); nothing changes unapproved.\n", ""),
)


def instructions_for(toolset: str) -> str:
    text = INSTRUCTIONS
    for full, lean in _LEAN if toolset == "lean" else ():
        text = text.replace(full, lean)
    return text

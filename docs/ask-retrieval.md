# Ask retrieval changes

## Existing request path

The normal Ask screen posts to `/api/assistant`. The assistant classifies the message, passes recent chat turns to `build_grounded_answer`, which loads owner-scoped notes, searches/ranks passages, and optionally asks the configured model to answer from cited excerpts. Scoped Ask posts directly to `/api/ask` and previously had no chat history.

## Root causes

- Keyword scoring counted filler words, weakening short person queries.
- Entity boosts only recognized a query equal to the entity name, not a name inside a question.
- Retrieval returned whole paragraphs, so a relevant mention brought unrelated attendees and actions into the answer context.
- The assistant only carried prior context for a few pronouns. Scope-only follow-ups could be misrouted or lose the original person filter.
- Citation validation required exact token overlap even after synonym retrieval found a relevant passage.
- The fallback could quote a nearby note without distinguishing a mention, assignment, invitation, agreement, or completed action.
- The UI showed the answer engine only in a small global footer, not alongside each answer.

## Changes

- Added a deterministic structured query plan for common task, person, promise-direction, pending, and plan/event questions. It carries recent user follow-up restrictions and is not treated as evidence.
- Person matches are owner-scoped to retrieved passages and source-linked extraction. Name matches do not establish identity.
- Ask ranks source-exact sentence/clause excerpts, boosts direct entity matches, and filters task context by the requested person.
- Added relation-sensitive filtering for direct interaction, task, event, invitation, and promise direction; watching an event is not treated as participating.
- Added synonym-aware relevance and citation overlap while retaining no-answer behavior when the requested event/activity is absent.
- Answer prompts receive the structured constraints and must distinguish mention, invitation, agreement, commitment, and completion.
- Engineering telemetry records only Ask intent/count metadata; it does not persist the raw query, names, excerpts, or candidate contents.
- Every Ask answer now reports whether a model answered or built-in fallback was used. The UI explicitly says “Gemini is off” when no provider is connected.

## Storage and limitations

No database schema or migration changes. Query plans exist only for the request. The app has extracted name mentions, not a verified person directory, so repeated first names are not proof of identity. Existing notes without current extraction use literal source matching and may have less relationship detail. Semantic matching remains local TF-IDF plus the existing synonym groups and optional configured embedding reranking; there is no vector database.

## Manual UI check

Capture and save:

1. `Attendees: Nisha, Rahul and Dev. I met Rahul to discuss the pilot. Rahul will send catalogue photos; Dev will confirm API pricing.`
2. `Rahul asked me to join him for a kabaddi game this weekend.`
3. `Rahul and I watched a kabaddi match on Saturday.`
4. `I promised Rahul that I would send the report.`

Ask these in one chat:

- `What did I do with Rahul?`
- `Just tell about Rahul no one else.`
- `Only tasks.`
- `Was I supposed to play kabaddi with Rahul?`
- `What did Rahul promise me?`

The answer should cite only the relevant statement, distinguish invitation from acceptance, reject watching as playing, and correct the promise direction. If no AI provider is connected, each answer should say that Gemini is off and built-in search was used.

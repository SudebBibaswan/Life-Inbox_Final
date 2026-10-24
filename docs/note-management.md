# Saved-note editing and deletion

Conversation's Edit and Delete actions use the existing `inbox_items.id`;
there is no second notes database. Only owned text records expose these actions.
`GET`, `PUT` and `DELETE /api/assistant/notes/{id}` verify ownership independently
and return 404 for foreign records. PUT validates content, optional title and
category. Both writes require the version returned by GET. A SQLite write lock
(or row lock on PostgreSQL) protects version comparison and mutation together.
DELETE also requires explicit confirmation. No schema migration is needed.

Conversation and note-related Activity project current content from the canonical
record. Deleted captures disappear from active feeds, including after restart.
Historical `assistant_exchanges.user_text` and previous answers remain stored;
they are not silently rewritten. Capture exchanges whose source is gone are
excluded from active conversation context. Independent tasks/commitments and
their reminders remain; deletion detaches task provenance and FK source links.
General Original Workspace deletion retains its established behavior.

Edits/deletes invalidate the owner's fingerprint-based embedding cache, remove
relations involving the note, and refresh or flag derived insights for review.
Other owners' embeddings remain untouched. Existing analysis snapshots remain
historical and are reported stale by their inbox fingerprint. Lexical search
reads current database passages; Assistant lexical recall no longer cuts the
corpus at 400 documents. Embedding generation retains its per-request limit.

The Assistant refreshes Conversation, Memory, Activity and My Day after confirmed
writes. Memory request generations reject old responses. Other Assistant tabs
receive an owner-specific storage signal; returning focus refreshes current data.
An already-open Original Workspace reflects changes on its next fetch/refresh.
No note text is stored in that browser signal. Backups, old answers, exported
content and independent confirmed plans may still contain earlier text.

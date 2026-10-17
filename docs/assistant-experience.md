# An assistant worth returning to

The app now also has password accounts, opt-in Gmail reminders, and an Apps panel
with calendar export. See [accounts and reminders](accounts-and-reminders.md) for
current setup and sending limits. The original experience notes below describe
the earlier in-app assistant slice.

## What we want a visit to feel like

"I can put this down. When I return, I can see what changed and take one useful step."

Success is useful work completed and people choosing to return. Checking every
30 minutes is not itself a measure of value. We do not promise to create an
addiction or claim that these design choices have been validated with users.

## Research and design choices

- [Microsoft's Human-AI Interaction guidelines](https://www.microsoft.com/en-us/haxtoolkit/ai-guidelines/)
  informed clear capability labels, easy corrections, review before applying
  changes, and explanations linked to the original evidence.
- [Nielsen Norman Group on visible system status](https://www.nngroup.com/articles/visibility-system-status/)
  informed immediate save feedback, processing states, live/local labels and
  recoverable errors. These choices help a person understand what happened.
- [Apple's notification guidance](https://developer.apple.com/design/human-interface-guidelines/notifications)
  informed respecting attention and keeping updates relevant. This release adds
  no external notifications or repeated prompts to come back.

The four existing screens stay. The improved experience adds:

1. A short, evidence-backed Today briefing for blocked work and approaching dates.
2. A return note showing real suggestions since the previous visit. Only the visit
   timestamp is stored in browser local storage; no keys or conversation text.
3. A small completion message, an Undo action, and a count of work completed today.
   There are no streak penalties, false urgency, random rewards, or endless feed.
4. Quick capture from the top bar or `/`, plus keyboard submission with Ctrl/Cmd+Enter.
5. A source and explanation on suggestions; changed plans show the previous and new
   dates before confirmation. Applied suggestions cannot be reopened as duplicate tasks.
6. Shortcuts for useful questions and natural instructions attached to a selected plan.
7. An AI settings panel accessible from both desktop and mobile, with clear local/live
   labels and visible fallback notices on individual responses.

Reduced-motion preferences are respected. Text is rendered as text, including in
source dialogs. Existing file/voice capture and editing remain in `/inbox`.

## AI behaviour

Live capture uses structured responses to separate promises, people, dates,
dependencies, and suggested changes. Each live proposal must quote text from the
new message. Targets must be open commitments owned by the current user. Confirming
a change updates the original commitment; a version check rejects stale suggestions.

Meaning search combines exact words with OpenAI embeddings. Search includes original
captures and user-confirmed commitments. Historical sources are labelled, and confirmed
corrections take priority in the answer prompt. A source must exist and belong to the
current owner before it can be cited. The system validates citation IDs; this does not
prove that every model-written claim follows from a cited passage. User review and
real-answer quality testing are still needed.

Embeddings are cached privately in SQLite by content fingerprint and model. Edits
invalidate the affected content. Queries only use current documents; stale cache
entries are pruned during successful indexing. Work is bounded to 400 documents,
64 new short passages per query, and eight answer passages. Larger inbox recall is
therefore incomplete and needs further pagination/indexing work. No vector database
or new frontend framework was introduced.

Live drafts use saved context and confirmed fields. Drafts can be refined, edited,
and copied; none are sent. Model calls have timeouts and no automatic retries. If
the provider fails or output fails validation, the app preserves the original and
shows a labelled local fallback. Local rules remain useful but are less flexible.

## Testing a key locally

1. Open the app at `http://127.0.0.1:8000`.
2. Click **Local mode** in the top bar or **Connect AI** in the sidebar.
3. Paste your own OpenAI API key in the masked field, choose a model, and read the
   data-use notice. Do not paste a key into an agent conversation or source file.
4. Check the consent box and choose **Connect & test**. This makes a small paid test
   request without sending inbox data. Subsequent AI requests send selected context.
5. Capture a fresh thought to test live extraction. Ask a question to test hybrid
   recall. Review the response's live/local label and any fallback message.
6. Reopen settings to see successful call counts, provider-reported tokens, and last
   call time. Tokens include embeddings and generation; these are not monetary costs.
7. Choose **Forget key & use local mode** to disconnect.

The key stays in this server process's memory, scoped to a random HttpOnly browser
cookie and owner, for at most four hours. It is cleared on sign-in/sign-out and lost
on restart. It is not stored in the database, source files, logs, or browser storage.
Key setup is restricted to local mode on loopback; cross-origin requests are rejected.
The assistant's key is separate from the original workspace's environment-based key.
The memory-only setup is for a single local server process, not a production secrets
service or multi-worker deployment.

## Test and demo

Automated Python checks use temporary databases and mocked providers:

```powershell
Remove-Item Env:OPENAI_API_KEY -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m pytest -q --tb=short
node --check app/static/assistant.js
```

Optional isolated DOM tests use jsdom, installed only under ignored `.venv`:

```powershell
npm install --prefix .venv/ui-check --no-package-lock --ignore-scripts jsdom
node tests/assistant_ui_smoke.cjs
```

For a real-model evaluation, use a disposable demo inbox. Try these cases and record
the correct suggestions, wrong suggestions, needed corrections, latency and tokens:

- "I'll send Meera the quote after she shares measurements. Check with her Friday."
- Confirm a dated Acme plan, then capture "Acme launch proposal moved to Tuesday."
- Repeat the same request; confirm that it doesn't create another matching plan.
- Correct a proposed title/date, then ask for the current plan and inspect citations.
- Save an unpaid invoice, then ask about outstanding receivables without matching words.
- Ask about something never saved; it must not invent supporting information.
- Give an ambiguous change with two similar plans; it should ask or leave a proposal
  for review, rather than silently choosing and changing a plan.
- Use **Ask to change** on a plan and say "Move this to Monday."
- Prepare a context-based follow-up and ask "Make it shorter."
- Simulate a provider failure, delete a source, and test another account's isolation.

The fake-provider suite tests plumbing and safeguards, not real-model accuracy. Do
not report it as a live-model benchmark. A real browser still needs visual review
at desktop/mobile widths and a keyboard/screen-reader pass before public launch.

## Still outside this release

Production security review and account recovery, billing, SMS, direct calendar sync,
a full version audit log, and proven retention with paying users. Optional Gmail
daily reminders are available through the newer account/reminder setup above.

# Choose your pace

Today has three views. Anyone can switch between them; no diagnosis or personal
health information is requested.

- **Calm** (default): up to three plans in the selected list. Counts and the
  briefing are hidden. A button opens the full list. A quiet day needs no filler.
- **One thing**: choose one confirmed, open plan, write an optional small first
  step, and optionally start a 2, 5, 10 or 25 minute timer. Dated plans come first.
  Waiting and explicitly blocked plans stay in Overview instead of being suggested
  as ready to start. All eligible plans remain selectable, including undated ones.
- **Overview**: the existing briefing, counts and full filtered lists.

The view preference is stored per account in this browser. No task titles, steps,
health information or timer state are written to browser storage. The step and
timer are temporary in this tab. Refreshing clears them. The timer uses elapsed
wall time so a sleeping/background tab catches up when resumed, but it is not a
background reminder service. It has pause/stop controls and never completes work
or sends a message automatically. Gmail and calendar reminders keep their existing
settings; display choices do not change delivery schedules.

Reduced-motion system preferences disable animation. Controls have visible
keyboard focus, and timer ticks are not announced every second to screen readers.
No streaks, penalties, forced countdowns or new notifications were added.

Design basis: [W3C help users focus](https://www.w3.org/WAI/WCAG2/supplemental/objectives/o5-user-focus/)
and [limit interruptions](https://www.w3.org/WAI/WCAG2/supplemental/patterns/o5p01-minimal-interruptions/).
These are accessibility choices, not evidence of clinical ADHD benefit. Usability
testing with people who have different attention needs is still needed.

Manual check: sign in, open Today, switch views, choose a plan, type a small step,
start/pause/stop the timer, then return to Overview. Confirm a plan only disappears
after you mark it done. Refresh and check that the view preference remains but the
temporary step and timer clear. Test keyboard navigation and a narrow phone view.

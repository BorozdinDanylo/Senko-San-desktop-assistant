# Internal scheduler

`time_now` returns date, time, UTC timestamp and an IANA timezone. `time_create_timer`
creates a delayed internal event, optionally at a fixed repeating interval.
`time_create_alarm` accepts an ISO date/time and optional `daily` or `weekly` calendar
repeat. `time_list` lists 100 definitions per page (`offset` starts at zero),
`time_update` replaces all definition fields, and `time_cancel` invalidates future
and queued unaccepted events. Keep returned schedule IDs with related task notes.

These events are messages **to Senko**, not notifications to the owner. Scheduling
does not grant authority to send messages, install software, or otherwise act.
At delivery Senko must check the current definition/revision, task relevance,
owner reactions, delivery preference and authorization before acting. A no-reaction
timer should be cancelled when the owner responds. Silence alone does not establish
that the owner is absent. Nothing automatically forwards or speaks scheduled text.

The always-running scheduler wakes Sleep into Silent and preserves an already active
mode. It does not load Whisper. It sleeps until a definition changes or the next
deadline, with a maximum 60-second wait when a deadline exists to accommodate wall-clock
changes. With no active definitions it waits indefinitely on an event.

Set `SENKO_SCHEDULER_DB` to the SQLite path (default `/home/Senka/memory/scheduler.db`).
The owner clock defaults to `Europe/Berlin` even on a server set to UTC.
Set `SENKO_TIMEZONE` to override it. Explicit tool zones take precedence.
Naive ISO timestamps use the selected zone and
offset-aware timestamps identify an absolute moment. For calendar repeats, explicitly
choose the intended IANA timezone. Daily/weekly events follow its wall clock across DST.
An ambiguous autumn time uses its first occurrence; a nonexistent spring time shifts
to the first valid minute that day, retaining the requested hour for later repeats.

Definitions and due events survive restart. Missed repeats are coalesced into one
pending event per definition; the next deadline advances beyond the current time.
Delivery is acknowledged only after the history transaction accepts the input.
Cancellation or revision invalidates queued events before history acceptance. As with
other inbox inputs, a crash between history acceptance and acknowledgement can replay
an event: its ID allows Senko to inspect earlier effects before repeating an action.
External side effects are not guaranteed exactly once. Accepted event records and
inactive definitions are pruned 30 days after their deadline; unaccepted events remain.

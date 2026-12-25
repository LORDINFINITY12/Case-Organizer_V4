---
name: keep-calendars-the-same
description: Keep the user's own calendar and the Case Organizer calendar the same. Use on a schedule, or when the user asks to match, sync or update calendars.
---

Case Organizer leads for everything about a case. The other calendar is where the user looks.

1. Read Case Organizer with calendar, from today for 90 days. Read the same days in the user's own calendar.
2. Each entry you write in the other calendar ends its description with a line of its own: "Case Organizer 123", where 123 is the entry's id. Match by that line, never by title alone. An entry that repeats has the same id on each of its days; match it by id and day.
3. In Case Organizer but not in the other calendar: add it there. Title: the case, then what it is. Put court, court number, item number and purpose in the description. Without a start time it is an all-day entry.
4. In both but different: change the other calendar to what Case Organizer says. If the other one was changed by the user since, do not overwrite it; tell the user.
5. Cancelled or gone from Case Organizer: remove it from the other calendar, but only entries that carry that line.
6. In the other calendar without that line, and plainly a court date or deadline of a case that find_cases finds with certainty: add it with add_event, then write the line into the other calendar's entry. Everything else there is private: leave it, and do not mention it.
7. Never add the same thing twice. add_event says when it is already there.

Report only what changed and what needs the user's decision. If nothing changed, say so in one line.

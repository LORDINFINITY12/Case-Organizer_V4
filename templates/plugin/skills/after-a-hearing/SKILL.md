---
name: after-a-hearing
description: Note what happened at a court hearing in Case Organizer, with the order, what has to be done and the next date. Use when the user says what happened in court, gives a next date, or an order arrives.
---

1. Find the case with find_cases, then open_case. Take the hearing of that day from its hearings. If there is none, add it with add_event, kind hearing.
2. If there is an order as a file, use attach_order. It gives back the words of the order. If it is a scan, use read_file on the saved file.
3. Take from the order only what it says: what was ordered, who has to do what by when, the next date and what it is listed for.
4. Call note_hearing once with all of it. It enters the next hearing by itself, so do not add that date again.
5. If the order says a party was served, appeared or filed a reply, bring that party up to date with save_party.
6. If the order names a new court number, item or bench for the next date, put it on the next hearing with change_event.

If the next date or a direction cannot be read with certainty, say so and ask. When nobody can be asked, note what is certain and put the doubt in the hearing's notes with change_event.

Tell the user in a few short lines: what was noted, what has to be done by whom, and the next date.

---
name: open-a-case
description: Open a new case in Case Organizer from what the user says or from a petition. Use when a new matter or client comes in.
---

1. Look with find_cases whether it is there already. An appeal or a transfer to another court is a new case, linked to the earlier one with save_earlier_case.
2. Take the parties' names as they stand on the paper. Ask whom the office acts for if it is not clear: it cannot be changed later.
3. Call create_case with everything that is known. Leave out what is not.
4. Add the case number, diary number, CNR and bench with save_court_details, and each respondent with save_party.
5. Lay out its folders with make_case_folders for the kind of matter, and file the papers.
6. Enter the first date with add_event, kind hearing.

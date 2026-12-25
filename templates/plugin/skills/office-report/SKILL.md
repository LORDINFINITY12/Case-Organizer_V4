---
name: office-report
description: Make the office report for a case's next date in Case Organizer. Use when the user asks for an office report, a brief for the next date, or to prepare for tomorrow's hearings.
---

1. Call draft_office_report. Case Organizer fills in the court, last hearings, orders, what had to be done, parties and applications.
2. Read what matters for the next date: the last order with read_file, and anything filed since.
3. Write only two parts yourself: this_time, what is to happen on the next date, and notes, what the advocate should keep in mind. Plain, formal, short. No opinions on who will win.
4. If something in the draft is wrong or missing, correct it in the case itself (note_hearing, save_party, save_application, save_court_details), so that the next report is right too.
5. Call make_office_report with this_time and notes. Give the user the download address.

For all of tomorrow's hearings, take the cases from calendar with kinds hearing, and make one report for each.

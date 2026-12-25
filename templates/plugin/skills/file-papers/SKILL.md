---
name: file-papers
description: Put papers in the right folder of a case in Case Organizer. Use when the user attaches a document for a case, or one arrives for it by email.
---

1. Work out the case from the parties or case number on the paper and find it with find_cases. If two cases fit, ask.
2. An order made at a hearing goes to attach_order with that hearing's number. The brief of the case has the category Brief. A judgment to rely on goes to add_case_law if the whole office may need it, otherwise into the case as Case Law.
3. Anything else goes to file_in_case. Look with list_folder at the matters the case already has and use the same one. Pleadings go into Pleadings, annexures into Annexures, drafts into Drafts, certified copies into Court Copies, and orders of this matter into Judgments & Orders.
4. Give a title and the paper's own date, so that it is named like the others.
5. When a name is taken, ask whether it is a newer version of the same paper. Use version if it is, both if it is not.

Never delete or replace a paper without being asked. Say where each paper went.

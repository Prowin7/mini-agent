---
name: minimal-diff
description: Keep a change as small as possible so it is easy to review.
---
- Change only the lines the task needs. No renames, reformatting or reordering of untouched code.
- Match the file's existing style: indentation, quotes, naming, line endings.
- Prefer editing one function over adding a helper. Add a new file only when the task needs one.
- Do not add comments that restate the code, and do not remove existing comments.
- Before you finish, re-read each edited region once to check nothing else moved.

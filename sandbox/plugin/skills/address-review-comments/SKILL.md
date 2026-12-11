---
name: address-review-comments
description: Make the changes a reviewer asked for on an existing pull request, with small targeted commits. Use when the task is a /agent comment on a pull request.
---

# Address review comments

You are on the pull request's own branch. If you are resuming your earlier
session, you already know why the code looks the way it does. If not, read
the diff against the base branch first (`git diff origin/<base>...HEAD`).

## 1. Understand the request

- The reviewer's comment is in the `<review_comment>` tag. If it has a file
  path and line, and a `<diff_hunk>`, start there.
- Do exactly what was asked. If the request is ambiguous, pick the most
  conservative reading and say which one you picked.
- If the request conflicts with the ticket, the tests, or security, do not
  make the change. Explain why in your summary instead.

## 2. Make the change

- Change only what the comment is about. No drive-by refactors.
- Update or add tests for the changed behavior.
- Run the build and the tests the way CLAUDE.md describes, and fix what
  breaks.

## 3. Summarize

Use the platform summary format. The title should describe this follow-up
("Handle None amounts in refund service"). In the description, quote each
point from the comment and say what you did about it, or why you did not.

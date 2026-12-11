---
name: generate-unit-tests
description: Add meaningful unit tests to under-tested code without changing production code. Use when the task asks for test coverage or unit tests.
---

# Generate unit tests

The goal is tests that would catch real bugs, not a coverage number.

## 1. Find what to test

- Read CLAUDE.md for the test framework, the test command and conventions.
- If the project can produce a coverage report (pytest --cov, jest
  --coverage, JaCoCo...), run it and pick the least-covered modules with real
  logic: branching, parsing, money, dates, error handling.
- If the prompt names a module or a ticket, start there.
- Skip generated code, simple getters and setters, and framework glue.

## 2. Write tests

- Follow the existing test layout, naming, fixtures and helpers exactly.
- For each function, cover the normal case, boundaries (empty, zero,
  negative, max), and the error paths.
- Assert on behavior and values. A test that only checks "not None" or "no
  exception" is not enough.
- Mock only what crosses a process boundary (network, database, clock,
  filesystem), using the mocking style the repository already uses.
- Keep tests deterministic: no real network, no sleeps, fixed seeds and
  fixed clocks.

## 3. Do not change production code

If a test reveals a bug, do not fix it. Mark the test as an expected failure
using the framework's mechanism (for example `pytest.mark.xfail(strict=True)`)
and describe the bug in your summary, so a human decides.

## 4. Verify and keep it small

- Run the full test suite. Every new test must pass, or be an expected
  failure as above.
- Stay around 300 lines of new tests per run, focused on one or two
  modules, so the pull request is easy to review. Mention the next modules
  worth covering in your summary.

## 5. Summarize

Use the platform summary format. List the modules covered, the coverage
before and after if you measured it, and any bugs the tests found.

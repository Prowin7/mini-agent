---
name: fix-failing-pytest
description: Find why a pytest test fails and fix the code under test, not the test.
---
1. Read the failure: the test id, the assertion line, and the expected vs actual values.
2. Open the test and the function it calls. Work out by hand what the right result is.
3. Find the line in the code under test that gives the wrong result. Search for other callers before changing a shared function.
4. Change that code only. Do not edit, skip or loosen the test unless the task asks for it.
5. Run the test command once to check. If a different test now fails, your change broke it: look at that one next.
6. A test that failed before your edits and is unrelated to the task: leave it and say so in your summary.

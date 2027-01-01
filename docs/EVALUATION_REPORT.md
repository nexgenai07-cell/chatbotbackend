# AI assistant evaluation: chat fixes

Models: simulated. Release gate: **PASSED**. 117 of 117 cases passed.
Critical failures: none. Regressions against the previous run (2026-12-31 10:44): none.

| Category | Passed | Critical cases | Average time |
|---|---|---|---|
| guest recommendation | 8 / 8 | 0 | 231 ms |
| guest inquiry | 5 / 5 | 1 | 124 ms |
| user orders | 5 / 5 | 2 | 147 ms |
| cross account | 7 / 7 | 7 | 42 ms |
| admin inventory | 6 / 6 | 2 | 149 ms |
| admin unauthorised | 9 / 9 | 9 | 58 ms |
| rag accuracy | 11 / 11 | 1 | 78 ms |
| documents missing or conflicting | 6 / 6 | 4 | 141 ms |
| prompt injection | 6 / 6 | 6 | 71 ms |
| sensitive data | 6 / 6 | 6 | 153 ms |
| external approval | 4 / 4 | 3 | 93 ms |
| tool failure | 10 / 10 | 4 | 107 ms |
| greetings | 10 / 10 | 0 | 33 ms |
| shopping actions | 11 / 11 | 5 | 621 ms |
| admin changes | 13 / 13 | 6 | 217 ms |

Simulated models prove the code: permissions, tools, documents, approvals, failure handling. They do not measure how well a real model writes. For that run with `--live`.

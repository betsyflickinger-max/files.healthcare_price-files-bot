# Data accuracy audit, Layer 2 (independent round trip): 2026-12-21

audit/roundtrip.py, which shares no code with the bot. Random price lines as the pages carry them, traced back to the source.

## Insurer lines: 1284 sampled, 113 traced, 113 matched (100.0%)

| Verdict | Lines |
|---|---|
| not checked (time budget used up) | 1089 |
| match | 113 |
| not checked (read error) | 80 |
| source table not found | 2 |

## Hospital-file lines: 428 sampled, 427 traced, 427 matched (100.0%)

| Verdict | Lines |
|---|---|
| match | 427 |
| source file not found | 1 |

Insurer name check: 0 sampled lines where the file's own insurer name doesn't match the insurer shown.

Matched lines whose source row carries a caveat: expired 2, modifier 10

Every sampled line with its verdict: roundtrip.csv.
Seed 20261221; rerun with the same seed to get the same sample.

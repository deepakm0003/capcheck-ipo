# Accuracy

Scored against answer keys built by hand from the printed pages, 19 and 20 December 2026. **Across ten IPOs and
1,797 values, no wrong value is marked verified by the current code.**

| Document set | Values in key | Wrong values marked verified | Verified automatically | Right or sent to a person |
|---|---|---|---|---|
| Tonbo: RHP, price band ad, anchor letter, two NSE sheets | 510 | 0 | 432 of 504 (85.7%) | 100% |
| GVF RHP | 117 | 0 | 93 of 115 (80.9%) | 99.1% |
| Encube RHP | 207 | 0 | 137 of 203 (67.5%) | 100% |
| Svatantra RHP | 128 | 0 | 104 of 123 (84.6%) | 100% |
| Jindal Supreme RHP | 131 | 0 | 107 of 130 (82.3%) | 100% |
| Molbio Diagnostics RHP | 120 | 0 | 84 of 118 (71.2%) | 100% |
| Carlsberg India RHP | 153 | 0 | 109 of 153 (71.2%) | 100% |
| Krishna Buildspace RHP | 151 | 0 | 111 of 150 (74.0%) | 100% |
| Atomberg Technologies RHP | 115 | 0 | 75 of 113 (66.4%) | 91.2% |
| **Sagar Defence Engineering RHP (held out)** | 165 | 0 | 100 of 157 (63.7%) | 96.8% |

A value printed once, with nothing to check it against, goes to a person even when it is right. That is why
coverage is lower on RHPs whose peer and KPI figures appear only once. A figure invented where the document
prints [●] counts as a wrong value. All but the last row are development scores: the extractor was improved
while it was measured on those documents. Nothing in it has been changed because of Sagar Defence.

## First runs on prospectuses CapCheck had never seen

For six RHPs the key was written by hand before CapCheck had seen the document, and CapCheck was then scored on it
once. For the first five, the misses were fixed afterwards with general rules.

| RHP, first run | Values in key | Wrong values marked verified | Verified automatically | Right or sent to a person |
|---|---|---|---|---|
| Svatantra | 128 | 0 | 60.2% | 100% |
| Jindal Supreme | 131 | 0 | 3.1% | 61.5% |
| Molbio Diagnostics | 120 | 0 | 9.3% | 54.2% |
| Carlsberg India | 153 | 0 | 51.0% | 86.9% |
| Krishna Buildspace | 151 | 3 | 32.0% | 80.7% |
| Sagar Defence Engineering (latest) | 165 | 0 | 63.7% | 96.8% |

On the last three first runs, between a third and two thirds of the values were verified automatically. That, not
the first table, is what to expect on an RHP whose layout CapCheck has not met. The three wrong values on Krishna
Buildspace were peer company names, each joined from parts of two names that wrap over several lines; no figure was
wrong and marked verified. The reader now splits such names correctly, and a name that reads like parts of two
names can no longer be marked verified.

## Run it again

```bash
cd backend
python -m capcheck.evaluation.score --doc Tonbo_RHP.pdf:rhp:eval/answer_keys/tonbo_rhp.yaml
```

The answer keys are in [`backend/eval/answer_keys`](../backend/eval/answer_keys). The PDFs are public documents and
are not in the repository. The keys were built by the team and have not yet been checked by a second person.

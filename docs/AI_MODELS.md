# AI models

The AI does two jobs only: a second check of table row labels (it can send a value to review, never verify one) and
short background paragraphs for the IC note (rejected if they contain a number or advice wording). Accuracy is the
same with the AI off. Measured on the five Tonbo documents, 18 December 2026:

| Mode | Model | Values changed | Background paragraphs kept | Time | Cost |
|---|---|---|---|---|---|
| remote (public documents only) | OpenAI, configured in `CAPCHECK_OPENAI_MODEL` | 0 | 6 of 6 | about 1.5 minutes | about USD 0.013 per IPO |
| local_only | Qwen3 8B through Ollama, on a laptop CPU without a GPU | 0 | 3 of 6 (3 rejected by the number and advice guards) | about 7 minutes | none |
| deterministic_only | none | n/a | RHP passages shown as printed | about 30 seconds | none |

Two open-weight models were then measured on the eight RHPs scored by then, on one Tesla P100 GPU (19 and 20 December
2026, Ollama 0.12.6, `python -m capcheck.evaluation.ai_check`). Swapped labels are real row labels offered on
purpose as a field they are easily confused with; the model should reject them.

| Measure | Qwen3 8B (default) | Qwen3 14B |
|---|---|---|
| Correct labels accepted | 245 of 257 (95.3%) | 209 of 257 (81.3%) |
| False alarms (a correct label sent to a person) | 12 | 48 |
| Swapped labels caught | 187 of 228 (82.0%) | 213 of 228 (93.4%) |
| Background paragraphs kept by the guards | 17 of 33 | 21 of 33 |
| Average model time per RHP | 33 seconds | 57 seconds |

The 8B model is the default: it is faster and raises far fewer false alarms. The 14B model misses fewer swaps.
Neither reads or changes a figure, so neither changes the accuracy scores above.

To run the local model, install [Ollama](https://ollama.com), run `ollama pull qwen3:8b`, and set
`CAPCHECK_AI_MODE=local_only` (`CAPCHECK_OLLAMA_URL` and `CAPCHECK_OLLAMA_MODEL` choose the server and model).

## How the open-source models are used

| Setting | Value |
|---|---|
| Models | `qwen3:8b` (default) and `qwen3:14b`, open weights, Apache 2.0 licence |
| Served by | Ollama, on the bank's own server or a laptop |
| Reply format | A fixed JSON schema; the reply is checked before anything uses it |
| Temperature | 0 |
| Reasoning trace | Off, so the reply is only the answer |
| Tools given to the model | None |
| What it sees for the label check | Short row labels and field definitions, never page text |
| What it may answer | matches, does not match, or unsure |
| Record kept | Hashes of the prompt and reply, tokens, time and the route, in the audit log |

## Were the models trained?

No. No model was trained or fine-tuned, and no model weights change. The models are used as published, with our own prompts,
guards and measurements around them.

What does improve with use is the set of reading rules. When an analyst corrects a value and points at the page,
CapCheck proposes the name of that row as another name for the field. A second person approves or rejects it. Approved
names become a new version of the rule set, recorded in the audit log, and can be withdrawn. Every learned rule is a
row name a person can read, with the page it came from and who approved it.

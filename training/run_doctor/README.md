# Run Doctor: the first governed training loop

A small model that reads the loss curves of a training run and names what went wrong: healthy, diverging, too slow,
overfitting or unstable. It is a narrow classifier of about 250 numbers, not a language model and not a BLUX release.

**Data.** 1,250 logistic regressions, really trained under known conditions (`data.py`). Nothing from outside, no personal data,
rebuilt from seeds. The label is the condition, not a reading of the curve, so some runs cannot be told apart.

**Loop.** Rules read the validation mistakes and propose the next experiment (`loop.py`). The control plane checks it
against its policy and budget, runs it apart, and allows two looks at the test runs. A candidate that beats every baseline by
0.02 macro F1 and finds at least 60% of each kind is registered. Promotion needs the owner's signature and has not happened.

## Result of 2026-12-30

Phone, Debian under PRoot, one ARM64 core, Python 3.13, standard library only. Seven experiments, 6 seconds of computing.

| On 500 unseen runs | Macro F1 | Accuracy |
|---|---:|---:|
| Always the same answer | 0.067 | 0.200 |
| Rules with limits fitted to the training runs | 0.832 | 0.830 |
| **Candidate** (12 hidden units, all features) | **0.930** | **0.930 ± 0.011** |

It misses overfitting most often (recall 0.86). Full record: [evidence](evidence/2026-12-30-report.json).

**What this does not show.** All runs come from one kind of model, so nothing is known about curves of large networks. The proposer
is a set of rules, not learned. The worker had neither its own account nor its network taken away here (`network_isolated: false`,
`account_separated: false` in the record). The margin was fixed before training, the task by the same author as the rules.

## What larger work would take

This needs no more hardware. A useful language model does: fine-tuning a 1 to 3 billion parameter open model with adapters is
usually hours on one 24 GB GPU; training one from nothing is far beyond a phone. Either needs the owner's decision on cost, data and base model licence.

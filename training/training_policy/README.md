# Training policy: what should be changed about this training run?

A small learned policy. It sees the curves and settings of a training run and either proposes one of nine fixed changes or
leaves the run alone. It is a forest of regression trees, not a language model and not a BLUX release. It changes nothing by
itself: the control plane runs what it is allowed to run, and only the owner can put a model to use.

## Data

`lab.py` really trains small models (linear, polynomial, one hidden layer) on made-up tasks. After the first half, the same run
is continued once under every possible change with the same computing budget. So the worth of a change is measured, not
judged by a rule. It is measured on 200 examples that neither training nor the visible curves contain.

- **Rights.** Everything is generated here; no outside data, no personal data, no model output.
- **Splits.** Each kind of task is in one split only: 5 kinds for training, 2 for validation, 2 for the test, 2 held out. All
  seeds of a kind stay together.
- **What the policy sees.** Curves, learning rate, decay, batch size, sizes, number of classes. Never the kind of task, the seed
  or any result.
- **Storage.** Records stay outside Git. `manifest.json` pins them; `dataset.py build` makes them again.

## Fixed before the data was built (2027-01-02)

The commit that adds this file has neither data nor results.

1. Validation chooses among at most 8 experiments. The test is looked at once, for that one candidate. The holdout is looked at
   once, only if the test was passed.
2. Measure: the loss after the change compared with going on unchanged, as a share of the loss of always giving the average answer.
3. To pass, on the test and again on the holdout, the candidate must
   - beat each opponent by at least 0.01, with a 95% interval above zero: going on unchanged, a random change, the best single
     change, Run Doctor with the obvious remedy for each name, and an engineer's rules fitted to the same training tasks;
   - gain on every kind of task;
   - do harm (loss up by more than 0.02) in at most 10% of all decisions.
4. A failed test is the result. It is reported, and no second candidate is tried on the same tasks.

## Result (2027-01-02): not accepted

1,180 runs were measured, with about ten continuations each. Eight experiments were used; the best on validation went to the test.

| Mean gain, 200 runs each | Test | Holdout |
|---|---|---|
| **Learned policy** | **0.229** | **0.474** |
| Engineer's rules, fitted to the same tasks | 0.214 | 0.480 |
| Best single change for everything | 0.148 | 0.419 |
| Run Doctor with the obvious remedies | 0.192 | 0.106 |
| A random change | -0.008 | -0.003 |
| Going on unchanged | 0 | 0 |
| Best possible choice | 0.289 | 0.536 |

- **The test was passed:** lead over the fitted rules 0.015 (95% interval 0.004 to 0.028).
- **The holdout was failed:** lead over the fitted rules -0.006 (-0.024 to 0.010). Everything else was beaten there too.
- So the policy is not registered and not promoted. On these tasks a few fitted rules do as well as the learned model and are
  easier to check.
- It did harm less often than the rules (holdout 7.5% against 14%, test 6.5% against 10.5%). This was seen afterwards and was
  not a pass mark. It is a question for a new experiment, not a success of this one.
- All four protected kinds of task have now been seen. Another candidate needs new kinds of task and a new protocol.

**Limits.** Small made-up tasks, one change per run, decided at half time. It says nothing about training language models.
The worker ran under the same account and with the network reachable, as the policy of this experiment allowed.
Full record: [evidence](evidence/2027-01-02-report.json). Trained models are not published.

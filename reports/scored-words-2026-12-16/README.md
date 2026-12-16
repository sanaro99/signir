# Scored missing words, 2026-12-16

Results of `signir/scorer.py`, model `levels-2026-12-16`, cut-off 0.675. Aggregate numbers only.

The human glosses are treated as correct, so any alarm on them counts as a false alarm. Each planted error changes one
thing in a correct gloss. It is caught when the changed gloss raises an alarm that the correct one did not.

| | 127 sealed pairs | 150 development pairs |
|---|---|---|
| Source | NCSLGR, 121 documents | ASLLRP and NCSLGR, 40 documents |
| English words per sentence | 6.1 | 12.1 |
| Alarms on correct glosses | 9 of 127 (7%) | 27 of 150 (18%) |
| Planted errors caught | 569 of 683 (83%) | 285 of 652 (44%) |

| Planted error, 127 sealed pairs | Caught |
|---|---|
| NOT sign added | 78 of 78 |
| NOT sign dropped | 8 of 8 |
| Person or thing swapped | 106 of 112 |
| Person or thing dropped | 104 of 112 |
| Action swapped | 63 of 84 |
| Random sign replaced | 96 of 127 |
| Random sign dropped | 95 of 127 |
| Roles reversed | 17 of 33 |
| Number changed or dropped | 2 of 2 |

## How the sets were used

- **Training:** 1,898 open pairs with planted errors. No reserved document is in them.
- **150 pairs (`heldout-v1`):** nobody read the sentences and nothing was trained on them, but scores on this set guided
  development. They are development pairs now, not a final test.
- **127 pairs:** the other unused sentences of the reserved documents. This model ran on them once, after it was frozen.
  No untouched reserved sentences are left.

Errors were planted by us. How often the checker catches real translator errors is not measured yet; that needs human
labels.

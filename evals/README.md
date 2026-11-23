# Evaluation helpers (`evals/`)

`small_model_harness.py` scores *recorded* answers from cheap / small models against a frozen labeled set,
so a router task (wake the on-duty agent? is this message a correction? where does this report go?) is only
handed to a small model after it has cleared a pass bar tied to the cost of its mistakes. It never calls a
model; feed it the answers you recorded. See the module docstring for the five rules (negatives in the set,
a dumb rule baseline as a contestant, error-cost pass bars, incomplete runs can never pass, unparsed output
scores as the safe answer).

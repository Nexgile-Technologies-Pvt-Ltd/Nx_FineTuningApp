# Scenario 10: distillation

A larger open model writes the answers, and a smaller one learns from them. Nobody writes an answer by hand. The report then compares the teacher, the untuned student and the distilled student.

```
uv run python tests/acceptance/run.py 10             # in a browser
uv run python tests/acceptance/run.py 10 --window    # in the desktop window
```

It takes about a minute and a half and needs no graphics card. The models are played by a small server in the test, and `models.ts` plans what each of them gets right. So its numbers prove the path, and say nothing about real models. [E22.10](../../../docs/decisions/E22.10.md) says what is real.

## By hand, with two real models

This part needs a computer with an NVIDIA card (24 GB or more) or a Mac with Apple Silicon (64 GB or more). It has **not been run** yet.

1. Install the packs for training and for the model server under Compute.
2. In the catalogue, choose an open teacher whose licence allows it, such as Granite 4.2 30B, and a student, such as Granite 4.2 3B. Download both.
3. Make a model line with a test set of at least 200 cases that people wrote. Do not make a dataset.
4. Open Distillation, add a file with at least 1,000 real questions and no answers, and give a budget. Start it.
5. Approve the teacher under Decisions when the app asks for it.
6. Copy the report into the issue, whatever it says, with the graphics card and where the questions came from:

| Model | Passed | Against the distilled student | Cost of 1,000 answers | Time for an answer |
| --- | --- | --- | --- | --- |
| Untuned student | | | | |
| Distilled student | | | | |
| Teacher | | | | |

7. Copy the table "What the teacher cost" too, and compare its sum with the row of the teacher under Costs, added up by "Model or GPU". Both have to be the same.

# Sample data for the screens of a distillation and their tests

Everything here is made up: the models, the prompts and the numbers. Nothing is a result.

| File | What it is | Who reads it |
| --- | --- | --- |
| `start-options.json` | What `GET /distill/options` answers for the stand-ins | The test of the start screen. The engine's test checks that the API still answers this |
| `start-choices.json` | What the start screen sends after somebody chose prompts, a budget, a sample and three settings | The test of the start screen compares its request with it. The engine's test sends it to the API |
| `start-run-file.yaml` | The run file that the engine makes from those choices | The engine's test compares it with the file from the screen's choices and with the file from a program that sends only what it changed (DST-1, TRN-15) |
| `test-results.json` | What the engine says about seven made-up tests of a teacher and a student, one for each outcome (DST-2) | The test of the run page shows each of them. The engine's test checks that it still says this |
| `reports.json` | What the engine says at the end of a distillation: one made-up comparison of four models for each verdict, and one that is still under way (DST-7) | The test of the run page shows each of them. The engine's test checks that it still says this |
| `general-skills.json` | What the engine says about general skills after a distillation, and about seven made-up repairs, one for each result and one that is still under way (DST-12) | The test of the run page shows each of them. The engine's test checks that it still says this |
| `several-teachers.json` | What the engine answers about one made-up distillation with two teachers: its plan, the run, the test, the answers with a pair that contradicts itself, and the report (DST-13) | The test of the screens for several teachers shows each of them. The engine's test checks that it still says this |
| `teacher-answers.json` | Two made-up answers to each of ten prompts, with planted refusals, repeats, a loop, an answer that was cut and answers that their passage does not support, and the reason that each has to get (DST-5) | The engine's tests of the filters and of a whole run |

The ID of the prompts is a new one at each start, so the files hold a made-up one.

After a change on purpose, write all files but `start-choices.json` and `teacher-answers.json` again:

```
NX_UPDATE_FIXTURES=1 uv run pytest engine/nx_engine/modules/distill/tests/test_same_file.py engine/nx_engine/modules/distill/tests/test_gap.py engine/nx_engine/modules/distill/tests/test_report.py engine/nx_engine/modules/distill/tests/test_general.py engine/nx_engine/modules/distill/tests/test_several.py
```

# Sample data for the comparison of precisions, of a student with its teacher, and of adapters

Everything here is made up. Nothing is a result. The files say so in `about`, and the screen shows "Sample data".

| File | What it is |
| --- | --- |
| `precisions.json` | What `GET /projects/lines/{id}/precisions` answers for an invented model in 16, 8 and 4 bits |
| `student-and-teacher.json` | What `GET /projects/lines/{id}/student-and-teacher` answers for an invented distillation |
| `layer-changes.json` | What `GET /projects/lines/{id}/layers` answers for two invented adapters on a model with 16 layers |

What is planted in them:

- In 4 bits the model loses clearly on "Dental claims", and nowhere else. In 8 bits it loses nothing that is more than chance.
- "Glass claims" has 12 cases, which is too few to judge.
- The teacher is wrong on 24 of 60 dental claims. The student makes the same mistake on 22 of them, so here a high agreement is a problem.
- The student comes closer to its teacher until step 42, and then moves away again. The student of step 42 was kept.
- Adapter v3 leaves out layers 0 to 3 and changes layer 13 most. Adapter v2 covers every layer and changes them far more evenly.

The story is told in `compared.py`, and for the adapters in `adapters.py`, both in `engine/nx_engine/modules/projects/tests/`. After a wanted change, write the files again:

```
NX_WRITE_SAMPLES=1 uv run pytest engine/nx_engine/modules/projects/tests -k "of_the_screen"
```

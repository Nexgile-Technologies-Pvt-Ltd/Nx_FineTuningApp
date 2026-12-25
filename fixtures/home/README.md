# Sample data for the home screen and its tests

Everything here is made up. Nothing is a result. The file says so in `about`, and the screen shows "Sample data".

| File | What it is |
| --- | --- |
| `week.json` | What `GET /projects/home/value` answers for the week from 30 November 2026 in Berlin: 90 invented requests and 2 GPU hours, against the invented prices of the stand-in for `pricing` |

The sums are made by hand in `engine/nx_engine/modules/projects/tests/test_value.py`. That test compares the file with the answer of the engine. After a wanted change, write the file again:

```
NX_WRITE_SAMPLES=1 uv run pytest engine/nx_engine/modules/projects/tests/test_value.py -k sample_of_the_screen
```

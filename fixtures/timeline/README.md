# Sample data for the timeline of a model line

Everything here is made up. Nothing is a result. The file says so in `about`, and the screen shows "Sample data".

| File | What it is |
| --- | --- |
| `line.json` | What `GET /projects/lines/{id}/timeline` answers for 90 days of an invented model line, up to 24 December 2026 |

What is planted in it:

- On 6 November `v3` replaces `v2`, and the share of good live answers falls from about 88% to about 74%.
- Three minutes later another routing policy becomes active.
- On 20 October the judge changes. On 17 November nobody sends a request. Before 3 October a rule has removed the results.
- From 8 December on, a new task takes a growing share of the questions. From 1 December the baseline is cheaper.

The story is told in `engine/nx_engine/modules/projects/tests/live_line.py`. After a wanted change, write the file again:

```
NX_WRITE_SAMPLES=1 uv run pytest engine/nx_engine/modules/projects/tests/test_timeline.py -k sample_of_the_screen
```

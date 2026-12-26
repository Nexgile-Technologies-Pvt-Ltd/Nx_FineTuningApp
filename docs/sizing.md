# How large a team server has to be

For the person who plans a [team server](../server/README.md). The numbers come from one full-size run with made-up data ([#34](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/34)). Everything that is a calculation and no measurement says so. How we measured, and what was slow, is in [decisions/E02.6.md](decisions/E02.6.md).

## The size we planned for (NFR-8, proposed)

| What | How much |
| --- | --- |
| Documents | 50,000 |
| Pairs of question and answer, in one dataset | 5,000,000 |
| Tokens a month | 20 billion. That is 10 million requests of 2,000 tokens each (proposed) |

## What it was measured on

One virtual machine for everything: the server, the gateway, PostgreSQL, the storage and the callers. 4 processor cores (Intel Xeon, 2.1 GHz), 16 GB of memory, Linux. PostgreSQL 16 ran with the settings that it comes with, so with only 128 MB of memory of its own. A real installation has a database on a machine of its own, and should be faster. We have not measured one.

## What it needs at that size

| Part | Measured | What we recommend |
| --- | --- | --- |
| Memory of the server | 0.5 GB for the screens. 7.0 GB for a while, when one row of the dataset with 5 million pairs has changed and all its rows are compared again | `resources.limits.memory` in the chart: 4 GB, as it comes, up to about 2 million pairs in one dataset (calculated from 1.6 GB at 500,000 pairs and 7.0 GB at 5 million). 10 GB for 5 million |
| Processor of the server | An import, an export or a check keeps one core busy | 2 cores (calculated: one for that work, one for the screens) |
| Database | 20 GB after the first month | 150 GB for the first year (calculated, see below) |
| Storage | 10 GB, with two exports of the large dataset in it | Your documents and models decide this. Ours were small texts |
| Gateway | 300 requests a second with at most 23 ms more at p95. That is 78 times the planned average of 3.86 a second. At 400 a second it added more than 1 s | One, as it comes |

**What makes the database grow.** Measured sizes, and what follows from them for 10 million requests a month:

| | Size | It is kept | After a year (calculated) |
| --- | --- | --- | --- |
| The log of requests | 0.65 GB for each million requests | 90 days, a setting of the router | 20 GB |
| The ledger of costs | 0.69 GB for each million requests | always | 83 GB |
| Pairs | 1.3 GB for each million pairs | until somebody deletes the dataset | 6 GB |
| Documents and everything else | 0.4 GB for 50,000 documents | until somebody deletes them | 0.4 GB |

## How long things take

| What | Time |
| --- | --- |
| Read 50,000 new documents from a bucket | 51 minutes |
| Look at them again when nothing has changed | 8 seconds |
| Send a file with 5 million pairs | 1.7 minutes |
| Read it into a dataset | 47 minutes |
| Find a text in all 5 million pairs | 13 seconds |
| Change one row of that dataset, until all its checks are done | 22 minutes |
| Export 5 million pairs | 9 minutes |
| The first backup: 45.7 million rows and 100,000 files, 24 GB (4.3 GB in the backup) | 22 minutes |
| Each backup after it, with nothing new | 2.6 minutes |
| Bring all of it back into an empty server | 24 minutes. The target is 4 hours (proposed) |

## How fast the screens are

Each of the 32 main lists was asked 20 times or more. The target is under 2 seconds for 95 of 100 answers (p95, proposed).

| Who looks, and what happens meanwhile | Home, value | Home, model lines | The slowest of the 30 other lists |
| --- | --- | --- | --- |
| The project with nearly all the data | 1.2 s | 1.9 s | 1.2 s (find a text) |
| A small project beside it | 1.2 s | 0.3 s | 0.1 s |
| A small project, while 5 million pairs are read (before the requests of a month were there) | 1.7 s | 0.6 s | 0.3 s |
| A small project, while 5 million pairs are exported | **3.7 s** | 1.5 s | 0.5 s |
| A small project, while 5 million pairs are checked | **6.2 s** | **2.4 s** | 0.5 s |

The two rows with a time over the target are open. Export and check run inside the engine, and the import, which has a process of its own, shows that it can be done without a wait. dev24 has the numbers ([#11](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/11)).

## What becomes slow first

**The totals of the request log on the home screen.** The app added up the whole log at each look:

| Requests in the log | Home, value (median) |
| --- | --- |
| 500,000 (1 billion tokens) | 1.1 s |
| 1,000,000 (2 billion tokens) | 2.8 s, over the target of 2 s |
| 10,000,000 (20 billion tokens, the planned month) | 16.5 s |

So it became too slow **between 500,000 and 1 million requests**, about a tenth of a planned month. Since 25 December 2026 the router keeps running sums ([#19](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/19)), and it takes 1.0 s at 10 million.

**Not in the app yet** are the same kind of sums for the ledger of costs, which wait for dev6 ([#7](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/7)), and the faster pages of a dataset with millions of rows, which wait for dev24 ([#11](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/11)). Until then the overview, the mix and the search of a dataset with 5 million pairs take 9 to 15 s. The times for reading documents and pairs come from the code that is in the app today. **All other times on this page are with these changes.**

After that, the next limit is the memory of the server while it compares millions of pairs, see above.

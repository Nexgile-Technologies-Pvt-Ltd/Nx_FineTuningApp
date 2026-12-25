# Scenario 1 by hand, on a real SharePoint site

The automatic test plays SharePoint and the models. This guide is for a run with the real ones. It takes about an hour, and most of it is waiting.

**The state of this guide:** nobody has done this run yet. Its steps are the ones of the automatic test, which works on Linux.

## Before you start

- A SharePoint site for tests, and an administrator who follows the [guide for SharePoint](../../../engine/nx_engine/modules/sources/guides/sharepoint.md). Do not use a site with documents of real customers.
- A connection to a teacher whose licence allows training, or one that runs on your computer. A paid one costs money: about 4 short questions for each passage, so about 400 for this folder.
- The app with the document reader. The screen **Documents** offers to install it.

## 1. Put the made-up files on the site

```
uv run python tests/acceptance/scenario_01/documents.py /path/to/an/empty/folder
```

It writes the 100 files of the test, and `files.json`, which says for each file what should happen to it and which file it is a copy of. Upload the folder, without `files.json`, to a library of the site.

## 2. Go through the app

| Step | On the screen | It is right when |
| --- | --- | --- |
| Connect | **Sources**, **Connect a source**, **In SharePoint**. Choose the library | The page shows 100 files before anything is stored |
| Say yes | **Start the first sync**, then **Decisions** | Nothing came in before the decision |
| Sync, and break it | Start the sync, and switch the network off after a few seconds | The page says why it stopped. After **Sync now**, no file is there twice |
| Read | **Documents** | 95 files are "Ready". Five are left out, and say why: empty, cut off, not complete, with a password, and a film. The automatic test has a sixth, with harmful software. Here it is a harmless file, and it is read |
| Clean | **Curation**: privacy, categories, copies, passages | `files.json` names the copies: `same_file`, `same_text` and `near_copy` go, `other_number` stays, and `same_meaning` is yours to decide |
| Write questions | **Datasets**, **New dataset** | Every pair has a passage |
| Look at pairs | Open 10 pairs of different files, and their documents | The answer stands in the passage, on the page that the pair names |
| Count | The funnel on the page of the model line | 100 documents at the start, and the approved rows of the dataset at the end. Each step takes over what the step before it left |
| Change one | Change an amount in one text file on the site, and sync again | Only the pairs of this document are marked |

## 3. Write it down

Add to [#204](https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/204): the system, the hardware, the version of the app, the teacher and its version, what was right, and what was not. No names of people, no addresses of your site and no secrets.

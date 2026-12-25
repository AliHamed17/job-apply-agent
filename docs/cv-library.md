# CV library

The main copy of every CV is in the owner's Google Drive, in the folder
**Job CV Library**. The PC that sends applications has a copy in
`job-agent\cv_library`. CV files are not in this repository while it is public.

## Folders

| Google Drive | On the PC | Contents |
| --- | --- | --- |
| `1 General CVs (latest)` | `General` | One CV per kind of role |
| `2 Company CVs (latest)` | One folder per company | CVs made for a company or a job |
| `3 Older versions by month` | Not copied | Replaced versions, in `YYYY-MM` folders |
| `4 New CVs (drop here)` | Not copied | New CVs waiting to be filed |

The Google Sheet **CV map** in the same Drive folder lists the CV for each job,
the CV for each kind of role, every file and all changes.
[cv-library/roles.csv](../cv-library/roles.csv) is the public copy of the general
role rules.

## File names

- General: `<Name>_<Role>_CV.pdf`. The role is the `cv` value in `roles.csv`.
- For one job: `<Name>_<Company>_<Role>_<Job number>_CV.pdf`. The job number is
  how a run finds the file.

## File a new CV

1. Look in `4 New CVs (drop here)`.
2. Move the version it replaces to `3 Older versions by month`, in the folder of
   the current month.
3. Put the new file in the general or company folder, with the same file name as
   the version it replaces.
4. Copy it to the PC library. Do not copy older versions there, because a run uses
   the newest file that holds the job number.
5. Update the CV map: the job or role row, the file list and the change log.
6. If a general role rule changed, update `roles.csv` in a pull request.

## Time in the current job

One sentence in each CV says how long the owner has been in the current job. Do not edit
PDFs by hand for it: `cv-update` changes only the words that aged, zips the originals under
`Monthly_Updates/` and leaves sent copies alone. See
[CV auto-update](job-hub.md#cv-auto-update).

## Relation to `cv_routing.yaml`

The application service still uses its own ignored `cv_routing.yaml` and `cvs/`
directory, described in [cv-routing.md](cv-routing.md). `roles.csv` does not
change that routing.

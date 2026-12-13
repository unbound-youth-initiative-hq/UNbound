# Running UNbound

Sign in at `/admin/` to open the **Coordinator workspace**. Its shortcuts depend on your staff permissions.

| From the Admin home page | What you can do |
| --- | --- |
| **Assignments** | Choose **Assign work** to create a task or **Manage assignments and email drafts** to open the task list. **Overdue assignments** opens the same list filtered to overdue work. |
| **Scheduling** | Choose **Open a WhenBound poll** to collect availability or **Publish a confirmed meeting** once the time is set. **Active WhenBound polls** lists the open polls. |
| **Fellows and cohorts** | Open **Fellows and awards** to update a fellow or award a badge, **Cohort projects and phases** to update a cohort, or **Generate invitations** to create single-use codes. |
| **Resources** | Choose **Publish a resource** to share a link, **Manage resources** to edit its audience or publication status, or **Manage cohort resources and pins** to review cohort links and pins directly. |

Home shows overdue UNbound assignments and how many individual or team registrations they cover. Other shortcuts lead to active polls, polls waiting for responses, unassigned fellows and available codes. Expand **Program setup and all records** for the full catalog or **My recent changes** for your history.

On a filtered list, choose **Pin this view to Home** and name the shortcut. Use **Unpin** on Home to remove it. Shortcuts store filters and search terms for this staff account in the current browser. Avoid sensitive searches on a shared computer. Searches for invitation codes cannot be pinned.

## Invitations and rosters

1. Open **Generate invitations**. Choose **A specific cohort** for automatic placement at registration, or **Unassigned fellows** for later placement. The second choice hides and clears the cohort.
2. Enter **Number of codes** from 1 to 100. The default is one single-use fellow code. Under **Advanced options** you can set a role, expiration in Monterrey time, or uses per code. A single code can have a custom value. Codes are converted to uppercase.
3. Review the summary and click **Generate invitations**. Choose **Copy this batch** on the next page. This creates codes only. Share them privately. Retrying the same submission returns the original batch. Start a fresh form to create another batch.
4. **Manage invitation codes** separates available, used up, expired and disabled invitations. Use **Disable selected invitations** to retire codes, or **Advanced single code** to create a single invitation directly.

For a transfer, open **Fellows and awards**, select people and click **Assign to cohort**. Choose the destination, review the names and current cohorts, then confirm. Personal registrations and completed work stay with each fellow. Current membership controls the cohort filter, new work and the visible polls. Team tasks belong to the cohort.

Open **Cohort projects and phases** to see the roster, usable codes and open registrations. To archive a cohort, clear **Is active**, save, review the counts and confirm. This disables remaining invitations and stops new distribution to that group. Shared resources, pins and polls are hidden. Ordinary existing tasks and earned progress remain. Reactivation resumes eligible automatic assignments. Disabled codes stay disabled.

## Security update alerts

The **UNbound update audit** GitHub Actions workflow checks the resolved dependencies on `basic-launch` every Monday at 9:17 a.m. Monterrey time. It fails when an update needs review, the scan cannot finish, or the recorded Render Python patch is missing or behind the latest 3.14 patch available to GitHub Actions. A dependency PR into `basic-launch` gets its own check.

1. Put `.github/workflows/dependency-audit.yml` on GitHub's default branch `main` to enable the schedule and manual runs. Include it on `basic-launch` for dependency PR checks.
2. In repository **Settings → Secrets and variables → Actions → Variables**, set `UNBOUND_RENDER_PYTHON_VERSION` to the exact Python version from the live Render build log. Update it after deploying a new Python patch.
3. In your GitHub notification settings, enable **Actions** and opt into failed workflow runs. Scheduled notifications go to the account that enabled the workflow or last changed the schedule. Run **UNbound update audit** once from the **Actions** tab to confirm setup.

For a dependency alert, open **Audit resolved dependencies** in the failed job. The table lists each affected package, installed version, advisory ID and available fixes. If the scan itself failed, resolve that error and rerun the job. To reproduce the check, install the branch's requirements into an empty temporary directory with `python -m pip install --target <directory> -r backend/requirements.txt` and run `pip-audit --strict --path <directory>`. Test the updated pins and open a dependency PR. For a Python alert, verify the Render runtime and release notes before updating `PYTHON_VERSION`.

## Task email drafts

1. Open **Admin → Tasks**. To narrow the list, search by task or fellow, or filter by cohort, scope, source, status, or deadline.
2. **Prepare overdue drafts** includes overdue, incomplete UNbound tasks matching the filters across all pages. Check **Include self-created tasks** to include personal work, or filter specifically to self-created tasks. For specific work, open an assignment or **All registrations** and select rows. The button now prepares drafts for selected incomplete registrations, including future and undated work.
3. Expand a draft to review its **To**, **Subject**, and **Message**. Personal tasks are grouped into one draft per fellow. Shared team tasks are grouped into one draft per cohort, with eligible members together in **To**, so those recipients can see each other's addresses. Drafts use active fellows’ verified Google sign-in addresses. The preview reports fellows skipped for a missing verified address.
4. Use **Customize all drafts** to add an introduction and optional subject. The placeholder `{name}` uses each fellow or cohort label. Apply to all drafts, then adjust individual messages. You can save or clear the template for this staff account in this browser. Avoid storing recipient information in templates.
5. Choose **Open in mail app**, then send from your mail app. Opening a draft sends nothing and creates no delivery record. For webmail or long drafts, copy the **To** and **Subject** fields and use **Copy message** for the body. You can also select and copy the text directly.

If the email button is missing from **Tasks**, the coordinator needs permission to view or change tasks and to change fellows.

## Badges and fellowship ranks

For a first run in a separate test environment, follow the [badge testing checklist](BADGE_TESTING.md). Existing badge rules stay in effect after migration.

**Set up the catalog.** Open **Badge rules and artwork**, select the badges you want to change and choose **Preview suggested fellowship rules**. Check the instructions and confirm. Only recognized manual badges with a suggestion will change. The preview preserves custom instructions, award dates, artwork, links and XP values. You can edit each rule and its instructions individually. Choose one of the 15 supplied illustrations or upload your own image.

| To recognize | What to do |
| --- | --- |
| First attendance | After a published meeting starts, open **Confirmed meetings → Take attendance**. Check the people present and save. The first save records absences too and freezes that meeting’s roster. Click the count to correct the roll. A WhenBound response only records availability. |
| A specific UNbound assignment | Set **Specific UNbound assignment completed** for automatic credit or **Specific UNbound assignment approved** for staff review. Link the individual task or the original bulk assignment. Only new completions count. A shared task automatically credits every active fellow in the cohort under the completion rule. Use approval to choose participants. |
| Evidence | Fellows choose **Submit evidence** in **Milestones**, write a short explanation and optionally include an HTTPS link. For BINGO, check the form responses independently before approving. |
| Help for another project | The helper shares **My nomination code** with a fellow in another cohort. The other fellow chooses **Nominate a fellow** and describes the help received. The code lasts 30 days. Staff see the submission. The nominee sees coordinator feedback. |
| An individual or group award | Select people in **Fellows and awards → Award badges**, choose the badges, add optional feedback, review and confirm. You can also open one profile and mark a badge **Earned**. Existing awards keep their dates and feedback. |

**Review submissions.** Open **Badges awaiting review** on Home or **Badge reviews and history**. Review the work, uncheck anyone who did not participate, and select **Approve selected**. Only recipients see approval feedback. **Request changes** requires a reason that all candidates can read. For a nomination, the nominee can ask for a new submission. For an assignment, reopen the task and mark it complete again when ready. **Close without award** ends a request without credit. Reopening or deleting a task closes its pending reviews. If a badge rule changes, close obsolete requests before collecting replacements.

**Correct a mistake.** Check the attendance roll or task first. Changing those records keeps previously earned badges intact. To remove an erroneous award, open the fellow’s profile and uncheck **Earned**. If an attendance, task-count, availability or phase condition still holds, the badge will unlock again when progress is calculated.

Under **Related task or resource**, choose a task, a bulk assignment, or an HTTPS resource URL. A bulk assignment opens each fellow’s own registration if they have one. Only the two specific assignment rules use this link to trigger credit or review. A plain HTTPS link at the end of a legacy description appears as **Related resource**. Resource links are visible before the badge is earned. A task-count rule requires at least one completion. Phase rules match the exact phase and follow its name if it changes.

Mission Control and Milestones show the fellow’s rank from their earned badge count. Milestones shows XP, award dates and the number of badges needed for the next available rank. New awards appear in a one-time dashboard notice. Manage the cohort’s **Current phase** separately under **Cohort projects and phases**.

| Earned badges | Fellowship rank |
| --- | --- |
| 0 | Pioneer • Level 1 |
| 1–3 | Explorer • Level 1 |
| 4–6 | Trailblazer • Level 2 |
| 7–8 | Visionary • Level 3 |
| 9–11 | UNbound Legend • Level 4 |
| 12 or more | Constellation • Level 5 |

## Program records

The launch configuration uses Google for identity only. Fellows still use invitations, UNbound assignments, manual meeting availability, cohorts/phases, badges and personalization. Drive browsing/shared-file discovery, Calendar events/conflict highlighting/import, and Google Tasks mirrors are deferred. Staff can share ordinary Drive or Calendar links separately using Google’s sharing permissions. No Google Workspace subscription is required for this sign-in mode. See [LAUNCH.md](LAUNCH.md) for deployment and re-enabling details.

- **Cohort resources.** In Django Admin, open **Cohorts**, select a cohort and add a resource under **Cohort resources and pins**. Paste the HTTPS link and preview the card. Fellows see the link under **Resources**. Grant file or folder access in Drive, with Viewer for reading or Editor for contributing.
- **Cohort pins.** Fellows share files or folders in Drive, then paste the sharing link into **Resources → Cohort pins**. Fellows can unpin their own links. Coordinators manage pins in the cohort’s resources in Admin. The **Pinned by** field identifies pins from fellows.
- **Shared resources.** Publish a link from **Admin → Shared resources**. Choose **All cohorts** to include future cohorts or **Selected cohorts** to choose the audience. Display type defaults to the URL’s detected type and the icon defaults to the displayed type. Choose either field manually and check the **Fellow dashboard preview** before publishing. **All cohorts** includes active cohorts only and excludes unassigned fellows. **Appearance and scheduling** allows optional start and end times. Leave **Is published** checked to use the schedule. Review warnings when increasing an audience or repeating a link. **Visible to cohort** includes current global and targeted links plus published cohort pins. **Assigned directly** shows explicit cohort assignments. Clear **Is published** or use **Unpublish selected items** to withdraw a publication.
- **Confirmed meetings.** Add an event under **Admin → Confirmed meetings** with a cohort, start and end in Monterrey time, and an optional Google Meet link. Fellows see the event in **Next Up** and **Meeting Hub**, where they can download an `.ics` file. A downloaded event reflects the meeting at the time of export.
- **Fellows:** connect a user to a cohort/chapter and choose the fellowship role. Fellowship role does not grant staff access. Administrators grant Staff status and the UNbound coordinators group under Users. Token fields are excluded from the operator form.
- **Cohorts:** maintain dates, project details, goals, and select the current phase. Manage phase names, descriptions and order under Phases; the student roadmap uses the same catalog. Referenced phases cannot be deleted.
- **Assignments.** In **Admin → Tasks → Assign task to fellows**, choose an audience and complete the assignment form. For a bulk assignment choose **Include future eligible recipients** (default) or **Current recipients only**. The audience preview explains the completion rule. Assignments waiting for their first recipient appear separately. **Duplicate as draft** copies content and a published attachment without carrying over recipients or deadlines. Open **Bulk task assignments** to pause or resume automatic assignment. A team task has one shared completion, while an individual task has a separate completion per fellow.
- **Edit assignments and icons.** Pick an icon when assigning a task. To edit a one-off task, open its registration and select the task title. For a bulk task, open its registrations and choose **Edit assignment** to change the title, description, due date, or icon for current and future recipients. Each recipient keeps their completion status. Edit WhenBound details in the poll.
- **Review registrations.** **Admin → Tasks** shows one row per bulk assignment or WhenBound poll. Open its title to see each recipient and completion status. A shared team task lists the cohort members together under one status. **All registrations** opens the individual task list for actions across assignments. Search and filters carry through registration and back links. **Show all** clears them.
- **Remove an assignment.** Open a bulk assignment from **Tasks**, choose **Delete for everyone**, review the affected records, and confirm. This removes its current registrations, including completed work, and stops future assignment. To remove just one registration, select it on the registrations page and use **Delete selected tasks**. This excludes the recipient from automatic enrollment for that assignment. Under **Excluded recipients**, **Restore registration** creates a new pending task if still eligible. It cannot recover deleted progress. Deletion for everyone ignores list filters.
- **Unlinked UNbound tasks.** The task list groups older matching records by title, description, scope, and due date. Open the group and review the rows before selecting them for deletion. To enroll future recipients, select the copies of one assignment and run **Assign these existing tasks to future recipients**. Confirm the original audience. The existing task records and statuses stay in place.
- **Task attachments.** Open **Attached resource** when creating an assignment or a fellow task. Enter a title and HTTPS link, and use the preview to check the detected type and icon or change them. Fellows can update or remove attachments on their own tasks through **Edit task details**. For bulk work, edit the shared attachment on the bulk assignment. The link follows the task audience. Private Google files and forms still need access granted at the destination.
- **Task deadlines:** fellows enter dates and optional times in Monterrey time. The browser supplies the calendar and clock popups, so their appearance varies across browsers and operating systems.
- **WhenBound Requests.** Choose a cohort or all fellows. In **Possible meeting times**, use the date picker and **Add date** for each specific day, or leave **Specific dates** blank and enter a continuous range. The earliest and latest dates can span up to 42 days inclusive. Set the hours in Monterrey time. The end hour is exclusive and 24 means midnight. Set **Respond by** for the linked task or use the first meeting date by leaving it blank. **All fellows** includes unassigned fellows but excludes inactive cohorts. Preview the recipient count before saving. An active poll accepts late responses and an all-busy response counts as submitted. Changing the dates or hours after fellows respond requires confirmation to clear their responses and request them again. Changing recipients shows who would be added and removed. Former responses stay in history. Use **Duplicate as draft** for an independent poll, then select the audience, dates and **Is active**. The results panel ranks up to three one-hour slots from current submissions. **Create meeting** prefills an unpublished form. Select a cohort for an all-fellows poll and check for conflicts before publishing. On the poll list use **Repair linked tasks for selected polls** to reconcile registrations with submitted responses.
- **Reminder delivery records:** operators can inspect the status of existing batches under **Reminder deliveries**. Review any interrupted `sending` record before attempting a retry.

### Independent staff and fellow sign-in

Staff sign into `/admin/` with their staff username and password. Fellows sign into `/dashboard/` with Google, using an invitation only to enroll initially. Each fellow has an internal user record; this never grants Admin access. Admin and portal use separate sessions and separate session-backed CSRF secrets, so different people can be signed into the two areas in the same browser. Logging out of one area keeps the other signed in.

Admin login never creates a Fellow profile or links a Google identity. A staff member can also be a fellow if explicitly enrolled; staff permissions are assigned separately. Google identities are never automatically attached to existing local accounts merely because emails match. Explicit linking is available only to an authenticated portal account, using verified Google credentials and an invitation when enrollment is incomplete.

After upgrading to the isolated sessions, reopen both login pages once. Old shared cookies are ignored. This does not delete accounts, identity links, assignments, or invitations. A form opened before the upgrade may need reloading. CSRF protection remains enforced; an expired form provides a safe recovery page.

After migrations run `python manage.py setup_staff_group`. An administrator must grant Staff status and a group. **UNbound daily coordinators** supports routine edits, archiving and unpublishing without delete permissions. **UNbound coordinators** retains deletion for leads. Permissions combine across groups. Remove the lead group and any individual delete grants when switching someone to daily access. Existing staff memberships are unchanged by setup.

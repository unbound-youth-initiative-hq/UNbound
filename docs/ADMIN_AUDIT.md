# UNbound coordinator dashboard audit

December 11, 2026 · Django Admin · [Release reviewed](https://github.com/unbound-youth-initiative-hq/UNbound/commit/e593578da19252087cf1993e4d396fab715b52c2)

## Implementation follow-up · December 11

The findings below describe the original release. The local implementation addresses both sets of findings. Use the [updated coordinator guide](OPERATIONS.md) for the new controls.

| Step | Implemented locally |
| --- | --- |
| 1. Correct the results | Polls require an audience and confirm changes. Submitted responses determine completion. Task filters survive drill-down. Deadline editing follows the task source. Both invitation forms enforce the same eligibility rules. |
| 2. Simplify routine jobs | Home shows counts linked to the underlying records, personal shortcuts and four main actions. Coordinators can review transfers and manual awards, copy a batch, reuse a task or poll, pause enrollment, restore exclusions and prepare personalized drafts. |
| 3. Make publication deliberate | Scheduling suggests meeting slots and warns about overlaps. Shared resources support publication windows and visibility checks. Archiving a cohort reviews open work and disables remaining invitations. Setup includes a daily group without delete permissions. |
| 4. Keep query counts stable | Related records are fetched together. Poll and task counts use aggregates. Enrollment, task publication and poll repair use batched writes. [Regression tests](../backend/fellows/test_coordinator_workflows.py) cover the workflows and database query limits. |

### Verification

142 Django tests and 17 JavaScript tests passed locally. Django reported no system check issues or missing migrations. Static files collected with compressed manifest storage. Browser checks used an isolated Chrome profile at 1250 and 390 pixels with synthetic records, light and dark mode, keyboard navigation, back navigation, invitation creation, poll editing, roster actions, conditional fields, pinned filters and email drafts. No actual messages were sent.

The same synthetic data shape was measured before and after the changes. Each cell shows SQL statements for one Admin page request, including authentication and permission checks.

| Page | 1 record | 10 records | 30 records |
| --- | ---: | ---: | ---: |
| WhenBound before | 11 | 38 | 98 |
| WhenBound after | 8 | 8 | 8 |
| Invitations before | 9 | 18 | 38 |
| Invitations after | 8 | 8 | 8 |
| Grouped Tasks before | 8 | 8 | 8 |
| Grouped Tasks after | 9 | 9 | 9 |
| All registrations after | 10 | 10 | 10 |

Grouped Tasks now makes one additional query for assignments that have no registrations. Creating an assignment for 30 fellows used 10 statements including the enrollment recheck. Adding a fellow with 30 open cohort polls used 14 statements including the synthetic account and profile inserts. SQLite statement counts measure query growth. They do not predict production response times.

### Release checks

1. Take a verified database backup before applying [migration 0025](../backend/fellows/migrations/0025_coordinator_workflows.py). It adds publication dates and submission receipts, makes the existing all-fellows targeting explicit and reconciles linked task status with responses. It uppercases unambiguous invitations, preserves an existing exact uppercase match, and disables conflicting variants, malformed codes and codes for inactive cohorts. Review disabled invitations before distribution. Reversing the schema does not recover previous data values.
2. On staging, run `python manage.py migrate --noinput`, `python manage.py setup_staff_group` and `python manage.py collectstatic --noinput` from the backend. Group setup leaves memberships unchanged. Assign daily staff separately if appropriate.
3. Before promoting to Render, verify the query timings and concurrent enrollment, retry and poll edits against PostgreSQL. Verify that filters match recipient counts with staging data. Live Render, Google login and outbound delivery were outside these local checks.

---

## Original audit

**Keep the coordinator home and the existing Django forms.** The biggest problem is that a coordinator can choose one audience, see a different count on the next page, and end up preparing work for different people. The first release should make those actions predictable. The next should make frequent jobs faster.

**Keep what works.** The invitation generator already reveals the relevant fields. Task creation previews the number of fellows, bulk work supports late enrollment, and resource cards preview their appearance. WhenBound already asks before a schedule change clears responses. These are useful patterns for the rest of Admin.

**Start with three changes that need no new database fields.** Require an explicit poll audience, preserve task filters and remove invalid due-time controls. Then reconcile poll responses and invitation states before adding more options.

## What coordinators can do today

| Job | Safest current route |
| --- | --- |
| Invite fellows | Use **Home → Generate invitations**. The default is one single-use code. Use the generator for batches of up to 100. Avoid typing custom codes in **Add invite code**. |
| Open a poll | Pick a cohort and leave **Assign to all** unchecked. To reach everyone, explicitly check it and clear the cohort. Enter **Respond by** if the first meeting date would be the wrong task deadline. |
| Prepare reminders | Apply filters on the page where you will click the email button. Recheck the recipients after opening a group. Filter **Source → Assigned by UNbound** for program work only. Team recipients can see each other's addresses. |
| Edit a deadline | Use **Edit assignment** for bulk tasks and **Manage WhenBound poll** for polls. Leave **Due time** empty on both types of registration. |
| Retire a cohort | Review open invitations, polls and automatic assignments separately. Marking the cohort inactive leaves these in play. Avoid deleting the cohort as a shortcut. |

## First release · fix the surprising outcomes

Each finding below was reproduced using the standard coordinator role and synthetic data. The proposed behavior and acceptance checks are recommendations.

### 1. A blank WhenBound audience reaches everyone

With the cohort empty and **Assign to all** unchecked, saving an active poll created **4 tasks for 4 fellows**, including an unassigned fellow. Selecting cohort A and checking **Assign to all** also created four tasks. The poll retained A in its cohort column. A blank response deadline also produced a task due on the first meeting date.

**Change** — Use one required choice, **One cohort** or **All fellows**. Only show the cohort picker for the first choice. Display the number of recipients and the effective deadline beside the publish button. Reject missing or contradictory choices on the server. Show existing all-fellow polls explicitly when editing, including older blank-cohort records.

**Pass when** both ambiguous inputs create zero new tasks, a cohort reaches only its members, and the all-fellows preview matches the saved audience. [Poll form](../backend/fellows/forms.py#L62) · [Targeting and task creation](../backend/fellows/models.py#L661)

### 2. Opening a filtered assignment expands the email audience

One overdue assignment had four registrations. Filtering to cohort A showed one registration and produced one email draft. Following the assignment title discarded the filter. The same overdue button now produced **four drafts**. This prepares drafts only. Sending still requires the mail app.

**Change** — Preserve cohort, search, status, source, scope and deadline through drill-down and back navigation. Keep filter chips visible. Label actions with their scope, for example **Prepare 1 draft** and **Show all 4 registrations**. Keep **Delete for everyone** explicitly separate and show its full impact even when filtered.

**Pass when** the same filter yields the same recipient set before and after opening an assignment. Test the registrations link, all registrations, back navigation, selected rows and multiple pages. [Group links](../backend/templates/admin/fellows/task/change_list.html#L11) · [Registration and draft views](../backend/fellows/admin.py#L486)

### 3. A visible due-time field can break Save

Entering a time on a bulk registration or a WhenBound task returned **HTTP 500**, even with a due date. The database permits a time only for dated, self-created tasks. The same edits saved with time blank. The failing bulk edit also lost the attempted status change. The editor offers a color field even though UNbound cards always use brand blue.

**Change** — Show time only on eligible tasks. Validate invalid input in the form and preserve other entries on error. Keep the database rule. Show the UNbound color as a preview. Leave icon selection on the parent assignment.

**Pass when** a normal registration edit succeeds and an invalid time produces a field error without changing stored data. Cover one-off, bulk, poll and self-created tasks. [Editor](../backend/fellows/admin.py#L506) · [Deadline rule](../backend/fellows/models.py#L502) · [Card appearance](../backend/static/dashboard-utils.js#L93)

### 4. A submitted poll can still trigger an overdue reminder

Changing a linked task to Pending left the response intact and produced a draft for a fellow who had already submitted. Deleting the task and running the repair logic also recreated it as Pending. Switching a poll from A to B left two task rows for one current target. The old task was hidden from the former recipient, yet still counted as overdue. A new member entered the target count before their task appeared on the first poll-list request.

**Change** — Make the submitted response authoritative. Show a read-only linked status and a **Manage poll** link. Use the same current audience for counts, repair, registrations and drafts. Preview who will be added or removed before retargeting. Preserve past responses as history. Reconcile on membership changes.

**Pass when** an all-busy response remains complete after repair, retargeting does not inflate open counts, and a new member appears without opening the portal first. [Submissions](../backend/fellows/availability.py#L66) · [Repair](../backend/fellows/models.py#L671) · [Late joiners](../backend/fellows/views.py#L678) · [Draft eligibility](../backend/fellows/reminder_content.py#L109)

### 5. The two invitation forms enforce different rules

The generator correctly hides unneeded controls. The separate **Add invite code** form accepted a lowercase code that registration rejected because it uppercases input. It also accepted zero uses and an inactive cohort. An expired code could still display as active. Deleting an empty cohort left its unused code valid and unassigned. Marking a cohort inactive still allowed an existing code to reach the Google sign-in step.

**Change** — Link **Generate invitations** from the code list. Put custom code, role, expiration and reuse under **Advanced**. Normalize before checking uniqueness, require at least one use, record the creator automatically and display **Available / Used up / Expired / Disabled**. Warn about unused codes before archiving and prevent silent conversion to unassigned codes.

**Pass when** either creation route produces a redeemable code or an actionable error, and removing a cohort cannot broaden an invitation. Check existing mixed-case codes for conflicts before any conversion. [Generator](../backend/fellows/admin.py#L136) · [Code rules](../backend/fellows/models.py#L210) · [Registration](../backend/fellows/views.py#L165)

## Second release · remove routine friction

| Area | Current behavior | Smallest useful change |
| --- | --- | --- |
| Home | **4 overdue assignments** opened **1** grouped row in the test. A staff member with change-only meeting access could open the list but had no shortcut. | Show **1 overdue assignment · 4 registrations**. Use the same permission check for links and destinations. Add **Unassigned fellows** and **Available codes** with direct filtered links. |
| Fellows and cohorts | The unassigned filter exists. The only bulk action on the populated Fellows list was Delete. A moved fellow still appeared in the old cohort's personal task drafts. | Add **Assign selected to cohort** with a before/after preview. Show a roster, open codes and outstanding work on each cohort. Distinguish current membership from original assignment history. |
| Assignment creation | Replaying a bulk submission created one assignment. Replaying the same single-fellow submission created two tasks. Submitting a three-code batch twice generated six codes. Neither custom creation flow added a Django history entry in the test. | Give each submission a unique identifier, reuse the result on retry and record who created it. Show **View assignment** or **Copy this batch** on success. Keep codes out of general activity summaries. |
| Assignment management | A publication for an empty cohort disappeared from Tasks until it had recipients. Removing one registration keeps that recipient excluded after sync. The delete preview omitted that detail. | Include **Waiting for first recipient** and **Future assignment paused** in Tasks. Explain individual removal, list exclusions and offer **Restore registration**. Hide the legacy conversion action on already-linked work. |
| Reminders | Overdue drafts include self-created tasks by default. Missing verified addresses are counted without a resolution list. The separate legacy delivery history does not track drafts opened in a mail app. | Default to program assignments with an explicit **Include self-created** option. Show skipped names and reasons, a team address visibility notice and an editable batch introduction. Label the action **Prepare drafts**. |
| Resources and pins | **All cohorts** discards selected cohorts on save. The cohort filter then omitted a global resource visible to that cohort. The same URL could be published twice. | Hide the selector when irrelevant. Add **Visible to cohort** including global links and published pins, alongside **Assigned directly**. Warn on overlapping duplicate links. Explain that unassigned fellows are excluded. |
| Scheduling | Coordinators see who responded, but no top time slots. Two overlapping published meetings for the same cohort saved without warning. | Show the three best times with coverage and missing responses. **Create meeting** should prefill the cohort, title and time. Warn on overlaps and require a separate publish action. |
| Badges | A phase rule with no phase and a task-count rule with zero both saved. A **Phase 1** rule awarded a fellow in **Phase 10** by substring. A manual award credited XP but left its date blank. | Show only fields relevant to the trigger, validate required values and match a specific phase by identity. Stamp the award date. Separate **Related link** from **How to earn** and make computed progress read-only. |
| Program setup | A badge-only phase reference did not block deletion. The chapter form accepted a misspelled time zone and the goal form accepted SDG 18. | Protect phases used in rules. Reuse the meeting time-zone selector, limit goal numbers to 1–17 and preview valid color values. |
| Navigation | **Assign a task** rendered twice as a heading. Two home shortcuts open the same cohort list. The standard group has delete permissions across 15 program models. | Use one heading, clear back links and a direct route to cohort resources. Offer a daily coordinator role with archive and unpublish actions. Keep permanent deletion available to designated leads. |

## A simpler default with room to customize

**Home** should answer three questions in order.

1. **What needs attention?** Link directly to unassigned fellows, overdue registrations, and polls awaiting responses. Keep the same counts and filters on the destination.
2. **What do I want to do?** Keep the four existing sections. Put one primary action in each, followed by links to manage existing records. Show a separate **Award badges** action when fellows are selected.
3. **What do I do often?** Let each coordinator pin a filtered view such as “Cohort A · overdue UNbound work” or “Unused invitations”. Offer **Duplicate as draft** for repeated tasks and polls. Copy the content, clear old dates and recipients, and require a new audience before publication. Leave program setup collapsed.

Use the same order on each screen. Choose the audience, fill in the essentials, see the impact, then act. Keep consequential choices visible. Only ask for an extra confirmation when an action broadens access, clears responses or removes work.

| Screen | Show first | Expand when needed |
| --- | --- | --- |
| Invitations | Audience, quantity starting at one, single-use summary | Expiration, custom code, role, reuse limit |
| Tasks | Title, audience, individual or shared completion, deadline, future enrollment state | Instructions, attachment, icon, exclusions, duplicate as draft |
| WhenBound | Audience, specific dates or range, local hours, response deadline | Calendar preview, response history, repair |
| Resources | Link, title, audience, card preview, published or draft | Description, icon and type overrides, scheduling |
| Badges | Name, artwork, earning rule and its required input | XP, order, custom image, related task or link |

For example, a poll review could read **Cohort A · 8 fellows · 3 possible dates · Responses due January 4, Monterrey time** with a single **Publish poll for 8 fellows** button. A coordinator who changes the audience sees the count update before saving.

## Implementation and verification notes

1. Reuse [the invitation form](../backend/fellows/forms.py#L34) as the interaction pattern. Share the audience selector and summary across forms. Keep eligibility rules explicit per feature. **All fellows** can include unassigned members. **All cohorts** requires membership.
2. Decide the archive policy before changing existing records. The test member of an inactive cohort still received new all-fellow work and saw all-cohort resources. I recommend excluding inactive cohorts from new distributions by default, retaining history, and reviewing outstanding invitations and unfinished work during archive or transfer. Preserve completed work.
3. Add regression tests for the five first-release scenarios. Include coordinator and limited-role views, invalid form submissions, browser back navigation and the actual links between lists. Verify on a PostgreSQL staging database and check the rendered forms with keyboard and narrow-window navigation before release.
4. Address list performance alongside the count fixes. In a controlled run with 1, 10 and 30 cohort-specific records, the poll list issued **11, 38 and 98 queries**. Invitations issued **9, 18 and 38**. Grouped Tasks stayed at **8**. Fetch the related cohort once per list query and aggregate poll response totals in batches. Add a query-count regression check. Production latency still needs measurement.

### Evidence and limits

The local [source snapshot](https://github.com/unbound-youth-initiative-hq/UNbound/commit/1545b40f7e12817ccc2f848274f2ee58e3df94d5) matched the release file tree. All 13 distinct coordinator home destinations opened successfully. The 118 Django tests and 17 JavaScript tests passed. Additional checks used Django's test client, in-memory SQLite, synthetic accounts and an in-memory mailbox. The starting sample included one member in each of two active cohorts, an unassigned fellow, one member of an inactive cohort, and an empty cohort.

The checks covered form submissions, rendered HTML, recipient lists, draft previews, stored results and query counts. The remaining design suggestions come from inspecting the admin forms, templates and guide. No live Render session, production database, real sign-in, outbound delivery or visual browser test was involved.

Related code includes [home counts](../backend/fellows/templatetags/coordinator.py), [staff permissions](../backend/fellows/management/commands/setup_staff_group.py), [distribution rules](../backend/fellows/task_assignments.py), [groups](../backend/fellows/task_groups.py), [resource visibility](../backend/fellows/views.py#L109), [badge calculations](../backend/fellows/badges_engine.py#L44) and the [coordinator guide](OPERATIONS.md).

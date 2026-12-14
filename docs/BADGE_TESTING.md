# Testing milestones after the inauguration

Use the combined Django 6.1 rollout branch `codex/django-6.1-badge-rollout` in a separate preview with a disposable PostgreSQL 15+ database and test accounts. Keep the live service on `basic-launch`. Leave email delivery and Google integrations disabled. Do not copy production credentials or fellow records into this preview.

## Prepare the preview

1. Check the preview is using its own database. From `backend/`, run `python manage.py migrate` and then `python manage.py setup_staff_group`. The second command replaces the permission lists of the two standard coordinator groups. It leaves group membership alone.
2. Use a test staff account in **UNbound daily coordinators**. Create two active cohorts with Alex and Sam in one, Jo in the other. Use the preview’s test sign-in method. No invitations need to be sent.
3. Open **Admin → Badge rules and artwork**. Select the 12 standard badges and run **Preview suggested fellowship rules**. A fresh catalog offers nine changes. Cancel once to check nothing changed, then preview again and apply.

| Badge | Suggested test |
| --- | --- |
| One Small Step… | Record Alex present at a published meeting that has started. Leave Sam unchecked. Only Alex earns the badge. A WhenBound response alone earns no attendance credit. |
| Houston, we have a problem | Alex submits a community observation. Request a change, check the feedback in Milestones, then approve the resubmission. |
| Charting the Stars | Try the evidence prompt first. Then change to **Specific UNbound assignment approved**, link a fresh shared problem statement task and complete it. Uncheck Alex. Only Sam should receive that award. |
| Infinite Improbability Drive | Review a fellow’s brainstorming contribution. |
| Launch Sequence | Keep manual. Select the presenters in **Fellows and awards** and award the pitch badge together. |
| To Infinity and Beyond | Review a prototype link and explanation. |
| Lift-off | Review an example of stakeholder impact without identifying details. |
| Yoda | Keep manual. Include a short observation about leadership. |
| Stress Test | Check that the fellow describes a test, a result and a revision. |
| UNbound BINGO! | Link the form. Verify a test response before approval. Opening the form grants no credit. |
| Part of the Solar System | Jo nominates Alex with Alex’s code. Sam’s attempt using that code should fail because they share a cohort. Check that only staff can read Jo’s note. |
| Into Orbit | Keep manual. Award graduation independently of the badge count. |

## Check the results

- Open **Badge reviews and history** and verify the reviewer, time and recipients for each decision. Reopen a completed task while its review is pending and check the old review can no longer grant credit.
- Link a separate test badge to an individual bulk assignment with **Specific UNbound assignment completed**. Complete one registration. Confirm only its owner earns credit. Reopen and complete it again. The original date and XP should stay unchanged.
- Reload Mission Control twice. The new award notice should appear once. Check the dates, feedback, XP and [rank thresholds](OPERATIONS.md#badges-and-fellowship-ranks) in Milestones. Twelve earned badges should show **Constellation • Level 5**.
- Before deciding on release, repeat a simultaneous approval from two staff sessions against a disposable PostgreSQL database. Verify one decision and one award per recipient. SQLite tests do not exercise PostgreSQL row locking.

## Run the automated checks

From `backend/` in a development environment with the project requirements and Node.js available, run the following commands. The Django test settings use in-memory SQLite and an in-memory email backend. SQLite skips the simultaneous approval test because it lacks the required row locks.

```sh
python manage.py check --settings=unbound.test_settings
python manage.py makemigrations --check --dry-run --settings=unbound.test_settings
python manage.py test fellows --settings=unbound.test_settings
node --test tests/*.test.cjs
```

To include the concurrency test, use a disposable local PostgreSQL cluster with a role allowed to create a test database. From `backend/`, set `PGUSER` to that role and `PGHOST` to the cluster’s private socket directory. The following command uses a separate test database and keeps the other isolated test settings.

```sh
python - <<'TEST'
import os
import django
from django.conf import settings
from django.core.management import call_command

os.environ["DJANGO_SETTINGS_MODULE"] = "unbound.test_settings"
if not os.path.isabs(os.environ["PGHOST"]):
    raise ValueError("Use a local PostgreSQL socket directory")
settings.DATABASES = {"default": {
    "ENGINE": "django.db.backends.postgresql", "NAME": "postgres",
    "HOST": os.environ["PGHOST"], "USER": os.environ["PGUSER"],
    "TEST": {"NAME": "test_unbound_rollout"},
}}
django.setup()
call_command("test", "fellows")
TEST
```

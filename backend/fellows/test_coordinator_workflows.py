import re
from datetime import timedelta
from html import unescape
from io import StringIO
from urllib.parse import urlencode
from uuid import uuid4

from allauth.socialaccount.models import SocialAccount
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core import mail
from django.core.management import call_command
from django.db import connection, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from .availability import submit_availability
from .badges_engine import evaluate_and_sync_badges
from .coordinator import current_registrations, overdue_tasks, poll_counts
from .forms import BadgeAdminForm, ChapterForm, GoalForm
from .models import (
    AvailabilityRequest, Badge, BulkTaskAssignment, Cohort, CohortDriveLink, ConfirmedMeeting,
    CoordinatorSubmission, Fellow, FellowBadge, InviteCode, Phase, SharedDriveResource, Task,
)
from .task_assignments import publish_bulk_assignment, sync_assignment, sync_fellow_assignments
from .templatetags.coordinator import coordinator_counts


ADMIN = '/admin/fellows/'
TASKS = ADMIN + 'task/'
POLLS = ADMIN + 'availabilityrequest/'
CODES = ADMIN + 'invitecode/'
PEOPLE = ADMIN + 'fellow/'
RESOURCES = ADMIN + 'shareddriveresource/'


class CoordinatorWorkflows(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_staff_group', stdout=StringIO())
        cls.operator = get_user_model().objects.create_user('staff', password='test', is_staff=True)
        cls.operator.groups.add(Group.objects.get(name='UNbound coordinators'))
        cls.today = timezone.localdate()
        cls.tomorrow = cls.today + timedelta(days=1)
        cls.yesterday = cls.today - timedelta(days=1)
        cls.a, cls.b, cls.empty, cls.closed = [
            Cohort.objects.create(name=name, start_date=cls.today, end_date=cls.tomorrow, is_active=name != 'Closed')
            for name in ('Alpha', 'Beta', 'Waiting', 'Closed')
        ]
        cls.alex = cls.make_fellow('alex', cls.a)
        cls.jo = cls.make_fellow('jo', cls.b)
        cls.sam = cls.make_fellow('sam', None)
        cls.retired = cls.make_fellow('retired', cls.closed)

    @staticmethod
    def make_fellow(name, cohort):
        user = get_user_model().objects.create_user(name, first_name=name.title(), email=f'{name}@example.org')
        SocialAccount.objects.create(user=user, provider='google', uid=name, extra_data={
            'email': user.email, 'email_verified': True,
        })
        return Fellow.objects.create(user=user, cohort=cohort)

    def setUp(self):
        self.assertEqual(self.client.post('/admin/login/', {
            'username': 'staff', 'password': 'test', 'next': '/admin/',
        }).status_code, 302)
        self.fields = {
            'title': 'Planning', 'start_date': self.tomorrow, 'end_date': self.tomorrow,
            'start_hour': '10', 'end_hour': '11', 'is_active': 'on', 'deadline': self.yesterday,
        }

    def poll(self):
        return AvailabilityRequest.objects.create(
            title='Planning', start_date=self.tomorrow, end_date=self.tomorrow, start_hour=10, end_hour=11,
            cohort=self.a, deadline=self.yesterday,
        )

    def submit(self, poll, available=False):
        submit_availability(self.alex, poll.pk, [{'date': self.tomorrow, 'hour': 10, 'is_available': available}])

    def test_audience_is_explicit_and_preview_matches_registrations(self):
        url = POLLS + 'add/'
        for audience in ({}, {'audience': 'cohort'}, {'audience': 'all', 'cohort': self.a.pk},
                         {'cohort': self.a.pk, 'assign_to_all': 'on'},
                         {'audience': 'cohort', 'cohort': self.closed.pk}):
            response = self.client.post(url, {**self.fields, **audience})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['adminform'].form.errors)
            self.assertFalse(Task.objects.exists())
        preview = self.client.get(url).context['recipient_counts']
        self.assertEqual((preview['total'], preview['unassigned']), (3, 1))
        self.assertEqual(self.client.post(url, {**self.fields, 'audience': 'all', 'deadline': ''}).status_code, 302)
        poll = AvailabilityRequest.objects.get()
        self.assertTrue(poll.assign_to_all)
        self.assertEqual(poll.tasks.filter(due_date=self.tomorrow).count(), preview['total'])
        self.assertEqual(self.client.get(POLLS + '?responses=waiting').context['cl'].result_count, 1)

    def test_retarget_requires_current_preview_and_keeps_history(self):
        poll = self.poll()
        self.submit(poll)
        url = f'{POLLS}{poll.pk}/change/'
        data = {**self.fields, 'audience': 'cohort', 'cohort': self.b.pk}
        review = self.client.post(url, data)
        self.assertContains(review, 'Added — Jo. Removed — Alex')
        self.assertEqual(review.context['summary']['responded'], ['Alex'])
        data.update(confirm_retarget='on', audience_snapshot=review.context['adminform'].form['audience_snapshot'].value())
        self.make_fellow('new', self.b)
        updated = self.client.post(url, data)
        self.assertContains(updated, 'Added')
        self.assertEqual(AvailabilityRequest.objects.get().cohort, self.a)
        data['audience_snapshot'] = updated.context['adminform'].form['audience_snapshot'].value()
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(current_registrations(poll.tasks.all()).count(), 2)
        self.assertEqual(coordinator_counts(self.operator)['registrations'], 2)
        self.assertEqual(self.client.get(url).context['summary']['historical'], ['Alex'])
        self.assertEqual(poll_counts(AvailabilityRequest.objects.all()).get().response_total, 0)

    def test_submission_is_authoritative_after_repair_and_averts_reminder(self):
        poll = self.poll()
        self.submit(poll)
        poll.tasks.update(status='pending')
        self.assertFalse(overdue_tasks(poll.tasks.all()).exists())
        self.assertEqual(self.client.post(TASKS, {'prepare_overdue_task_drafts': 1}).context['drafts'], [])
        poll.tasks.all().delete()
        poll.create_tasks_for_fellows()
        task = poll.tasks.get()
        self.assertEqual(task.status, 'complete')
        edit = self.client.get(f'{TASKS}{task.pk}/change/')
        self.assertNotContains(edit, 'name="status"')
        self.assertNotContains(edit, 'name="due_time"')
        self.assertContains(edit, 'Manage WhenBound poll')
        self.assertEqual(self.client.get(POLLS + '?responses=waiting').context['cl'].result_count, 0)

    def test_enrollment_does_not_require_a_portal_request(self):
        poll = self.poll()
        with self.captureOnCommitCallbacks(execute=True):
            late = self.make_fellow('late', self.a)
        self.assertTrue(poll.tasks.filter(assigned_to=late).exists())
        self.assertContains(self.client.get(POLLS), '0/2 responded')
        with self.captureOnCommitCallbacks(execute=True):
            late.cohort = self.b
            late.save(update_fields=['cohort'])
        self.assertEqual(current_registrations(poll.tasks.all()).count(), 1)
        self.assertEqual(len(self.client.post(TASKS, {'prepare_overdue_task_drafts': 1}).context['drafts']), 1)

    def test_suggested_meeting_is_an_unpublished_prefill_and_detects_overlap(self):
        poll = self.poll()
        self.submit(poll, True)
        response = self.client.get(f'{POLLS}{poll.pk}/change/')
        self.assertContains(response, '1 of 1 available')
        href = re.search(r'href="([^"]+slot=[^"]+)"', response.content.decode())[1]
        add = self.client.get(unescape(href))
        initial = add.context['adminform'].form.initial
        self.assertEqual((initial['cohort'], initial['is_published'], initial['starts_at'].hour), (self.a.pk, False, 10))
        self.assertFalse(ConfirmedMeeting.objects.exists())
        form = {'title': 'Planning', 'cohort': self.a.pk, 'starts_at_0': self.tomorrow, 'starts_at_1': '10:00',
                'ends_at_0': self.tomorrow, 'ends_at_1': '11:00', 'is_published': 'on'}
        url = ADMIN + 'confirmedmeeting/add/'
        self.assertEqual(self.client.post(url, form).status_code, 302)
        self.assertContains(self.client.post(url, form), 'Overlaps with Planning')
        self.assertEqual(ConfirmedMeeting.objects.count(), 1)
        self.assertEqual(self.client.post(url, {**form, 'confirm_overlap': 'on'}).status_code, 302)

    def test_invitation_retry_and_custom_code_validation(self):
        url = CODES + 'generate/'
        fields = {'submission_id': self.client.get(url).context['form']['submission_id'].value(),
                  'audience': 'unassigned', 'cohort': self.a.pk, 'count': '3'}
        for _ in range(2):
            page = self.client.post(url, fields, follow=True)
            self.assertContains(page, 'Copy this batch')
            self.assertEqual(len(page.context['batch_codes']), 3)
        self.assertEqual(InviteCode.objects.filter(cohort=None, max_uses=1, created_by=self.operator).count(), 3)
        self.assertEqual(CoordinatorSubmission.objects.count(), 1)
        self.assertEqual(LogEntry.objects.count(), 1)
        self.assertNotIn(InviteCode.objects.first().code, LogEntry.objects.get().object_repr)
        single = {'audience': 'cohort', 'cohort': self.a.pk, 'code': 'alpha-1', 'max_uses': '4', 'role': 'mentor'}
        self.assertEqual(self.client.post(url, single).status_code, 302)
        invite = InviteCode.objects.get(code='ALPHA-1')
        self.assertEqual((invite.max_uses, invite.role, invite.cohort), (4, 'mentor', self.a))
        self.assertContains(self.client.post(url, single), 'already uses this code')
        self.assertNotContains(self.client.get(CODES + '?q=ALPHA'), 'data-pin-user')
        self.assertEqual(len(mail.outbox), 0)

    def test_single_form_normalizes_and_shows_usable_codes_only(self):
        form = {'code': 'lower', 'role': 'fellow', 'max_uses': 1, 'is_active': 'on'}
        for bad in ({'max_uses': 0}, {'cohort': self.closed.pk}, {'code': 'with spaces'}):
            self.assertEqual(self.client.post(CODES + 'add/', {**form, **bad}).status_code, 200)
        self.assertFalse(InviteCode.objects.exists())
        self.assertEqual(self.client.post(CODES + 'add/', form).status_code, 302)
        code = InviteCode.objects.get()
        self.assertEqual((code.code, code.created_by), ('LOWER', self.operator))
        InviteCode.objects.create(expires_at=timezone.now() - timedelta(minutes=1))
        InviteCode.objects.create(is_active=False)
        InviteCode.objects.create(times_used=1)
        for state in ('available', 'expired', 'used', 'disabled'):
            self.assertEqual(self.client.get(CODES + '?state=' + state).context['cl'].result_count, 1)
        self.assertEqual(coordinator_counts(self.operator)['available'], 1)

    def test_archive_confirms_effect_and_protects_invites(self):
        code = InviteCode.objects.create(cohort=self.a)
        with self.assertRaises(ProtectedError), transaction.atomic():
            self.a.delete()
        self.assertContains(self.client.get(f'{ADMIN}cohort/{self.a.pk}/delete/'), 'Disable or reassign')
        url = f'{ADMIN}cohort/{self.a.pk}/change/'
        fields = {'name': self.a.name, 'start_date': self.today, 'end_date': self.tomorrow,
                  'drive_links-TOTAL_FORMS': '0', 'drive_links-INITIAL_FORMS': '0'}
        self.assertContains(self.client.post(url, fields), 'Review 1 available codes')
        self.assertEqual(self.client.post(url, {**fields, 'confirm_archive': 'on'}).status_code, 302)
        code.refresh_from_db()
        self.assertFalse(code.is_valid()[0])
        self.assertFalse(code.is_active)
        self.assertEqual(self.client.get(POLLS + 'add/').context['recipient_counts']['total'], 2)

    def test_filters_survive_drill_down_back_and_selected_drafts(self):
        parent, tasks = publish_bulk_assignment(title='Shared goal', audience='all_fellows_individual', due_date=self.yesterday)
        self.assertEqual(len(tasks), 3)
        query = urlencode({'q': 'Shared', 'cohort__id__exact': self.a.pk, 'scope__exact': 'personal',
                           'source__exact': 'unbound', 'deadline': 'overdue', 'status__exact': 'pending'})
        grouped = TASKS + '?' + query
        response = self.client.get(grouped)
        href = re.search(r'href="([^"]+/registrations/bulk/\d+/\?[^"]+)"', response.content.decode())[1]
        detail = unescape(href)
        registration = self.client.get(detail)
        self.assertContains(registration, 'Show all 3 registrations')
        self.assertContains(registration, 'regardless of filters')
        self.assertIn(grouped.replace('&', '&amp;'), registration.content.decode())
        self.assertEqual(registration.context['cl'].result_count, 1)
        for link in (grouped, detail, TASKS + 'registrations/?' + query):
            drafts = self.client.post(link, {'prepare_overdue_task_drafts': 1}).context['drafts']
            self.assertEqual([draft['address'] for draft in drafts], [self.alex.user.email])
        selected = self.client.post(detail, {'action': 'prepare_selected_task_drafts', 'index': '0',
                                             '_selected_action': [task.pk for task in tasks]})
        self.assertEqual([item['address'] for item in selected.context['drafts']], [self.alex.user.email])
        self.assertEqual(coordinator_counts(self.operator)['overdue'], 1)
        self.assertEqual(coordinator_counts(self.operator)['registrations'], 3)

    def test_filter_after_transfer_and_skipped_recipients(self):
        Task.assign_task(title='Prepare', target_mode='fellow', fellow=self.alex, due_date=self.yesterday)
        self.alex.cohort = self.b
        self.alex.save()
        SocialAccount.objects.filter(user=self.alex.user).delete()
        old = self.client.get(f'{TASKS}?cohort__id__exact={self.a.pk}')
        self.assertEqual(old.context['cl'].result_count, 0)
        new = self.client.post(f'{TASKS}?cohort__id__exact={self.b.pk}', {'prepare_overdue_task_drafts': 1})
        self.assertEqual(new.context['skipped_names'], ['Alex'])
        self.assertContains(new, 'without a verified Google address')

    def test_bulk_edits_preserve_status_on_invalid_time_and_prevent_poll_edits(self):
        _, tasks = publish_bulk_assignment(title='Form', audience='all_fellows_individual')
        task = tasks[0]
        url = f'{TASKS}{task.pk}/change/'
        self.assertNotContains(self.client.get(url), 'name="due_time"')
        self.assertContains(self.client.post(url, {'status': 'complete', 'due_time': '08:30'}), 'Due time is available only')
        task.refresh_from_db()
        self.assertEqual(task.status, 'pending')
        self.assertEqual(self.client.post(url, {'status': 'complete'}).status_code, 302)
        task.refresh_from_db()
        self.assertEqual(task.status, 'complete')
        poll = self.poll()
        url = f'{TASKS}{poll.tasks.get().pk}/change/'
        self.assertEqual(self.client.post(url, {'status': 'complete'}).status_code, 302)
        self.assertEqual(poll.tasks.get().status, 'pending')

    def test_retry_single_and_bulk_and_duplicate_as_draft(self):
        for mode in ('fellow', 'cohort_individual'):
            data = {'submission_id': uuid4(), 'target_mode': mode, 'cohort': self.a.pk, 'fellow': self.alex.pk,
                    'due_date': self.tomorrow, 'title': 'Proposal', 'enrollment': 'current'}
            for _ in range(2):
                self.assertEqual(self.client.post(TASKS + 'assign/', data).status_code, 302)
        self.assertEqual(Task.objects.count(), 2)
        self.assertEqual(LogEntry.objects.count(), 2)
        assignment = BulkTaskAssignment.objects.get()
        self.assertFalse(assignment.assign_to_future)
        self.assertContains(self.client.get(TASKS), 'Future assignment paused')
        form = self.client.get(f'{TASKS}assign/?copy={Task.objects.first().pk}').context['form']
        self.assertEqual(form['title'].value(), 'Proposal')
        self.assertFalse(form['target_mode'].value())
        self.assertFalse(form['due_date'].value())
        poll = self.poll()
        copy = self.client.get(f'{POLLS}add/?copy={poll.pk}').context['adminform'].form
        self.assertEqual(copy['title'].value(), poll.title)
        self.assertFalse(copy['audience'].value())
        self.assertFalse(copy['start_date'].value())
        self.assertFalse(copy['is_active'].value())

    def test_waiting_for_members_and_explicit_restore(self):
        assignment, work = publish_bulk_assignment(title='Intro', audience='cohort_individual', cohort=self.empty)
        self.assertFalse(work)
        self.assertContains(self.client.get(TASKS), 'Waiting for first recipient')
        with self.captureOnCommitCallbacks(execute=True):
            self.make_fellow('late', self.empty)
        entry = assignment.recipients.get()
        entry.task.delete()
        sync_assignment(assignment.pk)
        url = f'{TASKS}registrations/bulk/{assignment.pk}/'
        self.assertContains(self.client.get(url), 'Restore registration')
        self.assertEqual(self.client.post(url, {'restore': entry.pk}).status_code, 302)
        self.assertEqual(assignment.recipients.get().task.status, 'pending')
        self.assertEqual(assignment.recipients.count(), 1)

    def test_review_transfer_and_awards_and_reject_stale_selection(self):
        self.poll()
        selection = {'_selected_action': [self.sam.pk], 'action': 'assign_cohort', 'cohort': self.a.pk}
        review = self.client.post(PEOPLE, {**selection, 'review': '1'})
        snapshot = review.context['snapshot']
        self.assertContains(review, 'Confirm changes')
        self.assertContains(self.client.post(PEOPLE, {**selection, 'apply': '1', 'snapshot': snapshot,
                                                     'cohort': self.b.pk}), 'Selection changed')
        self.sam.refresh_from_db()
        self.assertIsNone(self.sam.cohort)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post(PEOPLE, {**selection, 'apply': '1', 'snapshot': snapshot}).status_code, 302)
        self.assertTrue(self.sam.tasks.filter(availability_request__isnull=False).exists())
        badge = Badge.objects.create(name='Award', description='Manual', slug='award')
        selection = {'action': 'award_badges', '_selected_action': [self.sam.pk], 'badges': [badge.pk]}
        for _ in range(2):
            preview = self.client.post(PEOPLE, {**selection, 'review': '1'})
            self.assertEqual(self.client.post(PEOPLE, {**selection, 'apply': '1',
                                                       'snapshot': preview.context['snapshot']}).status_code, 302)
            award = FellowBadge.objects.get(fellow=self.sam, badge=badge)
            self.assertTrue(award.earned_at)
            self.assertEqual(award.progress, 100)
        self.sam.refresh_from_db()
        self.assertEqual(self.sam.xp_points, badge.xp_reward)

    def test_resource_visibility_duplicate_warning_and_publication_window(self):
        url = 'https://example.org/guide'
        resource = SharedDriveResource.objects.create(title='Global', url=url, audience='all')
        future = SharedDriveResource.objects.create(title='Future', url=url, audience='all',
                                                    publish_at=timezone.now() + timedelta(days=1))
        CohortDriveLink.objects.create(cohort=self.a, title='Local pin', url=url)
        self.assertFalse(SharedDriveResource.visible_in(self.closed.pk).exists())
        self.assertFalse(SharedDriveResource.visible_in(None).exists())
        page = self.client.get(RESOURCES + f'?visible_to={self.a.pk}')
        self.assertContains(page, 'Local pin')
        pin = {'title': 'Same link', 'url': url, 'cohort': self.a.pk, 'is_published': 'on'}
        self.assertContains(self.client.post(ADMIN + 'cohortdrivelink/add/', pin), 'already has the link')
        self.assertEqual(list(page.context['cl'].result_list), [resource])
        fields = {'title': 'Team', 'url': url, 'audience': 'selected', 'cohorts': [self.a.pk], 'is_published': 'on'}
        self.assertContains(self.client.post(RESOURCES + 'add/', fields), 'already have this link')
        self.assertEqual(self.client.post(RESOURCES + 'add/', {**fields, 'confirm_duplicate': 'on'}).status_code, 302)
        resource.unpublish_at = timezone.now() - timedelta(minutes=1)
        resource.save()
        self.assertFalse(SharedDriveResource.visible_in(self.b.pk).filter(pk__in=[resource.pk, future.pk]).exists())

    def test_badge_rules_match_a_phase_exactly_and_protect_it(self):
        for trigger, field in [('project_phase', 'required_phase'), ('task_count', 'required_task_count')]:
            form = BadgeAdminForm({'trigger_type': trigger, 'required_task_count': 0})
            self.assertIn(field, form.errors)
        first = Phase.objects.create(name='Phase 1')
        tenth = Phase.objects.create(name='Phase 10')
        badge = Badge.objects.create(name='Launch', slug='phase-1', trigger_type='project_phase', required_phase=first.name)
        self.a.phase = tenth
        self.a.save()
        evaluate_and_sync_badges(self.alex)
        self.assertFalse(FellowBadge.objects.get(fellow=self.alex, badge=badge).earned)
        self.assertContains(self.client.get(f'{ADMIN}phase/{first.pk}/delete/'), 'Badge rule for Launch')
        with self.assertRaises(ProtectedError), transaction.atomic():
            first.delete()
        self.a.phase = first
        self.a.save()
        evaluate_and_sync_badges(self.alex)
        self.assertTrue(FellowBadge.objects.get(fellow=self.alex, badge=badge).earned)

    def test_catalog_validation_and_daily_permissions(self):
        self.assertIn('timezone', ChapterForm({'timezone': 'America/Montterrey'}).errors)
        form = GoalForm({'name': 'Test', 'code': 18, 'color': 'typo'})
        self.assertSetEqual(set(form.errors), {'code', 'color'})
        daily = Group.objects.get(name='UNbound daily coordinators')
        self.assertFalse(daily.permissions.filter(codename__startswith='delete_').exists())
        self.operator.groups.set([daily])
        self.assertEqual(self.client.get(TASKS + 'assign/').status_code, 200)
        self.assertEqual(self.client.get(f'{ADMIN}cohort/{self.a.pk}/delete/').status_code, 403)
        self.operator.groups.clear()
        self.operator.user_permissions.add(Permission.objects.get(codename='change_confirmedmeeting'))
        home = self.client.get('/admin/')
        self.assertContains(home, 'Confirmed meetings')
        self.assertNotContains(home, 'Generate invitations')
        self.assertEqual(self.client.post(CODES + 'generate/', {'audience': 'unassigned'}).status_code, 403)

    def test_home_links_lead_to_the_matching_lists(self):
        self.poll()
        InviteCode.objects.create(cohort=self.a)
        home = self.client.get('/admin/')
        shortcuts = re.findall(r'class="coordinator-summary" href="([^"]+)"', home.content.decode())
        self.assertEqual(len(shortcuts), 5)
        for path in shortcuts:
            response = self.client.get(unescape(path))
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.context['cl'].result_count, 1, path)

    def test_pagination_keeps_filters_and_draft_scope_across_pages(self):
        # More than Django's 100 rows per page. The result on page two must
        # still be scoped to Alpha, even when a different cohort has matching work.
        Task.objects.bulk_create([
            Task(title=f'Work {i}', assigned_to=self.alex, cohort=self.a, source='unbound',
                 due_date=self.yesterday) for i in range(101)
        ])
        Task.assign_task(title='Work 0', target_mode='fellow', fellow=self.jo, due_date=self.yesterday)
        url = f'{TASKS}?p=2&cohort__id__exact={self.a.pk}&deadline=overdue'
        response = self.client.get(url)
        self.assertEqual(response.context['cl'].result_count, 101)
        link = re.search(r'href="([^"]+/registrations/matching/\d+/\?[^"]+)"', response.content.decode())[1]
        self.assertNotIn('p=2', link)
        self.assertEqual(self.client.get(unescape(link)).context['cl'].result_count, 1)
        drafts = self.client.post(url, {'prepare_overdue_task_drafts': 1}).context['drafts']
        self.assertEqual([d['address'] for d in drafts], [self.alex.user.email])
        self.assertIn('101 incomplete', drafts[0]['body'])

    def test_legacy_code_and_submission_migration_is_repeatable(self):
        from importlib import import_module
        from types import SimpleNamespace
        from django.apps import apps

        migrate = import_module('fellows.migrations.0025_coordinator_workflows').reconcile_existing
        unique = InviteCode.objects.create(code='ready')
        ambiguous = InviteCode.objects.create(code='collision')
        original = InviteCode.objects.create(code='COLLISION')
        poll = self.poll()
        self.submit(poll)
        poll.tasks.update(status='pending')
        AvailabilityRequest.objects.filter(pk=poll.pk).update(assign_to_all=True)
        other = AvailabilityRequest.objects.create(title='Old', start_date=self.today, end_date=self.tomorrow)
        other.tasks.update(status='complete')
        for _ in range(2):
            migrate(apps, SimpleNamespace(connection=connection))
            for obj in (unique, ambiguous, original, poll, other):
                obj.refresh_from_db()
            self.assertEqual(unique.code, 'READY')
            self.assertFalse(ambiguous.is_active)
            self.assertTrue(original.is_valid()[0])
            self.assertTrue(poll.assign_to_all)
            self.assertIsNone(poll.cohort)
            self.assertTrue(other.assign_to_all)
            self.assertFalse(other.tasks.exclude(status='pending').exists())
            self.assertEqual(poll.tasks.get().status, 'complete')

    def test_poll_list_repair_and_batch_copy_preserve_completed_work(self):
        poll = self.poll()
        self.submit(poll)
        poll.tasks.all().delete()
        extra = self.poll()
        extra.tasks.all().delete()
        response = self.client.post(POLLS, {'action': 'sync_tasks', 'index': 0,
                                            '_selected_action': [poll.pk, extra.pk]})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(poll.tasks.get().status, 'complete')
        self.assertEqual(extra.tasks.get().status, 'pending')
        self.assertEqual(coordinator_counts(self.operator)['waiting'], 1)

    def test_daily_coordinator_can_unpublish_without_deleting(self):
        self.operator.groups.set([Group.objects.get(name='UNbound daily coordinators')])
        resource = SharedDriveResource.objects.create(title='Info', url='https://example.org/info', audience='all')
        result = self.client.post(RESOURCES, {
            'action': 'unpublish', '_selected_action': [resource.pk], 'index': '0',
        })
        self.assertEqual(result.status_code, 302)
        resource.refresh_from_db()
        self.assertFalse(resource.is_published)
        self.assertEqual(self.client.get(f'{RESOURCES}{resource.pk}/delete/').status_code, 403)
        self.assertTrue(LogEntry.objects.filter(user=self.operator, object_id=str(resource.pk)).exists())

    def test_admin_lists_and_portal_do_not_query_per_row(self):
        portal = Client()
        portal.force_login(self.alex.user)
        paths = [(self.client, POLLS), (self.client, CODES), (self.client, TASKS),
                 (self.client, TASKS + 'registrations/'), (portal, '/api/meetings/requests/')]
        sizes = []
        for size in (1, 30):
            while InviteCode.objects.count() < size:
                InviteCode.objects.create(cohort=self.a)
                self.poll()
            counts = []
            for client, url in paths:
                with CaptureQueriesContext(connection) as queries:
                    response = client.get(url)
                    self.assertEqual(response.status_code, 200)
                counts.append(len(queries))
                self.assertLessEqual(len(queries), 16, url)
            sizes.append(counts)
        for (_, url), small, large in zip(paths, *sizes):
            self.assertLessEqual(large, small + 1, url)
        late = self.make_fellow('late', self.a)
        with CaptureQueriesContext(connection) as queries:
            sync_fellow_assignments(late.pk)
        self.assertLessEqual(len(queries), 15)
        self.assertEqual(late.tasks.count(), 30)

    def test_bulk_writes_are_batched_and_respect_exclusions(self):
        for i in range(29):
            self.make_fellow(f'member{i}', self.a)
        with CaptureQueriesContext(connection) as queries:
            parent, tasks = publish_bulk_assignment(title='Guide', cohort=self.a, audience='cohort_individual')
        self.assertEqual(len(tasks), 30)
        self.assertLessEqual(len(queries), 10)
        tasks[0].delete()
        sync_assignment(parent.pk)
        self.assertEqual(parent.recipients.filter(task=None).count(), 1)
        self.assertEqual(Task.objects.count(), 29)

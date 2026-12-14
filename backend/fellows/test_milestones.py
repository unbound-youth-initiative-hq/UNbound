from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.exceptions import ValidationError
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from .forms import BadgeAdminForm
from .milestones import Rule, State, decide, nomination_code
from .models import (
    Badge, BadgeReview, BulkTaskAssignment, Cohort, ConfirmedMeeting, Fellow, FellowBadge, MeetingAttendance, Task,
)
from .task_assignments import publish_bulk_assignment


class MilestoneTests(TestCase):
    def setUp(self):
        today = timezone.localdate()
        self.a, self.b = [Cohort.objects.create(name=name, start_date=today, end_date=today) for name in ('A', 'B')]
        self.alex = self.person('alex', self.a)
        self.sam = self.person('sam', self.a)
        self.jo = self.person('jo', self.b)
        self.api = APIClient()
        self.api.force_authenticate(self.alex.user)
        self.staff = get_user_model().objects.create_superuser('lead', 'lead@example.org', 'test')
        self.login_staff(self.staff)
        self.badge = Badge.objects.get(slug='one-small-step')
        self.task = Task.objects.create(title='Submit pitch', assigned_to=self.alex, cohort=self.a, source='unbound')

    def login_staff(self, user):
        self.client = Client()
        self.assertEqual(self.client.post('/admin/login/', {
            'username': user.username, 'password': 'test', 'next': '/admin/',
        }).status_code, 302)

    def person(self, name, cohort):
        return Fellow.objects.create(user=get_user_model().objects.create_user(name), cohort=cohort)

    def rule(self, rule, task=None, assignment=None):
        self.badge.trigger_type = rule
        self.badge.related_task = task
        self.badge.related_assignment = assignment
        self.badge.save()

    def patch(self, task, value='complete'):
        response = self.api.patch(f'/api/tasks/{task.pk}/', {'status': value}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def submit(self, **fields):
        return self.api.post(f'/api/badges/{self.badge.pk}/submit/', {
            'note': 'Our trial helped a local group.', **fields,
        }, format='json')

    def badge_data(self):
        data = self.api.get('/api/badges/').json()
        return next(b for b in data['badges'] if b['id'] == self.badge.pk)

    def decision(self, review, *people, action='approve', feedback=''):
        return self.client.post(reverse('admin:fellows_badgereview_change', args=[review.pk]), {
            'recipients': [p.pk for p in people], 'decision': action, 'feedback': feedback,
        })

    def earned(self):
        return set(FellowBadge.objects.filter(badge=self.badge, earned=True).values_list('fellow_id', flat=True))

    def meeting(self):
        now = timezone.now()
        return ConfirmedMeeting.objects.create(cohort=self.a, title='Opening',
                                               starts_at=now - timedelta(hours=1), ends_at=now)

    def test_preset_requires_preview_and_keeps_existing_configuration_and_history(self):
        badge = Badge.objects.get(slug='unbound-bingo')
        badge.instructions = 'Use the form.'
        badge.save()
        self.badge.trigger_type = Rule.PROJECT_PHASE
        self.badge.save()
        url = reverse('admin:fellows_badge_changelist')
        payload = {'action': 'suggested_rules', '_selected_action': list(Badge.objects.values_list('pk', flat=True))}
        result = self.client.post(url, payload)
        self.assertContains(result, 'Apply 8 suggested rules')
        self.assertFalse(Badge.objects.filter(trigger_type=Rule.EVIDENCE).exists())
        preview = {**payload, 'apply': '1', 'snapshot': result.context['snapshot']}
        self.client.post(url, {**preview, '_selected_action': [badge.pk]})
        self.assertFalse(Badge.objects.filter(trigger_type=Rule.EVIDENCE).exists())
        self.assertEqual(self.client.post(url, preview).status_code, 302)
        badge.refresh_from_db()
        self.assertEqual((badge.instructions, badge.trigger_type), ('Use the form.', Rule.EVIDENCE))
        self.assertEqual(Badge.objects.get(pk=self.badge.pk).trigger_type, Rule.PROJECT_PHASE)
        self.assertEqual(Badge.objects.get(slug='into-orbit').trigger_type, Rule.MANUAL)

    def test_attendance_roster_is_scoped_frozen_and_awards_once(self):
        self.rule(Rule.ATTENDANCE)
        meeting = self.meeting()
        url = reverse('admin:fellows_confirmedmeeting_attendance', args=[meeting.pk])
        listing = self.client.get(reverse('admin:fellows_confirmedmeeting_changelist'))
        self.assertContains(listing, url)
        page = self.client.get(url)
        self.assertContains(page, '2 expected')
        data = {'snapshot': page.context['snapshot'], 'present': [self.jo.pk]}
        self.assertContains(self.client.post(url, data), 'roster changed')
        self.assertFalse(MeetingAttendance.objects.exists())
        data['present'] = [self.alex.pk]
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertContains(self.client.post(url, data), 'roster changed')
        self.assertEqual(self.earned(), {self.alex.pk})
        self.assertEqual(self.sam.attendance.get().present, False)
        self.person('late', self.a)
        page = self.client.get(url)
        self.assertContains(page, '2 expected')
        self.assertEqual(self.client.post(url, {**data, 'snapshot': page.context['snapshot']}).status_code, 302)
        self.assertEqual(meeting.attendance.count(), 2)
        self.alex.refresh_from_db()
        self.assertEqual(self.alex.xp_points, 100)
        self.assertContains(self.client.get(reverse('admin:fellows_fellow_change', args=[self.alex.pk])),
                            '1 of 1 recorded meetings attended')

    def test_future_attendance_and_staff_permissions(self):
        meeting = self.meeting()
        url = reverse('admin:fellows_confirmedmeeting_attendance', args=[meeting.pk])
        meeting.is_published = False
        meeting.save()
        self.assertEqual(self.client.get(url).status_code, 403)
        meeting.is_published = True
        meeting.starts_at += timedelta(days=1)
        meeting.ends_at += timedelta(days=1)
        meeting.save()
        self.assertEqual(self.client.get(url).status_code, 403)
        self.rule(Rule.EVIDENCE)
        self.submit()
        review = BadgeReview.objects.get()
        restricted = get_user_model().objects.create_user('limited', password='test', is_staff=True)
        self.login_staff(restricted)
        self.assertEqual(self.decision(review, self.alex).status_code, 403)
        self.assertFalse(self.earned())
        call_command('setup_staff_group')
        restricted.groups.add(Group.objects.get(name='UNbound daily coordinators'))
        self.assertEqual(self.decision(review, self.alex).status_code, 302)

    def test_link_is_not_a_trigger_and_personal_auto_credit_is_idempotent(self):
        self.rule(Rule.MANUAL, self.task)
        self.patch(self.task)
        self.assertFalse(self.badge_data()['earned'])
        self.patch(self.task, 'pending')
        self.rule(Rule.COMPLETION, self.task)
        self.assertTrue(self.patch(self.task)['new_awards'])
        first = self.badge_data()
        self.patch(self.task, 'pending')
        self.patch(self.task)
        self.assertEqual(first['earned_at'], self.badge_data()['earned_at'])
        self.assertEqual(self.earned(), {self.alex.pk})
        self.assertEqual(self.api.get('/api/badges/').json()['xp_points'], 100)
        notice = self.api.post('/api/badges/celebrate/').json()
        self.assertEqual(notice['awards'], [{'name': self.badge.name, 'xp': 100}])
        self.assertEqual(self.api.post('/api/badges/celebrate/').json()['awards'], [])
        self.assertEqual(self.api.get('/api/badges/').json()['next_rank']['remaining'], 3)

    def test_bulk_task_uses_real_receipt_and_supports_future_fellows(self):
        group, _ = publish_bulk_assignment(title='Pitch', audience=BulkTaskAssignment.Audience.ALL_INDIVIDUAL)
        self.rule(Rule.COMPLETION, assignment=group)
        self.patch(self.task)
        self.assertFalse(self.earned())
        self.patch(group.recipients.get(fellow=self.alex).task)
        with self.captureOnCommitCallbacks(execute=True):
            late = self.person('new', self.a)
        self.api.force_authenticate(late.user)
        self.patch(group.recipients.get(fellow=late).task)
        self.assertEqual(self.earned(), {self.alex.pk, late.pk})

    def test_shared_auto_credit_and_unrelated_tasks(self):
        team = Task.assign_task('Pitch', target_mode='cohort_team', cohort=self.a)[0]
        self.rule(Rule.COMPLETION, team)
        self.patch(team)
        self.assertEqual(self.earned(), {self.alex.pk, self.sam.pk})

    def test_team_approval_credits_selected_participants_and_blocks_stale_reviews(self):
        group, _ = publish_bulk_assignment(title='Team', audience=BulkTaskAssignment.Audience.ALL_TEAM)
        self.rule(Rule.APPROVAL, assignment=group)
        task = group.recipients.get(cohort=self.a).task
        self.patch(task)
        self.patch(task)
        review = BadgeReview.objects.get()
        self.assertFalse(self.earned())
        self.assertEqual(self.badge_data()['review_status'], State.PENDING)
        self.assertContains(self.client.get('/admin/'), 'Badges awaiting review')
        self.assertContains(self.client.get(reverse('admin:fellows_badgereview_change', args=[review.pk])),
                            'Approve selected')
        self.assertEqual(self.decision(review, self.jo).status_code, 200)
        self.assertFalse(self.earned())
        self.assertEqual(self.decision(review, self.sam, feedback='Excellent pitch!').status_code, 302)
        self.assertEqual(self.earned(), {self.sam.pk})
        self.assertEqual(self.decision(review, self.alex).status_code, 403)
        self.assertFalse(self.badge_data()['feedback'])
        self.api.force_authenticate(self.sam.user)
        self.assertEqual(self.badge_data()['feedback'], 'Excellent pitch!')

    def test_reopened_task_or_changed_rule_blocks_approval(self):
        self.rule(Rule.APPROVAL, self.task)
        self.patch(self.task)
        review = BadgeReview.objects.get()
        self.patch(self.task, 'pending')
        self.assertEqual(self.decision(review, self.alex).status_code, 403)
        self.patch(self.task)
        pending = BadgeReview.objects.get(status='pending')
        self.rule(Rule.MANUAL)
        response = self.decision(pending, self.alex)
        self.assertContains(response, 'rule changed')
        self.assertFalse(self.earned())

    def test_team_cannot_grant_to_transferred_or_new_members(self):
        task = Task.assign_task('Team', target_mode='cohort_team', cohort=self.a)[0]
        self.rule(Rule.APPROVAL, task)
        self.patch(task)
        review = BadgeReview.objects.get()
        self.sam.cohort = self.b
        self.sam.save()
        late = self.person('late', self.a)
        for person in (self.sam, late):
            self.assertEqual(self.decision(review, person).status_code, 200)
        self.assertFalse(self.earned())

    def test_evidence_review_feedback_and_resubmission(self):
        self.rule(Rule.EVIDENCE)
        for url in ('http://example.org', 'javascript:alert(1)', 'https://user:password@example.org'):
            self.assertEqual(self.submit(evidence_url=url).status_code, 400)
        self.assertEqual(self.submit(note='  ').status_code, 400)
        self.assertEqual(self.submit(evidence_url='https://example.org', target=self.jo.pk).status_code, 201)
        self.assertEqual(self.submit().status_code, 400)
        first = BadgeReview.objects.get()
        self.assertEqual(first.candidates.get(), self.alex)
        self.assertContains(self.decision(first, action='return'), 'Explain what needs')
        self.assertEqual(self.decision(first, action='return', feedback='Add an outcome').status_code, 302)
        self.assertEqual(self.badge_data()['feedback'], 'Add an outcome')
        self.assertEqual(self.submit().status_code, 201)
        second = BadgeReview.objects.get(status='pending')
        self.assertEqual(self.decision(second, self.alex, feedback='Great work').status_code, 302)
        self.assertEqual(self.badge_data()['feedback'], 'Great work')
        self.assertEqual(self.submit().status_code, 400)
        self.assertEqual(first.candidates.count(), 1)

    def test_nomination_codes_are_cross_cohort_and_keep_evidence_private(self):
        self.rule(Rule.NOMINATION)
        for value in ('bogus', nomination_code(self.alex), nomination_code(self.sam)):
            self.assertEqual(self.submit(code=value).status_code, 400)
        self.api.force_authenticate(self.jo.user)
        code = self.api.get('/api/badges/').json()['nomination_code']
        self.api.force_authenticate(self.alex.user)
        self.assertEqual(self.submit(code=code, note='Private peer note').status_code, 201)
        review = BadgeReview.objects.get()
        self.api.force_authenticate(self.jo.user)
        self.assertNotIn('Private peer note', str(self.badge_data()))
        self.assertEqual(self.decision(review, self.jo).status_code, 302)
        self.assertEqual(self.earned(), {self.jo.pk})

    def test_manual_and_automatic_rules_cannot_be_claimed_and_assignment_required(self):
        self.assertEqual(self.submit().status_code, 400)
        self.assertEqual(Client().post('/api/badges/celebrate/').status_code, 403)
        self.assertIn('Select the UNbound task', str(BadgeAdminForm({'trigger_type': Rule.APPROVAL}).errors))
        self.rule(Rule.COMPLETION, self.task)
        self.assertEqual(self.submit().status_code, 400)

    def test_approval_resubmission_and_removal_preserve_decisions(self):
        self.rule(Rule.APPROVAL, self.task)
        self.patch(self.task)
        first = BadgeReview.objects.get()
        self.assertEqual(self.decision(first, action='return', feedback='Include the results').status_code, 302)
        self.assertEqual(self.badge_data()['feedback'], 'Include the results')
        self.patch(self.task, 'pending')
        self.patch(self.task)
        self.assertEqual(self.badge_data()['review_status'], State.PENDING)
        self.assertFalse(self.badge_data()['feedback'])
        self.task.refresh_from_db()
        self.task.delete()
        self.assertCountEqual(BadgeReview.objects.values_list('status', flat=True), [State.RETURNED, State.CLOSED])
        self.assertFalse(self.earned())

    def test_reject_malformed_inactive_and_anonymous_submissions(self):
        self.rule(Rule.EVIDENCE)
        url = f'/api/badges/{self.badge.pk}/submit/'
        for value in (['note'], {'note': ['trial']}, {'note': 'trial', 'code': 99}):
            self.assertEqual(self.api.post(url, value, format='json').status_code, 400)
        self.assertEqual(Client().post(url, {'note': 'trial'}).status_code, 403)
        self.a.is_active = False
        self.a.save()
        self.assertEqual(self.submit().status_code, 400)
        self.assertFalse(BadgeReview.objects.exists())

    def test_batch_feedback_is_bound_to_preview_and_only_new_recipients(self):
        old = FellowBadge.objects.create(fellow=self.sam, badge=self.badge, earned=True,
                                         feedback='Original', announced=True)
        self.badge_data()  # Alex already has a locked record. Jo has no record yet.
        url = reverse('admin:fellows_fellow_changelist')
        selection = {'action': 'award_badges', '_selected_action': [self.alex.pk, self.sam.pk, self.jo.pk],
                     'badges': [self.badge.pk], 'feedback': 'Great work'}
        preview = self.client.post(url, {**selection, 'review': '1'})
        payload = {**selection, 'apply': '1', 'snapshot': preview.context['snapshot']}
        self.assertContains(self.client.post(url, {**payload, 'feedback': 'Changed'}), 'Selection changed')
        self.assertEqual(self.earned(), {self.sam.pk})
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(self.earned(), {self.sam.pk, self.alex.pk, self.jo.pk})
        self.assertEqual(self.badge_data()['feedback'], 'Great work')
        self.assertEqual(self.jo.badges.get(badge=self.badge).feedback, 'Great work')
        updated = FellowBadge.objects.get(pk=old.pk)
        self.assertEqual((updated.earned_at, updated.feedback, updated.announced), (old.earned_at, 'Original', True))


class ConcurrentBadgeReviewTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update_of')
    def test_two_coordinators_cannot_approve_the_same_review_twice(self):
        users = get_user_model().objects
        fellow = Fellow.objects.create(user=users.create_user('recipient'))
        reviewers = [users.create_user(name, is_staff=True) for name in ('first', 'second')]
        badge = Badge.objects.create(name='Prototype review', trigger_type=Rule.EVIDENCE, xp_reward=125)
        review = BadgeReview.objects.create(badge=badge, kind=Rule.EVIDENCE, submitted_by=fellow)
        review.candidates.add(fellow)
        ready = Barrier(2, timeout=10)

        def approve(reviewer):
            try:
                connections['default'].ensure_connection()
                ready.wait()
                decide(review.pk, reviewer, 'approve', [fellow.pk], reviewer.username)
                return reviewer.pk
            except ValidationError as exc:
                self.assertEqual(exc.messages, ['This review has already been handled.'])
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(approve, reviewers))
        review.refresh_from_db()
        fellow.refresh_from_db()
        self.assertEqual(review.status, State.APPROVED)
        self.assertCountEqual(results, [review.reviewer_id, None])
        self.assertEqual(list(review.recipients.all()), [fellow])
        award = FellowBadge.objects.get(fellow=fellow, badge=badge, earned=True)
        self.assertEqual(award.feedback, review.reviewer.username)
        self.assertEqual(fellow.xp_points, 125)

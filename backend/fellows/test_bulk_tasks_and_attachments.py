from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from .admin import TaskAdmin
from .models import AvailabilityRequest, BulkTaskAssignment, Cohort, Fellow, Task, TaskAttachment
from .task_assignments import publish_bulk_assignment, sync_assignment


class BulkTasksAndAttachmentsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        today = date(2026, 11, 30)
        cls.cohort = Cohort.objects.create(name='Launch', start_date=today, end_date=today)
        cls.other = Cohort.objects.create(name='Next', start_date=today, end_date=today)
        cls.owner = cls.make_fellow('owner', cohort=cls.cohort)
        cls.attachment = {'title': 'Working document', 'url': 'https://docs.google.com/document/d/abc/edit'}

    @classmethod
    def make_fellow(cls, name, **profile):
        return Fellow.objects.create(user=get_user_model().objects.create_user(name), **profile)

    def sign_in_coordinator(self):
        call_command('setup_staff_group', verbosity=0)
        staff = get_user_model().objects.create_user('coordinator', password='test-password', is_staff=True)
        staff.groups.add(Group.objects.get(name='UNbound coordinators'))
        self.client.post(reverse('admin:login'), {
            'username': staff.username, 'password': 'test-password', 'next': '/admin/',
        })

    def new_fellow(self, name, **profile):
        with self.captureOnCommitCallbacks(execute=True):
            return self.make_fellow(name, **profile)

    def test_admin_bulk_assignment_gives_late_fellows_the_published_attachment_once(self):
        self.sign_in_coordinator()
        url = reverse('admin:fellows_task_assign')
        self.assertContains(self.client.get(url), 'resource-preview.js')
        data = {
            'title': 'Read this', 'target_mode': BulkTaskAssignment.Audience.COHORT_INDIVIDUAL,
            'cohort': self.cohort.pk, 'attachment-title': self.attachment['title'],
            'attachment-url': 'http://example.org/', 'attachment-resource_icon_override': 'guide',
        }
        self.assertContains(self.client.post(url, data), 'Enter a valid HTTPS link')
        self.assertFalse(BulkTaskAssignment.objects.exists())
        data['attachment-url'] = self.attachment['url']
        self.assertEqual(self.client.post(url, data).status_code, 302)
        assignment = BulkTaskAssignment.objects.get()
        existing = Task.objects.get()
        existing.status = Task.Status.COMPLETE
        existing.save(update_fields=['status'])

        late = self.new_fellow('late', cohort=self.cohort)
        outsider = self.new_fellow('other-cohort', cohort=self.other)
        self.new_fellow('mentor', cohort=self.cohort, role=Fellow.Role.MENTOR)
        with self.captureOnCommitCallbacks(execute=True):
            late.save()
        sync_assignment(assignment.pk)
        self.assertEqual(assignment.recipients.count(), 2)
        self.assertEqual(Task.objects.get(pk=existing.pk).status, Task.Status.COMPLETE)
        task = Task.objects.get(assigned_to=late)
        api = APIClient()
        api.force_authenticate(late.user)
        attachment = api.get(f'/api/tasks/{task.pk}/').data['attachment']
        self.assertEqual(attachment['kind'], 'File')
        self.assertIn('fa-book', attachment['resource_icon_class'])
        self.assertEqual(api.patch(f'/api/tasks/{task.pk}/', {'attachment': None}, format='json').status_code, 403)
        api.force_authenticate(outsider.user)
        self.assertEqual(api.get(f'/api/tasks/{task.pk}/').status_code, 404)

        edit_url = reverse('admin:fellows_bulktaskassignment_change', args=[assignment.pk])
        self.assertContains(self.client.get(edit_url), 'Fellow dashboard preview')
        attachment = assignment.attachment
        edit_data = {
            'title': assignment.title, 'assign_to_future': 'on',
            'attachment-TOTAL_FORMS': '1', 'attachment-INITIAL_FORMS': '1',
            'attachment-0-id': attachment.pk, 'attachment-0-title': attachment.title,
            'attachment-0-url': attachment.url, 'attachment-0-resource_type_override': 'website',
            '_save': 'Save',
        }
        response = self.client.post(edit_url, edit_data)
        self.assertEqual(response.status_code, 302, response.context and response.context['errors'])
        attachment.refresh_from_db()
        self.assertFalse(attachment.is_published)
        self.assertEqual(attachment.kind, 'Website')
        api.force_authenticate(late.user)
        self.assertIsNone(api.get(f'/api/tasks/{task.pk}/').data['attachment'])

    def test_coordinator_can_choose_an_icon_and_edit_a_single_assignment(self):
        self.sign_in_coordinator()
        create_url = reverse('admin:fellows_task_assign')
        self.assertContains(self.client.get(create_url), 'admin-task-icon.js')
        data = {'title': 'Read the guide', 'target_mode': 'fellow', 'fellow': self.owner.pk}
        self.assertContains(self.client.post(create_url, {**data, 'icon': 'fa-unknown'}), 'Select a valid choice.')
        self.assertFalse(Task.objects.exists())
        self.assertEqual(self.client.post(create_url, {**data, 'icon': 'fa-book'}).status_code, 302)
        task = Task.objects.get(assigned_to=self.owner)
        self.assertEqual(task.icon, 'fa-book')

        url = reverse('admin:fellows_task_change', args=[task.pk])
        self.assertContains(self.client.get(url), '<option value="fa-book" selected>Reading</option>', html=True)
        new_details = {
            'title': 'Discuss the guide', 'description': 'Bring one idea.', 'due_date': '2026-12-10', 'icon': 'fa-lightbulb',
            'source': Task.Source.UNBOUND, 'scope': Task.Scope.PERSONAL, 'status': Task.Status.IN_PROGRESS,
            'assigned_to': self.owner.pk, 'cohort': self.cohort.pk, 'attachment-TOTAL_FORMS': '0',
            'attachment-INITIAL_FORMS': '0', '_save': 'Save',
        }
        self.assertEqual(self.client.post(url, new_details).status_code, 302)
        task.refresh_from_db()
        self.assertEqual((task.title, task.description, task.due_date, task.icon),
                         ('Discuss the guide', 'Bring one idea.', date(2026, 12, 10), 'fa-lightbulb'))

    def test_bulk_edit_updates_existing_and_new_recipients_without_resetting_progress(self):
        self.sign_in_coordinator()
        peer = self.make_fellow('peer', cohort=self.cohort)
        self.make_fellow('elsewhere', cohort=self.other)
        data = {
            'title': 'Read this', 'target_mode': BulkTaskAssignment.Audience.COHORT_INDIVIDUAL,
            'cohort': self.cohort.pk, 'icon': 'fa-book',
        }
        self.assertEqual(self.client.post(reverse('admin:fellows_task_assign'), data).status_code, 302)
        assignment = BulkTaskAssignment.objects.get()
        self.assertCountEqual(Task.objects.values_list('assigned_to_id', 'icon'),
                              [(self.owner.pk, 'fa-book'), (peer.pk, 'fa-book')])
        completed = Task.objects.get(assigned_to=self.owner)
        completed.status = Task.Status.COMPLETE
        completed.save(update_fields=['status'])
        unrelated = Task.objects.create(title=assignment.title, assigned_to=peer)

        url = reverse('admin:fellows_bulktaskassignment_change', args=[assignment.pk])
        details = {'title': 'Launch prep', 'description': 'Read chapter two.', 'icon': 'fa-rocket', 'due_date': '2026-12-10'}
        edit_data = {
            **details, 'assign_to_future': 'on', 'attachment-TOTAL_FORMS': '0', 'attachment-INITIAL_FORMS': '0',
            '_save': 'Save',
        }
        self.assertEqual(self.client.post(url, edit_data).status_code, 302)
        late = self.new_fellow('late', cohort=self.cohort)
        registrations = Task.objects.filter(bulk_recipient__assignment=assignment)
        self.assertCountEqual(registrations.values_list('assigned_to_id', 'status'), [
            (self.owner.pk, Task.Status.COMPLETE), (peer.pk, Task.Status.PENDING), (late.pk, Task.Status.PENDING),
        ])
        expected = {**details, 'due_date': date(2026, 12, 10)}
        self.assertEqual(registrations.filter(**expected).count(), 3)
        self.assertTrue(BulkTaskAssignment.objects.filter(pk=assignment.pk, **expected).exists())
        unrelated.refresh_from_db()
        self.assertEqual(unrelated.title, 'Read this')

        registration_url = reverse('admin:fellows_task_change', args=[completed.pk])
        page = self.client.get(registration_url)
        self.assertContains(page, url)
        self.assertNotContains(page, 'name="icon"')
        self.assertEqual(self.client.post(registration_url, {
            'title': 'Attempted override', 'icon': 'fa-star', 'status': Task.Status.COMPLETE, '_save': 'Save',
        }).status_code, 302)
        completed.refresh_from_db()
        self.assertEqual((completed.title, completed.icon), ('Launch prep', 'fa-rocket'))

    def test_team_assignment_creates_one_shared_task_when_a_cohort_gets_its_first_fellow(self):
        assignment, [initial] = publish_bulk_assignment(audience=BulkTaskAssignment.Audience.ALL_TEAM, title='Team work')
        self.assertEqual(initial.cohort_id, self.cohort.pk)
        first = self.new_fellow('first', cohort=self.other)
        task = Task.objects.get(cohort=self.other)
        task.status = Task.Status.COMPLETE
        task.save(update_fields=['status'])
        second = self.new_fellow('second', cohort=self.other)
        sync_assignment(assignment.pk)
        self.assertEqual(Task.objects.filter(cohort=self.other).count(), 1)
        api = APIClient()
        for fellow in (first, second):
            api.force_authenticate(fellow.user)
            self.assertEqual(api.get(f'/api/tasks/{task.pk}/').data['status'], 'complete')

    def test_reactivation_and_removal_keep_recipient_tracking_consistent(self):
        user = get_user_model().objects.create_user('inactive', is_active=False)
        fellow = Fellow.objects.create(user=user)
        assignment, _ = publish_bulk_assignment(audience=BulkTaskAssignment.Audience.ALL_INDIVIDUAL, title='Read this')
        self.assertFalse(Task.objects.filter(assigned_to=fellow).exists())
        with self.captureOnCommitCallbacks(execute=True):
            user.is_active = True
            user.save(update_fields=['is_active'])
        Task.objects.get(assigned_to=fellow).delete()
        with self.captureOnCommitCallbacks(execute=True):
            fellow.cohort = self.other
            fellow.save(update_fields=['cohort'])
        sync_assignment(assignment.pk)
        self.assertFalse(Task.objects.filter(assigned_to=fellow).exists())
        self.assertTrue(assignment.recipients.filter(fellow=fellow, task__isnull=True).exists())

    def test_coordinator_can_track_existing_copies_without_recreating_them(self):
        self.sign_in_coordinator()
        peer = self.make_fellow('peer', cohort=self.cohort)
        old = [
            Task.objects.create(
                title='Original task', assigned_to=fellow, cohort=self.cohort,
                status=Task.Status.COMPLETE, source=Task.Source.UNBOUND,
            )
            for fellow in (self.owner, peer)
        ]
        url = reverse('admin:fellows_task_changelist')
        data = {
            'action': 'track_future_recipients', '_selected_action': [old[0].pk],
            'confirm_future_recipients': 'Save', 'audience': BulkTaskAssignment.Audience.COHORT_INDIVIDUAL,
            'cohort': self.cohort.pk,
        }
        self.assertContains(self.client.post(url, data), 'Select every existing copy')
        data['_selected_action'].append(old[1].pk)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        late = self.new_fellow('late', cohort=self.cohort)
        self.assertEqual(Task.objects.count(), 3)
        self.assertEqual(Task.objects.filter(status=Task.Status.COMPLETE).count(), 2)
        self.assertEqual(Task.objects.get(assigned_to=late).title, 'Original task')
        self.assertEqual(
            set(BulkTaskAssignment.objects.get().recipients.exclude(fellow=late).values_list('task_id', flat=True)),
            {task.pk for task in old},
        )

    def test_fellow_can_add_edit_and_remove_a_resource_and_team_peers_can_only_view(self):
        api = APIClient()
        api.force_authenticate(self.owner.user)
        payload = {'title': 'Prepare notes', 'scope': 'team', 'attachment': self.attachment}
        invalid = {**payload, 'attachment': {**self.attachment, 'url': 'http://example.org/'}}
        self.assertEqual(api.post('/api/tasks/', invalid, format='json').status_code, 400)
        self.assertFalse(Task.objects.exists())
        response = api.post('/api/tasks/', payload, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['attachment']['kind'], 'File')
        url = f"/api/tasks/{response.data['id']}/"
        peer = self.make_fellow('peer', cohort=self.cohort)
        api.force_authenticate(peer.user)
        self.assertEqual(api.get(url).data['attachment']['title'], self.attachment['title'])
        self.assertEqual(api.patch(url, {'attachment': None}, format='json').status_code, 403)
        api.force_authenticate(self.owner.user)
        override = {**self.attachment, 'resource_type_override': 'website', 'resource_icon_override': 'guide'}
        self.assertEqual(api.patch(url, {'attachment': override}, format='json').data['attachment']['kind'], 'Website')
        self.assertIsNone(api.patch(url, {'attachment': None}, format='json').data['attachment'])
        self.assertFalse(TaskAttachment.objects.exists())

    def test_grouped_assignments_page_drills_into_registrations_and_deletes_only_its_batch(self):
        self.sign_in_coordinator()
        peer = self.make_fellow('peer', cohort=self.cohort)
        details = {'audience': BulkTaskAssignment.Audience.ALL_INDIVIDUAL, 'title': 'Expectations Form'}
        first, copies = publish_bulk_assignment(**details)
        second, others = publish_bulk_assignment(**details)
        TaskAttachment.objects.create(assignment=first, **self.attachment)
        first_copy = copies[0]
        first_copy.status = Task.Status.COMPLETE
        first_copy.save(update_fields=['status'])
        index = reverse('admin:fellows_task_changelist')
        with patch.object(TaskAdmin, 'list_per_page', 1):
            listing = self.client.get(index)
            self.assertEqual(listing.context['cl'].result_count, 2)
            second_page = self.client.get(index, {'p': 2})
            group, = second_page.context['cl'].result_list
            self.assertEqual((group['parent_id'], group['registrations'], group['completed']), (first.pk, 2, 1))
        detail = reverse('admin:fellows_task_registrations', args=['bulk', first.pk])
        self.assertContains(second_page, detail)
        response = self.client.get(detail)
        self.assertEqual({t.pk for t in response.context['cl'].result_list}, {t.pk for t in copies})
        for fellow in (self.owner, peer):
            self.assertContains(response, str(fellow))
        delete = reverse('admin:fellows_bulktaskassignment_delete', args=[first.pk])
        self.assertContains(response, delete)
        confirm = self.client.get(delete)
        self.assertEqual(dict(confirm.context['model_count'])['tasks'], 2)
        self.assertTrue(Task.objects.filter(pk=first_copy.pk).exists())
        self.assertEqual(self.client.post(delete, {'post': 'yes'}).status_code, 302)
        self.assertFalse(BulkTaskAssignment.objects.filter(pk=first.pk).exists())
        self.assertFalse(Task.objects.filter(pk__in=[t.pk for t in copies]).exists())
        self.assertFalse(TaskAttachment.objects.exists())
        late = self.new_fellow('late')
        self.assertEqual(list(Task.objects.filter(assigned_to=late).values_list(
            'bulk_recipient__assignment_id', flat=True)), [second.pk])
        self.assertTrue(all(Task.objects.filter(pk=t.pk).exists() for t in others))

    def test_unlinked_groups_can_be_reviewed_and_self_created_and_poll_tasks_stay_separate(self):
        self.sign_in_coordinator()
        peer = self.make_fellow('peer', cohort=self.cohort)
        details = {'title': 'Same title', 'source': Task.Source.UNBOUND}
        old = [Task.objects.create(assigned_to=fellow, **details) for fellow in (self.owner, peer, self.owner)]
        different = Task.objects.create(assigned_to=self.owner, description='Other work', **details)
        independent = [Task.objects.create(title='Same title', assigned_to=fellow) for fellow in (self.owner, peer)]
        poll = AvailabilityRequest.objects.create(title='Poll', start_date=self.cohort.start_date,
                                                 end_date=self.cohort.end_date)
        poll.create_tasks_for_fellows()
        index = reverse('admin:fellows_task_changelist')
        groups = self.client.get(index).context['cl'].result_list
        self.assertCountEqual([(group['kind'], group['registrations']) for group in groups],
                              [('matching', 3), ('matching', 1), ('single', 1), ('single', 1), ('poll', 2)])
        detail = reverse('admin:fellows_task_registrations', args=['matching', old[0].pk])
        response = self.client.get(detail)
        self.assertEqual({t.pk for t in response.context['cl'].result_list}, {t.pk for t in old})
        data = {'action': 'delete_selected', '_selected_action': [t.pk for t in old], 'index': '0'}
        self.assertEqual(dict(self.client.post(detail, data).context['model_count'])['tasks'], 3)
        self.assertRedirects(self.client.post(detail, {**data, 'post': 'yes'}), index)
        self.assertEqual(Task.objects.filter(pk__in=[different.pk, *(t.pk for t in independent)]).count(), 3)
        self.assertEqual(poll.tasks.count(), 2)

    def test_team_registrations_show_shared_status_and_members(self):
        self.sign_in_coordinator()
        peer = self.make_fellow('peer', cohort=self.cohort)
        assignment, [task] = publish_bulk_assignment(title='Team work', audience=BulkTaskAssignment.Audience.ALL_TEAM)
        page = self.client.get(reverse('admin:fellows_task_registrations', args=['bulk', assignment.pk]))
        self.assertContains(page, str(peer))
        self.assertContains(page, str(self.owner))
        self.assertContains(page, task.get_status_display())
        self.assertEqual(page.context['cl'].result_count, 1)

    def test_bulk_delete_requires_both_permissions_and_handles_selected_batches(self):
        self.sign_in_coordinator()
        assignment, [task] = publish_bulk_assignment(title='Work', audience=BulkTaskAssignment.Audience.ALL_INDIVIDUAL)
        group = Group.objects.get(name='UNbound coordinators')
        permission = Permission.objects.get(codename='delete_task')
        group.permissions.remove(permission)
        delete = reverse('admin:fellows_bulktaskassignment_delete', args=[assignment.pk])
        self.assertEqual(self.client.post(delete, {'post': 'yes'}).status_code, 403)
        self.assertTrue(Task.objects.filter(pk=task.pk).exists())
        group.permissions.add(permission)
        listing = reverse('admin:fellows_bulktaskassignment_changelist')
        self.assertEqual(self.client.post(listing, {
            'action': 'delete_selected', '_selected_action': [assignment.pk], 'post': 'yes',
        }).status_code, 302)
        self.assertFalse(Task.objects.exists())

    def test_repeated_bulk_form_submission_creates_one_batch_and_attachment(self):
        self.sign_in_coordinator()
        url = reverse('admin:fellows_task_assign')
        page = self.client.get(url)
        token = page.context['form']['submission_id'].value()
        data = {
            'submission_id': token, 'target_mode': BulkTaskAssignment.Audience.ALL_INDIVIDUAL, 'title': 'Form',
            'attachment-title': self.attachment['title'], 'attachment-url': self.attachment['url'],
        }
        for _ in range(2):
            self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual((BulkTaskAssignment.objects.count(), Task.objects.count(), TaskAttachment.objects.count()),
                         (1, 1, 1))

    def test_removing_a_cohort_cascades_through_its_bulk_assignment(self):
        self.sign_in_coordinator()
        assignment, [copy] = publish_bulk_assignment(
            title='Cohort work', audience=BulkTaskAssignment.Audience.COHORT_INDIVIDUAL, cohort=self.cohort,
        )
        personal = Task.objects.create(assigned_to=self.owner, cohort=self.cohort, title='My own notes')
        url = reverse('admin:fellows_cohort_delete', args=[self.cohort.pk])
        self.assertEqual(dict(self.client.get(url).context['model_count'])['tasks'], 1)
        self.assertEqual(self.client.post(url, {'post': 'yes'}).status_code, 302)
        self.assertFalse(BulkTaskAssignment.objects.filter(pk=assignment.pk).exists())
        self.assertFalse(Task.objects.filter(pk=copy.pk).exists())
        self.assertTrue(Task.objects.filter(pk=personal.pk).exists())

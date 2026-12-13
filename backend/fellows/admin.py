from base64 import b64encode
from uuid import UUID, uuid4

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.options import IncorrectLookupParameters
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.http import Http404, HttpResponseForbidden, HttpResponseNotAllowed
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from .admin_tools import (
    AssignedDirectly, AwaitingResponses, CurrentCohort, InvitationState, PublicationActions, RosterActions, VisibleToCohort,
)
from .badges_engine import evaluate_and_sync_badges
from .milestone_admin import BadgeSetup, MeetingRoster
from .coordinator import (
    current_registrations, overdue_tasks, poll_counts, poll_summary, receipt, recipient_counts, task_cohort,
)
from .forms import (
    AvailabilityRequestAdminForm, BadgeAdminForm, InviteBatchForm, SharedDriveResourceForm, TaskAttachmentForm,
    TaskIconField, ChapterForm, CohortForm, CohortLinkForm, GoalForm, InviteEditForm, MeetingForm,
)
from .models import (
    Chapter, Cohort, CohortDriveLink, ConfirmedMeeting, SharedDriveResource, SDG, Fellow, Task, MeetingAvailability, Badge, FellowBadge,
    InviteCode, AvailabilityRequest, Phase, ReminderBatch, ReminderDelivery, BulkTaskAssignment, TaskAttachment,
    BulkTaskRecipient, CoordinatorSubmission, generate_random_code,
)
from .resource_appearance import RESOURCE_PREVIEW_OPTIONS
from .task_assignments import (
    BULK_TASK_EDIT_FIELDS, active_fellows, adopt_existing_tasks, delete_bulk_assignments, publish_bulk_assignment,
    sync_assignment, update_assignment_tasks,
)
from .task_groups import AssignmentChangeList, registration_group


from .reminder_content import (
    incomplete_reminder_tasks, pending_tasks_email, pending_tasks_for_fellow, task_reminder_drafts,
)


admin.site.site_header = 'UNbound Administration'
admin.site.site_title = 'UNbound'
admin.site.index_title = 'Manage your fellowship'


@admin.register(Phase)
class PhaseAdmin(admin.ModelAdmin):
    list_display = ['name', 'description', 'order']
    list_editable = ['order']
    search_fields = ['name']

    def get_deleted_objects(self, objs, request):
        deleted, counts, permissions, protected = super().get_deleted_objects(objs, request)
        rules = Badge.objects.filter(required_phase__in=[obj.name for obj in objs])
        return deleted, counts, permissions, [*protected, *(f'Badge rule for {b.name}' for b in rules)]


@admin.register(Chapter)
class ChapterAdmin(admin.ModelAdmin):
    form = ChapterForm
    list_display = ['name', 'country', 'country_code', 'timezone', 'founded_year']
    search_fields = ['name', 'country']


@admin.register(SDG)
class SDGAdmin(admin.ModelAdmin):
    form = GoalForm
    list_display = ['code', 'name', 'color']
    ordering = ['code']
    search_fields = ['name', 'code']


class ResourceAppearanceAdmin:
    class Media:
        css = {'all': (
            'https://fonts.googleapis.com/css2?family=Montserrat:wght@400..800&display=swap',
            'https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.1/css/all.min.css',
            'resource-cards.css',
        )}
        js = ('resource-preview.js',)

    @admin.display(description='Fellow dashboard preview')
    def resource_preview(self, resource):
        return render_to_string('admin/fellows/resource_preview.html', {
            'link': resource, 'options': RESOURCE_PREVIEW_OPTIONS,
        })


class CohortDriveLinkInline(ResourceAppearanceAdmin, admin.StackedInline):
    form = CohortLinkForm
    model = CohortDriveLink
    fields = [
        'title', 'url', 'description', ('resource_type_override', 'resource_icon_override'),
        'resource_preview', ('is_published', 'pinned_by'), 'confirm_duplicate',
    ]
    readonly_fields = ['resource_preview', 'pinned_by']
    extra = 0

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('pinned_by__user')


@admin.register(Cohort)
class CohortAdmin(admin.ModelAdmin):
    form = CohortForm
    inlines = [CohortDriveLinkInline]
    readonly_fields = ['cohort_overview']
    fieldsets = [
        ('Cohort', {'fields': ('name', ('start_date', 'end_date'), 'is_active', 'confirm_archive')}),
        ('Roster and activity', {'fields': ('cohort_overview',)}),
        ('Project and progress', {'fields': ('project_name', 'project_description', 'phase', 'selected_sdgs')}),
    ]

    def get_fieldsets(self, request, obj=None):
        required = ('view_fellow', 'view_task', 'view_invitecode')
        if not obj or not all(request.user.has_perm('fellows.' + perm) for perm in required):
            return [self.fieldsets[0], self.fieldsets[2]]
        return self.fieldsets

    @admin.display(description='Cohort overview')
    def cohort_overview(self, obj):
        members = list(Fellow.objects.filter(cohort=obj).select_related('user'))
        invites = InviteCode.available().filter(cohort=obj).count()
        pending = incomplete_reminder_tasks(Task.objects.filter(task_cohort(obj))).count()
        return format_html(
            '<a href="{}?cohort__id__exact={}">{} members</a> · '
            '<a href="{}?cohort__id__exact={}&amp;state=available">{} available codes</a> · '
            '<a href="{}?cohort__id__exact={}&amp;deadline=open">{} open registrations</a><p>{}</p>',
            reverse('admin:fellows_fellow_changelist'), obj.pk, len(members),
            reverse('admin:fellows_invitecode_changelist'), obj.pk, invites,
            reverse('admin:fellows_task_all_registrations'), obj.pk, pending,
            format_html_join(', ', '<a href="{}">{}</a>', (
                (reverse('admin:fellows_fellow_change', args=[member.pk]), member) for member in members
            )),
        )

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if change and 'is_active' in form.changed_data:
            if not obj.is_active:
                InviteCode.objects.filter(cohort=obj, is_active=True).update(is_active=False)
            else:
                from .task_assignments import sync_fellow_assignments
                for pk in active_fellows().filter(cohort=obj).values_list('pk', flat=True):
                    transaction.on_commit(lambda pk=pk: sync_fellow_assignments(pk), robust=True)

    list_display = ['name', 'project_name', 'phase', 'start_date', 'end_date', 'is_active']
    list_select_related = ['phase']
    list_filter = ['is_active', 'phase']
    search_fields = ['name', 'project_name', 'project_description']
    filter_horizontal = ['selected_sdgs']

    def get_deleted_objects(self, objs, request):
        deleted, counts, permissions, protected = super().get_deleted_objects(objs, request)
        polls = AvailabilityRequest.objects.filter(cohort__in=objs, assign_to_all=False)
        if InviteCode.objects.filter(cohort__in=objs, is_active=True).exists():
            protected = [*protected, 'Disable or reassign active invitations before deleting this cohort.']
        if polls.exists():
            protected = [*protected, 'Reassign the targeted WhenBound polls before deleting their cohort. You can mark the cohort inactive to archive it.']
        return deleted, counts, permissions, protected


@admin.register(SharedDriveResource)
class SharedDriveResourceAdmin(PublicationActions, ResourceAppearanceAdmin, admin.ModelAdmin):
    actions = ['unpublish']
    change_list_template = 'admin/fellows/resources.html'
    form = SharedDriveResourceForm
    readonly_fields = ['resource_preview']
    list_display = ['title', 'audience', 'publication_state']
    list_filter = ['audience', 'is_published', VisibleToCohort, ('cohorts', AssignedDirectly)]
    filter_horizontal = ['cohorts']
    search_fields = ['title', 'description', 'url']
    fieldsets = [
        ('Resource', {'fields': ('title', 'url', 'description')}),
        ('Audience and publication', {'fields': ('audience', 'cohorts', 'is_published', 'confirm_expansion', 'confirm_duplicate', 'resource_preview')}),
        ('Appearance and scheduling', {'fields': (('resource_type_override', 'resource_icon_override'),
                                                   'publish_at', 'unpublish_at'), 'classes': ('collapse',)}),
    ]


    @admin.display(description='Publication')
    def publication_state(self, obj):
        if not obj.is_published:
            return 'Unpublished'
        now = timezone.now()
        if obj.unpublish_at and obj.unpublish_at <= now:
            return 'Ended'
        if obj.publish_at and obj.publish_at > now:
            return 'Scheduled'
        return 'Published'

    def changelist_view(self, request, extra_context=None):
        context = dict(extra_context or {})
        visible = request.GET.get('visible_to', '')
        if visible.isdecimal() and (request.user.has_perm('fellows.view_cohortdrivelink')
                                    or request.user.has_perm('fellows.change_cohortdrivelink')):
            context['visible_links'] = CohortDriveLink.objects.filter(
                cohort_id=visible, cohort__is_active=True, is_published=True,
            ).select_related('pinned_by__user')
        return super().changelist_view(request, context)


@admin.register(CohortDriveLink)
class CohortLinkAdmin(PublicationActions, ResourceAppearanceAdmin, admin.ModelAdmin):
    form = CohortLinkForm
    actions = ['unpublish']
    list_display = ['title', 'cohort', 'pinned_by', 'is_published']
    list_filter = ['cohort', 'is_published']
    list_select_related = ['cohort', 'pinned_by__user']
    search_fields = ['title', 'url', 'cohort__name']
    readonly_fields = ['pinned_by', 'resource_preview']
    fields = ['cohort', 'title', 'url', 'description', 'resource_type_override', 'resource_icon_override',
              'resource_preview', 'pinned_by', 'is_published', 'confirm_duplicate']

    def get_readonly_fields(self, request, obj=None):
        return [*self.readonly_fields, 'cohort'] if obj and obj.pinned_by_id else self.readonly_fields

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'cohort':
            kwargs['queryset'] = Cohort.objects.filter(is_active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(ConfirmedMeeting)
class ConfirmedMeetingAdmin(MeetingRoster, PublicationActions, admin.ModelAdmin):
    form = MeetingForm
    actions = ['unpublish']
    fields = ['cohort', 'title', 'starts_at', 'ends_at', 'meet_url', 'is_published', 'confirm_overlap']

    def get_changeform_initial_data(self, request):
        from datetime import datetime, timedelta
        data = super().get_changeform_initial_data(request)
        if 'slot' in request.GET and request.user.has_perm('fellows.view_availabilityrequest'):
            try:
                poll = AvailabilityRequest.objects.get(pk=int(request.GET.get('poll', '')), is_active=True)
                start = datetime.fromisoformat(request.GET['slot'])
            except (ValueError, AvailabilityRequest.DoesNotExist):
                return {}
            if start.date() in poll.candidate_dates() and poll.start_hour <= start.hour < poll.end_hour:
                return {
                    'title': poll.title, 'cohort': poll.cohort_id if not poll.assign_to_all else None,
                    'starts_at': start, 'ends_at': start + timedelta(hours=1), 'is_published': False,
                }
        return data

    list_display = ['title', 'cohort', 'starts_at', 'ends_at', 'is_published']
    list_filter = ['cohort', 'is_published']
    list_select_related = ['cohort']
    search_fields = ['title']


@admin.register(InviteCode)
class InviteCodeAdmin(admin.ModelAdmin):
    form = InviteEditForm
    list_display = ['code', 'state', 'times_used', 'max_uses', 'cohort', 'role', 'expires_at', 'created_at']
    list_filter = [InvitationState, 'cohort', 'role']
    list_select_related = ['cohort']
    actions = ['disable_codes']
    change_list_template = 'admin/fellows/invitecode/list.html'
    fieldsets = [
        ('Invitation', {'fields': ('code', 'cohort', 'is_active')}),
        ('Advanced', {'fields': ('role', 'expires_at', 'max_uses'), 'classes': ('collapse',)}),
        ('History', {'fields': ('times_used', 'created_by', 'created_at')}),
    ]

    def get_queryset(self, request):
        query = super().get_queryset(request)
        if request.method == 'POST' and getattr(request.resolver_match, 'url_name', '') == 'fellows_invitecode_change':
            return query.select_for_update(of=('self',))
        return query

    @admin.display(description='Status')
    def state(self, obj):
        if obj.times_used >= obj.max_uses:
            return 'Used up'
        if not obj.is_active or obj.cohort_id and not obj.cohort.is_active:
            return 'Disabled'
        if obj.expires_at and obj.expires_at <= timezone.now():
            return 'Expired'
        return 'Available'

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    @admin.action(permissions=['change'], description='Disable selected invitations')
    def disable_codes(self, request, queryset):
        with transaction.atomic():
            items = list(queryset.filter(is_active=True))
            InviteCode.objects.filter(pk__in=[obj.pk for obj in items]).update(is_active=False)
            for obj in items:
                self.log_change(request, obj, 'Disabled invitation.')
        self.message_user(request, f'Disabled {len(items)} invitation(s).')

    def changelist_view(self, request, extra_context=None):
        batch_id = request.session.get('latest_invite_batch')
        context = dict(extra_context or {})
        if batch_id and self.has_add_permission(request) and self.has_view_or_change_permission(request):
            batch = CoordinatorSubmission.objects.filter(creator=request.user, kind='invitations', pk=batch_id).first()
            if batch:
                context['batch_codes'] = list(InviteCode.available().filter(
                    pk__in=batch.records, created_by=request.user,
                ).order_by('pk').values_list('code', flat=True))
                del request.session['latest_invite_batch']
        return super().changelist_view(request, context)

    search_fields = ['code']
    readonly_fields = ['times_used', 'created_at', 'created_by']

    def get_urls(self):
        return [
            path('generate/', self.admin_site.admin_view(self.generate_invites), name='fellows_invitecode_generate'),
        ] + super().get_urls()

    def generate_invites(self, request):
        if not self.has_add_permission(request):
            return HttpResponseForbidden('You do not have permission to generate invitations.')
        form = InviteBatchForm(request.POST if request.method == 'POST' else None)
        if request.method == 'POST' and form.is_valid():
            data = form.cleaned_data
            from django.db import IntegrityError
            from .forms import validate_custom_code
            try:
                with transaction.atomic():
                    batch, new = receipt(request.user, 'invitations', data['submission_id'])
                    if new:
                        if data['code']:
                            validate_custom_code(data['code'])
                        items = InviteCode.objects.bulk_create([
                            InviteCode(created_by=request.user, cohort=data['cohort'], max_uses=data['max_uses'],
                                       role=data['role'], expires_at=data['expires_at'],
                                       code=data['code'].upper() or generate_random_code())
                            for _ in range(data['count'])
                        ])
                        batch.records = [item.pk for item in items]
                        batch.save(update_fields=['records'])
                        self.log_addition(request, items[0], f'Created {len(items)} invitation(s) in batch {batch.pk}.')
            except ValidationError as error:
                form.add_error('code', error)
            except IntegrityError:
                form.add_error('code', 'Code already in use. Choose another or generate a fresh code.')
            else:
                request.session['latest_invite_batch'] = str(batch.pk)
                message = f'Created {len(batch.records)} invitation(s).' if new else 'Already created. No duplicates added.'
                self.message_user(request, message, messages.SUCCESS)
                return redirect('admin:fellows_invitecode_changelist')
        return render(request, 'admin/fellows/invitecode/generate.html', {
            **self.admin_site.each_context(request), 'title': 'Generate invitations', 'form': form,
        })


class FellowBadgeInline(admin.TabularInline):
    model = FellowBadge
    fields = ['badge', 'earned', 'progress', 'earned_at', 'feedback']
    extra = 0
    readonly_fields = ['progress', 'earned_at']
    can_delete = False

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('badge', 'fellow__user').defer('badge__icon_png')


class TaskAssignmentForm(forms.Form):
    submission_id = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4, required=False)
    TARGET_CHOICES = [
        ("fellow", "One fellow"),
        ("cohort_team", "One cohort — shared team assignment"),
        *BulkTaskAssignment.Audience.choices,
    ]

    enrollment = forms.ChoiceField(
        choices=[('future', 'Include future eligible recipients'), ('current', 'Current recipients only')],
        initial='future', required=False, label='Automatic assignment',
    )
    title = forms.CharField(max_length=300)
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 4}))
    target_mode = forms.ChoiceField(label='Assign to', choices=[('', 'Choose a target'), *TARGET_CHOICES])
    fellow = forms.ModelChoiceField(queryset=Fellow.objects.none(), required=False)
    cohort = forms.ModelChoiceField(queryset=Cohort.objects.none(), required=False)
    due_date = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text="Optional due date.",
    )
    icon = TaskIconField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["fellow"].queryset = active_fellows().select_related('user', 'cohort')
        self.fields["cohort"].queryset = Cohort.objects.filter(is_active=True)

    def clean(self):
        cleaned = super().clean()
        mode = cleaned.get("target_mode")
        fellow = cleaned.get("fellow")
        cohort = cleaned.get("cohort")
        if mode in BulkTaskAssignment.Audience.values and cleaned.get('enrollment') == 'current':
            targets = active_fellows()
            if mode == 'all_cohorts_team':
                targets = targets.exclude(cohort=None)
            if mode == 'cohort_individual':
                targets = targets.filter(cohort=cohort)
            if not targets.exists():
                self.add_error('enrollment', 'No current recipients. Include future recipients or change the audience.')
        if mode == "fellow" and not fellow:
            self.add_error("fellow", "Choose the fellow who should receive this task.")
        elif mode in {"cohort_individual", "cohort_team"} and not cohort:
            self.add_error("cohort", "Choose a cohort.")

        if mode == "fellow":
            cleaned["cohort"] = None
        elif mode in {"cohort_individual", "cohort_team"}:
            cleaned["fellow"] = None
        else:
            cleaned["fellow"] = None
            cleaned["cohort"] = None
        return cleaned


class AdoptTaskAssignmentForm(forms.Form):
    audience = forms.ChoiceField(choices=BulkTaskAssignment.Audience.choices)
    cohort = forms.ModelChoiceField(
        queryset=Cohort.objects.filter(is_active=True), required=False, help_text='Choose the original cohort for a one-cohort assignment.',
    )

    def clean(self):
        data = super().clean()
        if data.get('audience') == BulkTaskAssignment.Audience.COHORT_INDIVIDUAL:
            if not data.get('cohort'):
                self.add_error('cohort', 'Choose the original cohort.')
        else:
            data['cohort'] = None
        return data


@admin.register(Fellow)
class FellowAdmin(RosterActions, admin.ModelAdmin):
    actions = ['assign_cohort', 'award_badges']
    change_list_template = 'admin/fellows/people.html'
    list_display = ['__str__', 'role', 'chapter', 'cohort', 'get_current_phase', 'xp_points']
    list_filter = ['role', 'chapter', 'cohort']
    search_fields = ['user__first_name', 'user__last_name', 'user__email']
    inlines = [FellowBadgeInline]
    autocomplete_fields = ['user', 'chapter', 'cohort']
    list_select_related = ['user', 'chapter', 'cohort__phase']
    readonly_fields = ['xp_points', 'get_current_phase', 'progress_summary', 'attendance_summary']
    fieldsets = [
        ('Fellow', {'fields': ('user', 'role', 'chapter', 'cohort')}),
        ('Progress', {'fields': ('get_current_phase', 'xp_points', 'progress_summary')}),
        ('Preferences', {'fields': ('accent_palette', 'meeting_timezone'), 'classes': ('collapse',)}),
    ]

    @admin.display(description='Progress')
    def progress_summary(self, obj):
        if not obj or not obj.pk:
            return 'Save the fellow first.'
        from .views import visible_tasks
        amounts = visible_tasks(obj).aggregate(total=Count('pk'), done=Count('pk', filter=Q(status='complete')))
        return f"{amounts['done']} of {amounts['total']} tasks complete · {obj.badges.filter(earned=True).count()} badges earned"

    @admin.display(description='Attendance')
    def attendance_summary(self, obj):
        if not obj or not obj.pk:
            return 'Save the fellow first.'
        roll = obj.attendance.aggregate(total=Count('pk'), present=Count('pk', filter=Q(present=True)))
        return f"{roll['present']} of {roll['total']} recorded meetings attended"

    def get_fieldsets(self, request, obj=None):
        fields = ['get_current_phase', 'xp_points']
        if request.user.has_perms(['fellows.view_task', 'fellows.view_fellowbadge']):
            fields.append('progress_summary')
        if request.user.has_perm('fellows.view_meetingattendance'):
            fields.append('attendance_summary')
        return [self.fieldsets[0], ('Progress', {'fields': fields}), self.fieldsets[2]]

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if request.method == 'POST' and getattr(request.resolver_match, 'url_name', '') == 'fellows_fellow_change':
            return queryset.select_for_update(of=('self',))
        return queryset

    def save_formset(self, request, form, formset, change):
        super().save_formset(request, form, formset, change)
        if formset.model is FellowBadge and formset.has_changed():
            evaluate_and_sync_badges(form.instance)

    def has_prepare_drafts_permission(self, request):
        return self.has_change_permission(request) and (
            request.user.has_perm('fellows.view_task') or request.user.has_perm('fellows.change_task')
        )

    @admin.display(description='Current Phase')
    def get_current_phase(self, obj):
        return obj.cohort.current_phase if obj.cohort else '-'

    def get_urls(self):
        custom_urls = [
            path(
                "send-pending-reminders/",
                self.admin_site.admin_view(self.send_pending_reminders),
                name="fellows_fellow_send_pending_reminders",
            ),
        ]
        return custom_urls + super().get_urls()

    def send_pending_reminders(self, request):
        if not self.has_prepare_drafts_permission(request):
            return HttpResponseForbidden('You do not have permission to email fellows.')
        if request.method not in ('GET', 'POST'):
            return HttpResponseNotAllowed(['GET', 'POST'])
        if request.method == 'POST':
            try:
                batch_id = UUID(request.POST.get('batch_id', ''))
            except (ValueError, TypeError, AttributeError):
                return HttpResponseForbidden('Invalid reminder preview.')
            with transaction.atomic():
                batch = ReminderBatch.objects.select_for_update().filter(pk=batch_id, created_by=request.user).first()
                if not batch:
                    self.message_user(request, 'Reminder preview not found. Open a new preview.', messages.ERROR)
                    return redirect('admin:fellows_fellow_changelist')
                if batch.queued_at:
                    self.message_user(request, 'This batch was already submitted; no duplicate emails were queued.', messages.INFO)
                    return redirect('admin:fellows_fellow_changelist')
                batch.queued_at = timezone.now()
                batch.save(update_fields=['queued_at'])
                batch.deliveries.filter(state='draft').update(state='queued')
            if settings.EMAIL_BACKEND.endswith('console.EmailBackend'):
                from .reminders import dispatch_reminders
                dispatch_reminders(batch.deliveries.all())
                self.message_user(request, 'Reminder previews were written to server logs. No inbox delivery was attempted.', messages.SUCCESS)
            else:
                self.message_user(request, 'Reminders queued. The delivery worker will process this batch.', messages.SUCCESS)
            return redirect('admin:fellows_fellow_changelist')
        batch = ReminderBatch.objects.create(created_by=request.user)
        rows = []
        for fellow in active_fellows().select_related('user', 'cohort'):
            tasks = pending_tasks_for_fellow(fellow)
            if tasks and fellow.user.email:
                rows.append(ReminderDelivery(batch=batch, fellow=fellow, email=fellow.user.email, body=pending_tasks_email(fellow, tasks)))
        ReminderDelivery.objects.bulk_create(rows)
        return render(request, 'admin/fellows/fellow/reminder_preview.html', {
            **self.admin_site.each_context(request), 'opts': self.model._meta,
            'title': 'Review pending-assignment reminders', 'batch': batch,
            'deliveries': rows, 'console_mode': settings.EMAIL_BACKEND.endswith('console.EmailBackend'),
        })


class TaskEditForm(forms.ModelForm):
    icon = TaskIconField()

    class Meta:
        model = Task
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'icon' in self.fields:
            self.fields['icon'].set_current_value(self.instance.icon, team=self.instance.scope == Task.Scope.TEAM)

    def clean(self):
        values = super().clean()
        if self.instance.source == Task.Source.UNBOUND or self.instance.availability_request_id:
            if self.data.get(self.add_prefix('due_time')):
                self.add_error(None, 'Due time is available only on dated self-created tasks. Edit the parent deadline instead.')
        elif values.get('due_time') and not values.get('due_date'):
            self.add_error('due_time', 'Choose a due date first.')
        if values.get('scope') == Task.Scope.TEAM and not values.get('cohort'):
            self.add_error('cohort', 'Choose the cohort that shares this task.')
        if values.get('scope') == Task.Scope.PERSONAL and not values.get('assigned_to'):
            self.add_error('assigned_to', 'Choose the fellow responsible for this task.')
        return values


class OverdueTaskFilter(admin.SimpleListFilter):
    title = 'Deadline'
    parameter_name = 'deadline'

    def lookups(self, request, model_admin):
        return [('overdue', 'Overdue and incomplete'), ('open', 'All incomplete')]

    def queryset(self, request, queryset):
        if self.value() == 'overdue':
            return overdue_tasks(queryset)
        if self.value() == 'open':
            return incomplete_reminder_tasks(queryset)
        return queryset


class TaskAttachmentInline(ResourceAppearanceAdmin, admin.StackedInline):
    model = TaskAttachment
    fk_name = 'task'
    extra = 1
    max_num = 1
    fields = [
        'title', 'url', 'description', ('resource_type_override', 'resource_icon_override'),
        'resource_preview', 'is_published',
    ]
    readonly_fields = ['resource_preview']


class BulkTaskAttachmentInline(TaskAttachmentInline):
    fk_name = 'assignment'


class BulkTaskEditForm(forms.ModelForm):
    icon = TaskIconField()

    class Meta:
        model = BulkTaskAssignment
        fields = [*BULK_TASK_EDIT_FIELDS, 'assign_to_future']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'icon' in self.fields:
            self.fields['icon'].set_current_value(
                self.instance.icon, team=self.instance.audience == BulkTaskAssignment.Audience.ALL_TEAM,
            )


@admin.register(BulkTaskAssignment)
class BulkTaskAssignmentAdmin(admin.ModelAdmin):
    form = BulkTaskEditForm
    list_display = ['title', 'id', 'audience', 'cohort', 'due_date', 'registrations', 'assign_to_future']
    list_filter = ['audience', 'assign_to_future']
    search_fields = ['title', 'description']
    ordering = ['title', 'pk']
    readonly_fields = ['audience', 'cohort']
    fieldsets = [
        ('Assignment', {
            'fields': BULK_TASK_EDIT_FIELDS,
            'description': 'Changes here apply to all current and future registrations. Each recipient keeps their completion status.',
        }),
        ('Recipients', {'fields': ('audience', 'cohort', 'assign_to_future')}),
    ]
    inlines = [BulkTaskAttachmentInline]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and request.user.has_perm('fellows.delete_task')

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if not request.user.has_perm('fellows.change_task'):
            return [*fields, *BULK_TASK_EDIT_FIELDS]
        return fields

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if request.method == 'POST' and getattr(request.resolver_match, 'url_name', '') == 'fellows_bulktaskassignment_change':
            # The change form holds this lock until the assignment, copies, and attachment all save.
            return queryset.select_for_update()
        return queryset.select_related('cohort').annotate(task_count=Count('recipients__task'))

    @admin.display(description='Registrations', ordering='task_count')
    def registrations(self, obj):
        url = reverse('admin:fellows_task_registrations', args=['bulk', obj.pk])
        return format_html('<a href="{}">{}</a>', url, obj.task_count)

    def delete_model(self, request, obj):
        delete_bulk_assignments([obj.pk])

    def delete_queryset(self, request, queryset):
        delete_bulk_assignments(queryset.values_list('pk', flat=True))

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        update_assignment_tasks(obj, form.changed_data)
        if 'assign_to_future' in form.changed_data and obj.assign_to_future:
            transaction.on_commit(lambda: sync_assignment(obj.pk), robust=True)


@admin.register(Task)
class TaskAdmin(ResourceAppearanceAdmin, admin.ModelAdmin):
    form = TaskEditForm
    change_list_template = "admin/fellows/task/change_list.html"
    actions = ['prepare_selected_task_drafts', 'track_future_recipients']
    list_display = ['title', 'registered_to', 'current_cohort', 'scope', 'status', 'source', 'due_date', 'due_time', 'created_at']
    list_filter = [OverdueTaskFilter, 'status', 'scope', 'source', CurrentCohort]
    search_fields = ['title', 'description', 'assigned_to__user__email', 'assigned_to__user__first_name', 'assigned_to__user__last_name']
    list_select_related = ['assigned_to__user', 'assigned_to__cohort', 'cohort']
    readonly_fields = ['bulk_assignment_link']
    @admin.display(description='Current cohort')
    def current_cohort(self, obj):
        if obj.scope == 'personal' and obj.assigned_to_id:
            return obj.assigned_to.cohort
        return obj.cohort

    @admin.display(description='Task color')
    def brand_color(self, obj):
        return format_html('<span class="brand-sample">{}</span>', 'UNbound blue')

    def get_fieldsets(self, request, obj=None):
        program = obj and (obj.source == Task.Source.UNBOUND or obj.availability_request_id)
        deadline = 'due_date' if program else ('due_date', 'due_time')
        return [
            ('Assignment', {'fields': ('title', 'description', 'source', 'status', deadline)}),
            ('Who completes it', {'fields': ('scope', 'assigned_to', 'cohort', 'bulk_assignment_link'),
                                  'description': 'For individual tasks the cohort records the original assignment.'}),
            ('Appearance', {'fields': ('icon', 'brand_color' if program else 'color'), 'classes': ('collapse',)}),
        ]

    autocomplete_fields = ['assigned_to', 'cohort']
    inlines = [TaskAttachmentInline]

    @admin.display(description='Registered fellows')
    def registered_to(self, task):
        if task.scope == Task.Scope.TEAM and task.cohort_id:
            return format_html_join('', '<div>{}</div>', ((str(fellow),) for fellow in task.cohort.task_members)) or '—'
        return task.assigned_to

    def get_queryset(self, request):
        tasks = super().get_queryset(request)
        if request.method == 'POST' and getattr(request.resolver_match, 'url_name', '') == 'fellows_task_change':
            tasks = tasks.select_for_update()
        if getattr(request, 'task_registration_list', False) or getattr(request.resolver_match, 'url_name', '') == 'fellows_task_changelist':
            tasks = current_registrations(tasks)
        criteria = getattr(request, 'task_registration_filter', None)
        if criteria is not None:
            tasks = tasks.filter(criteria)
        if getattr(request, 'task_registration_list', False) or '_popup' in request.GET:
            members = active_fellows().select_related('user')
            tasks = tasks.prefetch_related(Prefetch('cohort__fellows', queryset=members, to_attr='task_members'))
        return tasks

    def get_changelist(self, request, **kwargs):
        if not getattr(request, 'task_registration_list', False) and '_popup' not in request.GET:
            return AssignmentChangeList
        return super().get_changelist(request, **kwargs)

    def registrations_view(self, request, kind=None, reference=None):
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied
        request.task_registration_list = True
        request.registration_kind = kind
        context = {'title': 'All task registrations'}
        if kind:
            if kind not in {'bulk', 'poll', 'matching', 'single'}:
                raise Http404
            label, request.task_registration_filter = registration_group(kind, reference)
            context.update(title=f'{label} — registrations', group_kind=kind, group_reference=reference)
            context['full_count'] = current_registrations(Task.objects.filter(request.task_registration_filter)).count()
            if kind == 'bulk' and request.user.has_perm('fellows.change_bulktaskassignment'):
                context['exclusions'] = BulkTaskRecipient.objects.filter(
                    assignment_id=reference, task=None,
                ).select_related('fellow__user', 'cohort')
            if kind == 'bulk' and 'restore' in request.POST:
                return self.restore_registration(request, reference)
        response = self.changelist_view(request, context)
        # The representative row in an older group can itself be among the deleted registrations.
        if (kind in {'matching', 'single'} and request.POST.get('action') == 'delete_selected'
                and request.POST.get('post') and response.status_code == 302):
            return redirect('admin:fellows_task_changelist')
        return response

    def get_inlines(self, request, obj=None):
        return [] if obj and (getattr(obj, 'bulk_recipient', None) or obj.availability_request_id) else super().get_inlines(request, obj)

    def get_readonly_fields(self, request, obj=None):
        fields = [*super().get_readonly_fields(request, obj), 'source', 'brand_color']
        if obj and (getattr(obj, 'bulk_recipient', None) or obj.availability_request_id):
            fields += [*BULK_TASK_EDIT_FIELDS, 'scope', 'assigned_to', 'cohort']
            if obj.availability_request_id:
                fields.append('status')
        return fields

    def get_actions(self, request):
        actions = super().get_actions(request)
        if getattr(request, 'registration_kind', None) in {'bulk', 'poll', 'single'}:
            actions.pop('track_future_recipients', None)
        if getattr(request, 'registration_kind', None) == 'poll':
            actions.pop('delete_selected', None)
        if ('track_future_recipients' in actions and getattr(request, 'task_registration_list', False)
                and not getattr(request, 'registration_kind', None)):
            from .task_groups import UNLINKED
            if not hasattr(request, 'has_unlinked_tasks'):
                request.has_unlinked_tasks = Task.objects.filter(UNLINKED).exists()
            if not request.has_unlinked_tasks:
                actions.pop('track_future_recipients', None)
        return actions

    def get_deleted_objects(self, objs, request):
        deleted, counts, permissions, protected = super().get_deleted_objects(objs, request)
        if (request.POST.get('action') == 'delete_selected' and not request.POST.get('post')
                and BulkTaskRecipient.objects.filter(task__in=objs).exists()):
            self.message_user(request, 'Deleting bulk registrations removes progress and excludes recipients until restored.', messages.WARNING)
        if any(obj.availability_request_id for obj in objs):
            protected = [*protected, 'Manage WhenBound registrations on the poll.']
        return deleted, counts, permissions, protected

    def delete_view(self, request, object_id, extra_context=None):
        obj = self.get_object(request, object_id)
        if obj and getattr(obj, 'bulk_recipient', None) and request.method == 'GET':
            self.message_user(request, 'This recipient stays excluded until restored. Completion history for this task will be deleted.', messages.WARNING)
        return super().delete_view(request, object_id, extra_context)

    @transaction.atomic
    def restore_registration(self, request, reference):
        if not (self.has_add_permission(request) and request.user.has_perm('fellows.change_bulktaskassignment')):
            raise PermissionDenied
        from django.shortcuts import get_object_or_404
        from .task_assignments import create_registrations
        assignment = get_object_or_404(BulkTaskAssignment.objects.select_for_update(), pk=reference)
        entry = get_object_or_404(BulkTaskRecipient, assignment=assignment, pk=request.POST['restore'], task=None)
        member = entry.fellow
        team = entry.cohort_id
        targets = active_fellows()
        if assignment.cohort_id:
            targets = targets.filter(cohort_id=assignment.cohort_id)
        if not (targets.filter(cohort_id=team) if team else targets.filter(pk=member.pk)).exists():
            self.message_user(request, 'This recipient is no longer eligible.', messages.ERROR)
        else:
            entry.delete()
            task, = create_registrations([BulkTaskRecipient(assignment=assignment, fellow=member, cohort_id=team)])
            self.log_addition(request, task, 'Restored registration as pending.')
            self.message_user(request, 'Restored as a new pending registration.')
        return redirect(request.get_full_path())

    @admin.display(description='Parent assignment')
    def bulk_assignment_link(self, obj):
        recipient = getattr(obj, 'bulk_recipient', None)
        if recipient:
            url = reverse('admin:fellows_bulktaskassignment_change', args=[recipient.assignment_id])
            return format_html('<a href="{}">Manage bulk assignment #{}</a>', url, recipient.assignment_id)
        if obj and obj.availability_request_id:
            url = reverse('admin:fellows_availabilityrequest_change', args=[obj.availability_request_id])
            return format_html('<a href="{}">Manage WhenBound poll</a>', url)
        return None

    def has_track_future_permission(self, request):
        return self.has_add_permission(request) and self.has_change_permission(request)

    @admin.action(permissions=['track_future'], description='Assign these existing tasks to future recipients')
    def track_future_recipients(self, request, queryset):
        confirmation = 'confirm_future_recipients' in request.POST
        form = AdoptTaskAssignmentForm(request.POST if confirmation else None)
        if confirmation and form.is_valid():
            try:
                assignment = adopt_existing_tasks(queryset, **form.cleaned_data)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                self.message_user(request, 'Future recipients will receive this assignment automatically.', messages.SUCCESS)
                if request.user.has_perm('fellows.view_bulktaskassignment'):
                    return redirect('admin:fellows_bulktaskassignment_change', assignment.pk)
                return redirect('admin:fellows_task_changelist')
        return render(request, 'admin/fellows/task/track_future_recipients.html', {
            **self.admin_site.each_context(request),
            'title': 'Assign to future recipients', 'form': form, 'tasks': queryset.select_related('assigned_to__user', 'cohort'),
        })

    def has_task_drafts_permission(self, request):
        return self.has_view_or_change_permission(request) and request.user.has_perm('fellows.change_fellow')

    def changelist_view(self, request, extra_context=None):
        can_prepare_drafts = self.has_task_drafts_permission(request)
        if request.method == 'POST' and 'prepare_overdue_task_drafts' in request.POST:
            if not can_prepare_drafts:
                raise PermissionDenied
            try:
                tasks = self.get_changelist_instance(request).queryset
            except IncorrectLookupParameters:
                return super().changelist_view(request, extra_context)
            now = timezone.localtime()
            return self.render_task_drafts(request, overdue_tasks(tasks, now=now), now=now, overdue=True)
        grouped = not getattr(request, 'task_registration_list', False) and '_popup' not in request.GET
        context = {'title': 'Task assignments'} if grouped else {}
        filters = request.GET.copy()
        for key in ('p', 'o', 'all', '_facets', '_popup', '_to_field'):
            filters.pop(key, None)
        query = filters.urlencode()
        if grouped and not (set(filters) - {'q'}) and request.user.has_perm('fellows.view_bulktaskassignment'):
            waiting = BulkTaskAssignment.objects.annotate(
                n=Count('recipients__task'), exclusions=Count('recipients'),
            ).filter(n=0)
            if filters.get('q'):
                waiting = waiting.filter(title__icontains=filters['q'])
            empty = list(waiting.order_by('title')[:51])
            context['empty_assignments'] = empty[:50]
            context['more_empty_assignments'] = len(empty) > 50
        response = super().changelist_view(request, {
            **context, **(extra_context or {}), 'can_prepare_task_drafts': can_prepare_drafts,
            'grouped_tasks': grouped, 'list_query': '?' + query if query else '',
        })
        if hasattr(response, 'context_data') and 'cl' in response.context_data:
            cl = response.context_data['cl']
            chips = [str(choice['display']) for spec in cl.filter_specs if spec.used_parameters
                     for choice in spec.choices(cl) if choice['selected']]
            if cl.query:
                chips.append(cl.query)
            response.context_data['filter_chips'] = chips
        return response

    @admin.action(permissions=['task_drafts'], description='Email about selected tasks')
    def prepare_selected_task_drafts(self, request, queryset):
        return self.render_task_drafts(request, incomplete_reminder_tasks(queryset), now=timezone.localtime())

    def render_task_drafts(self, request, queryset, *, now, overdue=False):
        if overdue and not request.POST.get('include_self') and request.GET.get('source__exact') != 'self':
            queryset = queryset.filter(source=Task.Source.UNBOUND)
        drafts, skipped = task_reminder_drafts(queryset, now=now)
        return render(request, 'admin/fellows/task/email_drafts.html', {
            **self.admin_site.each_context(request),
            'title': 'Overdue task email drafts' if overdue else 'Selected task email drafts',
            'drafts': drafts, 'skipped': len(skipped), 'skipped_names': skipped, 'overdue': overdue,
            'back_url': request.get_full_path(),
        })

    def add_view(self, request, form_url='', extra_context=None):
        return redirect('admin:fellows_task_assign')


    def get_urls(self):
        custom_urls = [
            path('registrations/', self.admin_site.admin_view(self.registrations_view), name='fellows_task_all_registrations'),
            path('registrations/<str:kind>/<int:reference>/', self.admin_site.admin_view(self.registrations_view),
                 name='fellows_task_registrations'),
            path(
                "assign/",
                self.admin_site.admin_view(self.assign_task_view),
                name="fellows_task_assign",
            ),
        ]
        return custom_urls + super().get_urls()

    def assign_task_view(self, request):
        if not self.has_add_permission(request):
            return HttpResponseForbidden("You do not have permission to assign tasks.")

        initial, attachment_initial = {}, {}
        copy_id = request.GET.get('copy', '')
        if request.method == 'GET' and copy_id.isdecimal() and self.has_view_or_change_permission(request):
            source = Task.objects.filter(pk=copy_id, source='unbound', availability_request=None).first()
            if source:
                initial = {key: getattr(source, key) for key in ('title', 'description', 'icon')}
                attachment = source.published_attachment
                if attachment and request.user.has_perm('fellows.view_taskattachment'):
                    attachment_initial = {key: getattr(attachment, key) for key in TaskAttachmentForm.Meta.fields}
        form = TaskAssignmentForm(request.POST if request.method == 'POST' else None, initial=initial)
        attachment_form = TaskAttachmentForm(
            form.data if form.is_bound else None, prefix='attachment', empty_permitted=True, initial=attachment_initial,
            use_required_attribute=False,
        )
        if form.is_bound and form.is_valid() and attachment_form.is_valid():
            data = form.cleaned_data
            mode = data["target_mode"]
            details = {field: data[field] for field in (*BULK_TASK_EDIT_FIELDS, 'cohort')}
            with transaction.atomic():
                batch, new = receipt(request.user, 'task', data['submission_id'])
                if new:
                    attachment = attachment_form.save(commit=False) if attachment_form.has_changed() else None
                    if mode in BulkTaskAssignment.Audience.values:
                        assignment, created = publish_bulk_assignment(
                            **details, audience=mode, submission_id=batch.pk, attachment=attachment,
                            assign_to_future=data['enrollment'] != 'current',
                        )
                        kind, parent = 'bulk', assignment
                        if created is None:
                            new = False
                    else:
                        created = Task.assign_task(**details, target_mode=mode, fellow=data['fellow'])
                        kind, parent = 'matching', created[0]
                        if attachment:
                            attachment.task = parent
                            attachment.save()
                    if new:
                        self.log_addition(request, parent, f'Created {len(created)} task registration(s).')
                    batch.records = [kind, parent.pk]
                    batch.save(update_fields=['records'])
                kind, parent_id = batch.records
            notice = f'Created {len(created)} registration(s).' if new else 'Already submitted. No duplicates added.'
            if new and kind == 'bulk' and parent.assign_to_future:
                notice += ' New eligible recipients will receive it automatically.'
            if kind == 'bulk':
                url = reverse('admin:fellows_task_registrations', args=[kind, parent_id])
            else:
                url = reverse('admin:fellows_task_change', args=[parent_id])
            self.message_user(request, format_html('{} <a href="{}">View assignment</a>', notice, url))
            return redirect('admin:fellows_task_changelist')

        context = {
            **self.admin_site.each_context(request),
            "title": "Assign a task",
            "opts": self.model._meta,
            "media": self.media + form.media,
            "attachment_form": attachment_form,
            "resource_preview_options": RESOURCE_PREVIEW_OPTIONS,
            "form": form,
            "recipient_counts": recipient_counts(),
        }
        return render(request, "admin/fellows/task/assignment_form.html", context)


@admin.register(Badge)
class BadgeAdmin(BadgeSetup, admin.ModelAdmin):
    form = BadgeAdminForm
    readonly_fields = ['current_artwork']
    search_fields = ['name', 'description']
    list_filter = ['trigger_type']

    class Media:
        css = {'all': ('badge-art.css',)}

    def get_queryset(self, request):
        query = super().get_queryset(request)
        if getattr(request.resolver_match, 'url_name', '') == 'fellows_badge_changelist':
            return query.defer('icon_png')
        return query

    @admin.display(description='Current artwork')
    def current_artwork(self, badge):
        if not badge:
            return 'Choose artwork or upload an image.'
        if badge.icon_png:
            return format_html('<img width="48" alt="Uploaded badge icon" src="data:image/png;base64,{}">',
                               b64encode(badge.icon_png).decode('ascii'))
        if badge.artwork:
            return format_html('<span class="admin-badge-preview"><span class="badge-art badge-art-{}" '
                               'aria-hidden="true"></span></span> {}', badge.artwork, badge.get_artwork_display())
        return badge.icon_class

    prepopulated_fields = {'slug': ('name',)}
    list_display = ['name', 'trigger_type', 'required_task_count', 'required_phase', 'xp_reward', 'color', 'order']
    ordering = ['order']
    autocomplete_fields = ['related_task', 'related_assignment']
    fieldsets = [
        ('Badge', {'fields': ('name', 'description', 'artwork', 'current_artwork')}),
        ('How it is earned', {'fields': ('trigger_type', 'instructions', 'required_task_count', 'required_phase')}),
        ('Related task or resource', {'fields': ('related_task', 'related_assignment', 'related_url'),
                                      'description': 'Choose the task or bulk assignment for either specific assignment rule. '
                                      'Only new completions count. Automatic completion credits everyone on a shared task. '
                                      'Approval lets you choose the participants. For other rules this is an optional shortcut.'}),
        ('Advanced', {'fields': ('xp_reward', 'order', 'color', 'custom_icon', 'remove_custom_icon',
                                 'icon_class', 'slug'), 'classes': ('collapse',)}),
    ]

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name == 'required_phase':
            return forms.ChoiceField(required=False, choices=[('', 'No phase requirement')] + [(p.name, p.name) for p in Phase.objects.all()])
        return super().formfield_for_dbfield(db_field, request, **kwargs)


@admin.register(AvailabilityRequest)
class AvailabilityRequestAdmin(admin.ModelAdmin):
    form = AvailabilityRequestAdminForm
    list_display = ['title', 'cohort', 'assign_to_all', 'start_date', 'end_date', 'deadline', 'is_active', 'get_response_summary', 'created_at']
    list_filter = [AwaitingResponses, 'is_active', 'assign_to_all', 'cohort']
    list_select_related = ['cohort']
    change_form_template = 'admin/fellows/poll.html'
    search_fields = ['title', 'description']
    readonly_fields = ['created_at']
    fieldsets = (
        ('Poll and recipients', {'fields': (
            'title', 'audience', 'cohort', 'audience_snapshot', 'confirm_retarget', 'description', 'is_active',
        )}),
        ('Possible meeting times', {
            'fields': ('selected_dates', ('start_date', 'end_date'), ('start_hour', 'end_hour'), 'reset_snapshot', 'confirm_response_reset'),
            'description': 'Choose specific dates or an inclusive date range of up to 42 days. Enter hours in Monterrey time. The end hour is exclusive. Use 24 for midnight. Fellows see slots in their selected time zone.',
        }),
        ('Response due date', {
            'fields': ('deadline',),
            'description': 'Leave blank to use the first meeting date. An active poll accepts late responses.',
        }),
    )
    actions = ['sync_tasks']

    class Media:
        js = ('whenbound-dates.js',)

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        # Django's change form wraps this POST in a transaction. Hold the same
        # lock used by the response service across validation and saving.
        if request.method == 'POST' and getattr(request.resolver_match, 'url_name', '') == 'fellows_availabilityrequest_change':
            return queryset.select_for_update()
        return poll_counts(queryset) if getattr(request.resolver_match, 'url_name', '') == 'fellows_availabilityrequest_changelist' else queryset

    def get_changeform_initial_data(self, request):
        if request.GET.get('copy') and self.has_view_or_change_permission(request):
            source = AvailabilityRequest.objects.filter(pk=request.GET['copy']).first() if request.GET['copy'].isdecimal() else None
            if source:
                return {
                    'title': source.title, 'description': source.description, 'start_hour': source.start_hour,
                    'end_hour': source.end_hour, 'is_active': False,
                }
        return {}

    def render_change_form(self, request, context, add=False, change=False, form_url='', obj=None):
        context['recipient_counts'] = recipient_counts()
        if obj:
            saved = AvailabilityRequest.objects.get(pk=obj.pk) if request.method == 'POST' else obj
            context['summary'] = poll_summary(saved)
            context['original'] = saved
        return super().render_change_form(request, context, add, change, form_url, obj)

    def save_model(self, request, obj, form, change):
        if not obj.created_by:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    @admin.action(permissions=['change'], description="Repair linked tasks for selected polls")
    def sync_tasks(self, request, queryset):
        active = list(queryset.filter(is_active=True).values_list('pk', flat=True))
        synced_requests = len(active)
        skipped_inactive = queryset.filter(is_active=False).count()
        AvailabilityRequest.sync_tasks_for_polls(AvailabilityRequest.objects.filter(pk__in=active))

        message = f"UNbound tasks synced for {synced_requests} active request(s)."
        if skipped_inactive:
            message += f" Skipped {skipped_inactive} inactive request(s)."
        self.message_user(request, message)

    @admin.display(description="Responses")
    def get_response_summary(self, obj):
        return f"{obj.response_total}/{obj.target_total} responded"



@admin.register(MeetingAvailability)
class MeetingAvailabilityAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return request.user.is_superuser

    list_display = ['fellow', 'availability_request', 'date', 'day_of_week', 'hour', 'is_available']
    list_filter = ['is_available', 'availability_request', 'date', 'day_of_week']

@admin.register(ReminderDelivery)
class ReminderDeliveryAdmin(admin.ModelAdmin):
    list_display = ['email', 'state', 'processed_at', 'batch']
    list_filter = ['state']
    search_fields = ['email']
    readonly_fields = ['batch', 'fellow', 'email', 'body', 'state', 'processed_at']
    def has_add_permission(self, request):
        return False
    def has_delete_permission(self, request, obj=None):
        return False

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

from .badges_engine import evaluate_and_sync_badges
from .forms import (
    AvailabilityRequestAdminForm, BadgeAdminForm, InviteBatchForm, SharedDriveResourceForm, TaskAttachmentForm,
    TaskIconField,
)
from .models import (
    Chapter, Cohort, CohortDriveLink, ConfirmedMeeting, SharedDriveResource, SDG, Fellow, Task, MeetingAvailability, Badge, FellowBadge,
    InviteCode, AvailabilityRequest, Phase, ReminderBatch, ReminderDelivery, BulkTaskAssignment, TaskAttachment,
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


@admin.register(Chapter)
class ChapterAdmin(admin.ModelAdmin):
    list_display = ['name', 'country', 'country_code', 'timezone', 'founded_year']
    search_fields = ['name', 'country']


@admin.register(SDG)
class SDGAdmin(admin.ModelAdmin):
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
    model = CohortDriveLink
    fields = [
        'title', 'url', 'description', ('resource_type_override', 'resource_icon_override'),
        'resource_preview', ('is_published', 'pinned_by'),
    ]
    readonly_fields = ['resource_preview', 'pinned_by']
    extra = 0

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('pinned_by__user')


@admin.register(Cohort)
class CohortAdmin(admin.ModelAdmin):
    inlines = [CohortDriveLinkInline]
    list_display = ['name', 'project_name', 'phase', 'start_date', 'end_date', 'is_active']
    list_select_related = ['phase']
    fieldsets = [('Cohort', {'fields': ('name', 'is_active', ('start_date', 'end_date'))}), ('Project and progress', {'fields': ('project_name', 'project_description', 'phase', 'selected_sdgs')})]
    list_filter = ['is_active', 'phase']
    search_fields = ['name', 'project_name', 'project_description']
    filter_horizontal = ['selected_sdgs']

    def get_deleted_objects(self, objs, request):
        deleted, counts, permissions, protected = super().get_deleted_objects(objs, request)
        polls = AvailabilityRequest.objects.filter(cohort__in=objs, assign_to_all=False)
        if polls.exists():
            protected = [*protected, 'Reassign the targeted WhenBound polls before deleting their cohort. You can mark the cohort inactive to archive it.']
        return deleted, counts, permissions, protected


@admin.register(SharedDriveResource)
class SharedDriveResourceAdmin(ResourceAppearanceAdmin, admin.ModelAdmin):
    form = SharedDriveResourceForm
    readonly_fields = ['resource_preview']
    list_display = ['title', 'audience', 'is_published']
    list_filter = ['audience', 'is_published', 'cohorts']
    filter_horizontal = ['cohorts']
    search_fields = ['title', 'description', 'url']
    fieldsets = [
        ('Resource', {'fields': ('title', 'url', 'description')}),
        ('Appearance', {'fields': (('resource_type_override', 'resource_icon_override'), 'resource_preview')}),
        ('Audience and publication', {'fields': ('audience', 'cohorts', 'is_published')}),
    ]


@admin.register(ConfirmedMeeting)
class ConfirmedMeetingAdmin(admin.ModelAdmin):
    list_display = ['title', 'cohort', 'starts_at', 'ends_at', 'is_published']
    list_filter = ['cohort', 'is_published']
    list_select_related = ['cohort']
    search_fields = ['title']


@admin.register(InviteCode)
class InviteCodeAdmin(admin.ModelAdmin):
    list_display = ['code', 'is_active', 'times_used', 'max_uses', 'cohort', 'role', 'expires_at', 'created_at']
    list_filter = ['is_active', 'cohort', 'role']
    search_fields = ['code']
    readonly_fields = ['times_used', 'created_at']

    def get_urls(self):
        return [
            path('generate/', self.admin_site.admin_view(self.generate_invites), name='fellows_invitecode_generate'),
        ] + super().get_urls()

    def generate_invites(self, request):
        if not self.has_add_permission(request):
            return HttpResponseForbidden('You do not have permission to generate invitations.')
        form = InviteBatchForm(request.POST if request.method == 'POST' else None)
        if request.method == 'POST' and form.is_valid():
            count = form.cleaned_data['count']
            created = InviteCode.objects.bulk_create([
                InviteCode(created_by=request.user, cohort=form.cleaned_data['cohort'], max_uses=1)
                for _ in range(count)
            ])
            label = 'invitation' if count == 1 else 'invitations'
            codes = ', '.join(invite.code for invite in created)
            self.message_user(request, f'Created {count} single-use {label}. {codes}', messages.SUCCESS)
            return redirect('admin:fellows_invitecode_changelist')
        return render(request, 'admin/fellows/invitecode/generate.html', {
            **self.admin_site.each_context(request), 'title': 'Generate invitations', 'form': form,
        })


class FellowBadgeInline(admin.TabularInline):
    model = FellowBadge
    extra = 0


class TaskAssignmentForm(forms.Form):
    submission_id = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4, required=False)
    TARGET_CHOICES = [
        ("fellow", "One fellow"),
        ("cohort_team", "One cohort — shared team assignment"),
        *BulkTaskAssignment.Audience.choices,
    ]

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
        self.fields["fellow"].queryset = Fellow.objects.filter(
            role=Fellow.Role.FELLOW,
            user__is_active=True,
        ).select_related("user", "cohort")
        self.fields["cohort"].queryset = Cohort.objects.all()

    def clean(self):
        cleaned = super().clean()
        mode = cleaned.get("target_mode")
        fellow = cleaned.get("fellow")
        cohort = cleaned.get("cohort")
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
        queryset=Cohort.objects.all(), required=False, help_text='Choose the original cohort for a one-cohort assignment.',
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
class FellowAdmin(admin.ModelAdmin):
    list_display = ['__str__', 'role', 'chapter', 'cohort', 'get_current_phase', 'xp_points']
    list_filter = ['role', 'chapter', 'cohort']
    search_fields = ['user__first_name', 'user__last_name', 'user__email']
    inlines = [FellowBadgeInline]
    autocomplete_fields = ['user', 'chapter', 'cohort']
    list_select_related = ['user', 'chapter', 'cohort__phase']
    readonly_fields = ['xp_points', 'get_current_phase']
    fieldsets = [
        ('Fellow', {'fields': ('user', 'role', 'chapter', 'cohort')}),
        ('Progress', {'fields': ('get_current_phase', 'xp_points')}),
        ('Preferences', {'fields': ('accent_palette', 'meeting_timezone'), 'classes': ('collapse',)}),
    ]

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
        for fellow in Fellow.objects.filter(role=Fellow.Role.FELLOW, user__is_active=True).select_related('user', 'cohort'):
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
        if values.get('scope') == Task.Scope.TEAM and not values.get('cohort'):
            self.add_error('cohort', 'Choose the cohort that shares this task.')
        if values.get('scope') == Task.Scope.PERSONAL and not values.get('assigned_to'):
            self.add_error('assigned_to', 'Choose the fellow responsible for this task.')
        return values


class OverdueTaskFilter(admin.SimpleListFilter):
    title = 'Deadline'
    parameter_name = 'deadline'

    def lookups(self, request, model_admin):
        return [('overdue', 'Overdue and incomplete')]

    def queryset(self, request, queryset):
        if self.value() == 'overdue':
            return overdue_tasks(queryset)
        return queryset


def overdue_tasks(queryset, *, now=None):
    now = now or timezone.localtime()
    return incomplete_reminder_tasks(queryset).filter(
        Q(due_date__lt=now.date()) | Q(due_date=now.date(), due_time__lte=now.time()),
    )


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
        return queryset.annotate(task_count=Count('recipients__task'))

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
    list_display = ['title', 'registered_to', 'cohort', 'scope', 'status', 'source', 'due_date', 'due_time', 'created_at']
    list_filter = [OverdueTaskFilter, 'status', 'scope', 'source', 'cohort']
    search_fields = ['title', 'description', 'assigned_to__user__email', 'assigned_to__user__first_name', 'assigned_to__user__last_name']
    list_select_related = ['assigned_to__user', 'cohort']
    readonly_fields = ['bulk_assignment_link']
    fieldsets = [('Assignment', {'fields': ('title', 'description', 'source', 'status', ('due_date', 'due_time'))}), ('Who completes it', {'fields': ('scope', 'assigned_to', 'cohort', 'bulk_assignment_link')}), ('Appearance', {'fields': ('icon', 'color'), 'classes': ('collapse',)})]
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
        context = {'title': 'All task registrations'}
        if kind:
            if kind not in {'bulk', 'poll', 'matching', 'single'}:
                raise Http404
            label, request.task_registration_filter = registration_group(kind, reference)
            context.update(title=f'{label} — registrations', group_kind=kind, group_reference=reference)
        response = self.changelist_view(request, context)
        # The representative row in an older group can itself be among the deleted registrations.
        if (kind in {'matching', 'single'} and request.POST.get('action') == 'delete_selected'
                and request.POST.get('post') and response.status_code == 302):
            return redirect('admin:fellows_task_changelist')
        return response

    def get_inlines(self, request, obj=None):
        return [] if getattr(obj, 'bulk_recipient', None) else super().get_inlines(request, obj)

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if getattr(obj, 'bulk_recipient', None):
            return [*fields, *BULK_TASK_EDIT_FIELDS, 'scope', 'assigned_to', 'cohort', 'source']
        if obj and obj.availability_request_id:
            return [*fields, *BULK_TASK_EDIT_FIELDS]
        return fields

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
            'title': 'Assign to future recipients', 'form': form, 'tasks': queryset,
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
        return super().changelist_view(request, {
            **context, **(extra_context or {}), 'can_prepare_task_drafts': can_prepare_drafts,
            'grouped_tasks': grouped,
        })

    @admin.action(permissions=['task_drafts'], description='Email about selected tasks')
    def prepare_selected_task_drafts(self, request, queryset):
        return self.render_task_drafts(request, incomplete_reminder_tasks(queryset), now=timezone.localtime())

    def render_task_drafts(self, request, queryset, *, now, overdue=False):
        drafts, skipped = task_reminder_drafts(queryset, now=now)
        return render(request, 'admin/fellows/task/email_drafts.html', {
            **self.admin_site.each_context(request),
            'title': 'Overdue task email drafts' if overdue else 'Selected task email drafts',
            'drafts': drafts, 'skipped': skipped, 'overdue': overdue,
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

        form = TaskAssignmentForm(request.POST if request.method == 'POST' else None)
        attachment_form = TaskAttachmentForm(
            form.data if form.is_bound else None, prefix='attachment', empty_permitted=True,
            use_required_attribute=False,
        )
        if form.is_bound and form.is_valid() and attachment_form.is_valid():
            data = form.cleaned_data
            mode = data["target_mode"]
            details = {field: data[field] for field in (*BULK_TASK_EDIT_FIELDS, 'cohort')}
            with transaction.atomic():
                assignment = None
                attachment = attachment_form.save(commit=False) if attachment_form.has_changed() else None
                if mode in BulkTaskAssignment.Audience.values:
                    assignment, created = publish_bulk_assignment(
                        **details, audience=mode, submission_id=data['submission_id'], attachment=attachment,
                    )
                else:
                    created = Task.assign_task(**details, target_mode=mode, fellow=data["fellow"])
                    if attachment and created:
                        attachment.task = created[0]
                        attachment.save()
            if assignment and created is None:
                self.message_user(request, 'This form was already submitted. Open a new form to create another assignment.')
                return redirect('admin:fellows_task_changelist')
            if assignment or created:
                future = ' New eligible recipients will receive it automatically.' if assignment else ''
                self.message_user(
                    request,
                    f"Created {len(created)} UNbound task record(s).{future}",
                    level=messages.SUCCESS,
                )
                return redirect("admin:fellows_task_changelist")
            form.add_error(None, "No tasks were created for this target.")

        recipient_count_by_cohort = dict(
            Fellow.objects.filter(role=Fellow.Role.FELLOW, user__is_active=True).order_by()
            .values_list('cohort_id').annotate(total=Count('pk'))
        )
        context = {
            **self.admin_site.each_context(request),
            "title": "Assign a task",
            "opts": self.model._meta,
            "media": self.media + form.media,
            "attachment_form": attachment_form,
            "resource_preview_options": RESOURCE_PREVIEW_OPTIONS,
            "form": form,
            "recipient_counts": {
                "cohorts": recipient_count_by_cohort,
                "total": sum(recipient_count_by_cohort.values()),
                "unassigned": recipient_count_by_cohort.get(None, 0),
            },
        }
        return render(request, "admin/fellows/task/assignment_form.html", context)


@admin.register(Badge)
class BadgeAdmin(admin.ModelAdmin):
    form = BadgeAdminForm
    readonly_fields = ['current_artwork']

    class Media:
        css = {'all': ('badge-art.css',)}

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
        ('Badge', {'fields': ('name', 'slug', 'description', 'current_artwork', 'artwork', 'custom_icon',
                              'remove_custom_icon', 'icon_class', 'color', 'order')}),
        ('Related task or resource', {'fields': ('related_task', 'related_assignment', 'related_url')}),
        ('How it is earned', {'fields': ('trigger_type', 'required_task_count', 'required_phase', 'xp_reward')}),
    ]

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name == 'required_phase':
            return forms.ChoiceField(required=False, choices=[('', 'No phase requirement')] + [(p.name, p.name) for p in Phase.objects.all()])
        return super().formfield_for_dbfield(db_field, request, **kwargs)


@admin.register(AvailabilityRequest)
class AvailabilityRequestAdmin(admin.ModelAdmin):
    form = AvailabilityRequestAdminForm
    list_display = ['title', 'cohort', 'assign_to_all', 'start_date', 'end_date', 'deadline', 'is_active', 'get_response_summary', 'created_at']
    list_filter = ['is_active', 'assign_to_all', 'cohort']
    search_fields = ['title', 'description']
    readonly_fields = ['created_at', 'get_response_details']
    fieldsets = (
        ('Request Details', {
            'fields': ('title', 'description', 'is_active')
        }),
        ('Possible meeting times', {
            'fields': ('selected_dates', ('start_date', 'end_date'), ('start_hour', 'end_hour'), 'reset_snapshot', 'confirm_response_reset'),
            'description': 'Choose specific dates or an inclusive date range of up to 42 days. Enter hours in Monterrey time. The end hour is exclusive. Use 24 for midnight. Fellows see slots in their selected time zone.',
        }),
        ('Response due date', {
            'fields': ('deadline',),
            'description': 'This date appears on the fellow’s WhenBound task. An active poll can still accept late responses.',
        }),
        ('Assignment Target', {
            'fields': ('cohort', 'assign_to_all'),
            'description': 'Choose a specific Cohort or check "Assign to all" to send to all fellows.'
        }),
        ('Response Tracking', {
            'fields': ('get_response_details', 'created_at')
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
        return queryset

    def save_model(self, request, obj, form, change):
        if not obj.created_by:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    @admin.action(permissions=['change'], description="Repair linked tasks for selected polls")
    def sync_tasks(self, request, queryset):
        synced_requests = 0
        skipped_inactive = 0
        for req_obj in queryset:
            if req_obj.is_active:
                req_obj.create_tasks_for_fellows()
                synced_requests += 1
            else:
                skipped_inactive += 1

        message = f"UNbound tasks synced for {synced_requests} active request(s)."
        if skipped_inactive:
            message += f" Skipped {skipped_inactive} inactive request(s)."
        self.message_user(request, message)

    @admin.display(description="Responses")
    def get_response_summary(self, obj):
        target_fellows = obj.target_fellows()
        total_fellows = target_fellows.count()
        responded = target_fellows.filter(
            availability_submissions__availability_request=obj,
        ).distinct().count()
        return f"{responded}/{total_fellows} responded"

    @admin.display(description="Fellow Response Breakdown")
    def get_response_details(self, obj):
        if not obj.pk:
            return "Save request first to track responses."
        target_fellows = obj.target_fellows()

        responded_ids = set(obj.submissions.values_list('fellow_id', flat=True))

        responded_names = [f.user.get_full_name() or f.user.email for f in target_fellows if f.id in responded_ids]
        pending_names = [f.user.get_full_name() or f.user.email for f in target_fellows if f.id not in responded_ids]

        summary = f"Total Target Fellows: {target_fellows.count()}\n"
        summary += f"✓ Responded ({len(responded_names)}):\n  " + (", ".join(responded_names) if responded_names else "None yet") + "\n\n"
        summary += f"⏳ Pending ({len(pending_names)}):\n  " + (", ".join(pending_names) if pending_names else "None! All responded")
        return summary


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

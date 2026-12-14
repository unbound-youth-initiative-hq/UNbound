"""Staff-only review, attendance and opt-in badge setup."""
from django import forms
from django.contrib import admin, messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html

from .milestones import SUGGESTED_RULES, Rule, State, award, decide, eligible_people
from .models import Badge, BadgeReview, ConfirmedMeeting, Fellow, MeetingAttendance
from .task_assignments import active_fellows


def staff_page(model_admin, request, page, title, **context):
    return render(request, f'admin/fellows/{page}.html', {
        **model_admin.admin_site.each_context(request),
        'opts': model_admin.model._meta, 'title': title, **context,
    })


def can_award(user):
    return user.has_perms([
        'fellows.view_badge', 'fellows.change_fellow', 'fellows.add_fellowbadge', 'fellows.change_fellowbadge',
    ])


class BadgeSetup:
    actions = ['suggested_rules']

    @admin.action(permissions=['change'], description='Preview suggested fellowship rules')
    @transaction.atomic
    def suggested_rules(self, request, queryset):
        if not self.has_change_permission(request):
            raise PermissionDenied
        badges = queryset.filter(trigger_type=Rule.MANUAL, slug__in=SUGGESTED_RULES).order_by('pk').select_for_update()
        plan = [(badge, *SUGGESTED_RULES[badge.slug]) for badge in badges]
        if not plan:
            self.message_user(request, 'No selected manual awards have a suggested rule.', messages.INFO)
            return
        state = [request.user.pk, [[b.pk, b.name, rule, b.instructions or hint] for b, rule, hint in plan]]
        if 'apply' in request.POST:
            try:
                original = signing.loads(request.POST.get('snapshot', ''), salt='badge-setup', max_age=1800)
            except signing.BadSignature:
                original = None
            if original != state:
                self.message_user(request, 'The selection changed or the preview expired. Preview the rules again.',
                                  messages.WARNING)
                return
            for badge, rule, hint in plan:
                badge.trigger_type = rule
                badge.instructions = badge.instructions or hint
                badge.save(update_fields=['trigger_type', 'instructions'])
                self.log_change(request, badge, f'Applied {rule.label}.')
            self.message_user(request, f'Updated {len(plan)} badge rule(s).')
            return
        return staff_page(self, request, 'badge_setup', 'Review fellowship rules', plan=plan,
                          snapshot=signing.dumps(state, salt='badge-setup', compress=True))


class MeetingRoster:
    def get_urls(self):
        return [
            path('<int:pk>/attendance/', self.admin_site.admin_view(self.take_attendance),
                 name='fellows_confirmedmeeting_attendance'),
        ] + super().get_urls()

    def get_list_display(self, request):
        columns = super().get_list_display(request)
        if self.can_record(request):
            return [*columns, 'attendance_link']
        return columns

    def can_record(self, request):
        return self.has_change_permission(request) and can_award(request.user) and request.user.has_perms([
            'fellows.add_meetingattendance', 'fellows.change_meetingattendance', 'fellows.view_meetingattendance',
        ])

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            recorded=Count('attendance'), attended=Count('attendance', filter=Q(attendance__present=True)),
        )

    @admin.display(description='Attendance')
    def attendance_link(self, obj):
        if not obj.is_published and not obj.recorded:
            return 'Unpublished'
        if obj.starts_at > timezone.now():
            return 'Upcoming'
        label = f'{obj.attended} of {obj.recorded} present' if obj.recorded else 'Take attendance'
        return format_html('<a href="{}">{}</a>', reverse('admin:fellows_confirmedmeeting_attendance',
                                                          args=[obj.pk]), label)

    @transaction.atomic
    def take_attendance(self, request, pk):
        if request.method not in ('GET', 'POST'):
            return HttpResponseNotAllowed(['GET', 'POST'])
        if not self.can_record(request):
            raise PermissionDenied
        saving = request.method == 'POST'
        meetings = ConfirmedMeeting.objects.select_for_update() if saving else ConfirmedMeeting.objects
        meeting = get_object_or_404(meetings, pk=pk)
        if meeting.starts_at > timezone.now() or not self.has_change_permission(request, meeting):
            raise PermissionDenied
        previous = {a.fellow_id: a for a in meeting.attendance.all()}
        if not meeting.is_published and not previous:
            raise PermissionDenied
        # Freeze the original roll so late enrollment doesn't add historical absences.
        roster = Fellow.objects.filter(pk__in=previous) if previous else active_fellows().filter(cohort=meeting.cohort)
        if saving:
            roster = roster.select_for_update(of=('self',))
        people = list(roster.select_related('user').order_by('pk'))
        state = [request.user.pk, pk, meeting.updated_at.isoformat(), [person.pk for person in people],
                 sorted([a.fellow_id, a.present, a.recorded_at.isoformat()] for a in previous.values())]
        error = ''
        if saving:
            try:
                original = signing.loads(request.POST.get('snapshot', ''), salt='attendance', max_age=7200)
            except signing.BadSignature:
                original = None
            selected = set(request.POST.getlist('present'))
            if original != state or not people or not selected <= {str(p.pk) for p in people}:
                error = 'The roster changed or the form expired. Check the current list and try again.'
            elif not selected and 'confirm_empty' not in request.POST:
                error = 'Confirm that nobody attended before saving an empty roll.'
            else:
                rows = [MeetingAttendance(meeting=meeting, fellow=p, present=str(p.pk) in selected,
                                          recorded_by=request.user) for p in people]
                MeetingAttendance.objects.bulk_create(
                    rows, update_conflicts=True, unique_fields=['meeting', 'fellow'],
                    update_fields=['present', 'recorded_by', 'recorded_at'],
                )
                present = [p for p in people if str(p.pk) in selected]
                count = sum(len(award(badge, present)) for badge in Badge.objects.filter(
                    trigger_type=Rule.ATTENDANCE,
                ).defer('icon_png'))
                summary = f'{len(present)} of {len(people)} present. {count} new award{"s" if count != 1 else ""}.'
                self.log_change(request, meeting, summary)
                self.message_user(request, summary)
                return redirect('admin:fellows_confirmedmeeting_changelist')
        return staff_page(self, request, 'attendance', 'Meeting attendance', meeting=meeting, people=people,
                          present=[p for p, row in previous.items() if row.present], error=error,
                          snapshot=signing.dumps(state, salt='attendance', compress=True))


class DecisionForm(forms.Form):
    decision = forms.ChoiceField(choices=[('approve', 'Approve'), ('return', 'Request changes'), ('close', 'Close')])
    recipients = forms.MultipleChoiceField(required=False, widget=forms.CheckboxSelectMultiple)
    feedback = forms.CharField(required=False, max_length=500, widget=forms.Textarea(attrs={'rows': 3}),
                               label='Feedback for fellows')


@admin.register(BadgeReview)
class BadgeReviewAdmin(admin.ModelAdmin):
    list_display = ['badge', 'participants', 'status', 'kind', 'created_at']
    list_filter = ['status', 'badge']
    search_fields = ['badge__name', 'candidates__user__first_name', 'candidates__user__last_name', 'task__title']
    actions = None

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return request.user.has_perms(['fellows.view_badgereview', 'fellows.view_fellow', 'fellows.view_badge'])

    def has_change_permission(self, request, obj=None):
        return self.has_view_permission(request) and can_award(request.user) and super().has_change_permission(request, obj)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            'badge', 'submitted_by__user', 'task', 'reviewer',
        ).defer('badge__icon_png').prefetch_related('candidates__user', 'recipients__user')

    @admin.display(description='Fellows')
    def participants(self, obj):
        people = list(obj.candidates.all())
        return str(people[0]) if len(people) == 1 else f'{len(people)} participants'

    def change_view(self, request, object_id, form_url='', extra_context=None):
        if not self.has_view_permission(request):
            raise PermissionDenied
        if not object_id.isdecimal():
            raise Http404
        review = get_object_or_404(self.get_queryset(request), pk=object_id)
        editable = review.status == State.PENDING and self.has_change_permission(request, review)
        people = list(eligible_people(review)) if editable else []
        form = DecisionForm(request.POST if request.method == 'POST' else None,
                            initial={'recipients': [p.pk for p in people]})
        form.fields['recipients'].choices = [(str(p.pk), str(p)) for p in people]
        if request.method == 'POST':
            if not editable:
                raise PermissionDenied
            if form.is_valid():
                data = form.cleaned_data
                try:
                    with transaction.atomic():
                        result = decide(review.pk, request.user, data['decision'],
                                        [int(pk) for pk in data['recipients']], data['feedback'])
                        self.log_change(request, result, result.get_status_display())
                except ValidationError as exc:
                    form.add_error(None, exc)
                else:
                    self.message_user(request, f'{result.badge} · {result.get_status_display()}')
                    return redirect(reverse('admin:fellows_badgereview_changelist') + '?status__exact=pending')
        return staff_page(self, request, 'badge_review', 'Review milestone', review=review, form=form,
                          editable=editable, people=people)

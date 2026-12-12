"""Reusable coordinator list filters, batch previews and record actions."""
from django.contrib import admin, messages
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import redirect, render
from django.utils import timezone

from .badges_engine import evaluate_and_sync_badges
from .coordinator import task_cohort
from .forms import RosterActionForm
from .models import Cohort, Fellow, FellowBadge, InviteCode, SharedDriveResource


class InvitationState(admin.SimpleListFilter):
    title = 'status'
    parameter_name = 'state'

    def lookups(self, request, model_admin):
        return [('available', 'Available'), ('used', 'Used up'), ('expired', 'Expired'), ('disabled', 'Disabled')]

    def queryset(self, request, queryset):
        usable = Q(is_active=True, times_used__lt=F('max_uses')) & (Q(cohort=None) | Q(cohort__is_active=True))
        if self.value() == 'available':
            return queryset.filter(pk__in=InviteCode.available())
        if self.value() == 'used':
            return queryset.filter(times_used__gte=F('max_uses'))
        if self.value() == 'expired':
            return queryset.filter(usable, expires_at__lte=timezone.now())
        if self.value() == 'disabled':
            return queryset.filter(times_used__lt=F('max_uses')).exclude(usable)
        return queryset


class AwaitingResponses(admin.SimpleListFilter):
    title = 'responses'
    parameter_name = 'responses'

    def lookups(self, request, model_admin):
        return [('waiting', 'Waiting for responses')]

    def queryset(self, request, queryset):
        if self.value() == 'waiting':
            return queryset.filter(is_active=True, target_total__gt=F('response_total'))
        return queryset


class CurrentCohort(admin.SimpleListFilter):
    title = 'current cohort'
    parameter_name = 'cohort__id__exact'

    def lookups(self, request, model_admin):
        return [('unassigned', 'Unassigned'), *((c.pk, str(c)) for c in Cohort.objects.all())]

    def queryset(self, request, queryset):
        value = self.value()
        if value == 'unassigned':
            return queryset.filter(scope='personal', assigned_to__cohort=None)
        if value:
            return queryset.filter(task_cohort(int(value))) if value.isdecimal() else queryset.none()
        return queryset


class AssignedDirectly(admin.RelatedFieldListFilter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.title = 'assigned directly'


class VisibleToCohort(admin.SimpleListFilter):
    title = 'visible to cohort'
    parameter_name = 'visible_to'

    def lookups(self, request, model_admin):
        return [(c.pk, str(c)) for c in Cohort.objects.filter(is_active=True)]

    def queryset(self, request, queryset):
        if self.value():
            if not self.value().isdecimal() or not Cohort.objects.filter(pk=self.value(), is_active=True).exists():
                return queryset.none()
            return queryset.filter(pk__in=SharedDriveResource.visible_in(self.value()))
        return queryset


class PublicationActions:
    @admin.action(permissions=['change'], description='Unpublish selected items')
    def unpublish(self, request, queryset):
        with transaction.atomic():
            items = list(queryset.filter(is_published=True))
            self.model.objects.filter(pk__in=[item.pk for item in items]).update(is_published=False)
            for item in items:
                self.log_change(request, item, 'Unpublished.')
        self.message_user(request, f'Unpublished {len(items)} item(s).')


class RosterActions:
    def has_award_permission(self, request):
        return self.has_change_permission(request) and all(request.user.has_perm('fellows.' + code) for code in (
            'view_badge', 'add_fellowbadge', 'change_fellowbadge',
        ))

    def has_transfer_permission(self, request):
        return self.has_change_permission(request) and request.user.has_perm('fellows.view_cohort')

    @admin.action(permissions=['transfer'], description='Assign selected to cohort')
    def assign_cohort(self, request, queryset):
        return self.review_roster(request, queryset, award=False)

    @admin.action(permissions=['award'], description='Award badges')
    def award_badges(self, request, queryset):
        return self.review_roster(request, queryset, award=True)

    @transaction.atomic
    def review_roster(self, request, queryset, *, award):
        if not (self.has_award_permission(request) if award else self.has_transfer_permission(request)):
            raise PermissionDenied
        action = 'award_badges' if award else 'assign_cohort'
        form = RosterActionForm(request.POST if 'review' in request.POST or 'apply' in request.POST else None, award=award)
        # Re-fetch under lock only on confirmation. Keep SELECT DISTINCT away from FOR UPDATE.
        rows = Fellow.objects.filter(pk__in=queryset.values('pk')).select_related('user', 'cohort').order_by('pk')
        if 'apply' in request.POST:
            rows = rows.select_for_update(of=('self',))
        people = list(rows)
        selected = None
        snapshot = ''
        if form.is_valid():
            selected = list(form.cleaned_data['badges']) if award else [form.cleaned_data['cohort']]
            state = [request.user.pk, action, [[f.pk, f.cohort_id] for f in people], [obj.pk for obj in selected]]
            snapshot = signing.dumps(state, salt='roster-review', compress=True)
            if 'apply' in request.POST:
                try:
                    original = signing.loads(request.POST.get('snapshot', ''), salt='roster-review', max_age=1800)
                except signing.BadSignature:
                    original = None
                if original != state:
                    form.add_error(None, 'Selection changed or preview expired. Review the updated list.')
                else:
                    changed = 0
                    for fellow in people:
                        if award:
                            for badge in selected:
                                record, _ = FellowBadge.objects.get_or_create(fellow=fellow, badge=badge)
                                if not record.earned:
                                    record.earned = True
                                    record.save()
                                    self.log_change(request, fellow, f'Awarded {badge}.')
                                    changed += 1
                        elif fellow.cohort_id != selected[0].pk:
                            self.log_change(request, fellow, f'Moved from {fellow.cohort or "unassigned"} to {selected[0]}.')
                            fellow.cohort = selected[0]
                            fellow.save(update_fields=['cohort'])
                            changed += 1
                        evaluate_and_sync_badges(fellow)
                    self.message_user(request, f'{changed} new award(s).' if award else f'Moved {changed} fellow(s).', messages.SUCCESS)
                    return redirect(request.get_full_path())
        return render(request, 'admin/fellows/roster_review.html', {
            **self.admin_site.each_context(request), 'title': 'Award badges' if award else 'Assign selected to cohort',
            'people': people, 'form': form, 'selected': selected, 'snapshot': snapshot, 'action': action,
            'checkbox': ACTION_CHECKBOX_NAME, 'award': award,
        })

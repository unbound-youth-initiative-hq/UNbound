"""Shared coordinator queries and submission receipts."""
from uuid import uuid4

from django.core.exceptions import PermissionDenied
from django.db.models import Case, Count, Exists, F, IntegerField, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import AvailabilitySubmission, CoordinatorSubmission, Fellow, Task
from .task_assignments import active_fellows


def receipt(user, kind, token):
    # Called inside the transaction that creates the records. A concurrent replay
    # waits for the first transaction and sees the result IDs it committed.
    entry, new = CoordinatorSubmission.objects.get_or_create(
        pk=token or uuid4(), defaults={'creator': user, 'kind': kind},
    )
    if entry.creator_id != user.pk or entry.kind != kind:
        raise PermissionDenied
    return entry, new


def recipient_counts():
    counts = dict(active_fellows().order_by().values_list('cohort_id').annotate(n=Count('pk')))
    return {'cohorts': counts, 'total': sum(counts.values()), 'unassigned': counts.get(None, 0)}


def count_subquery(query):
    grouped = query.order_by().annotate(bucket=Value(1)).values('bucket').annotate(n=Count('pk'))
    return Coalesce(Subquery(grouped.values('n'), output_field=IntegerField()), 0)


def poll_counts(query):
    fellows = active_fellows()
    responses = AvailabilitySubmission.objects.filter(
        availability_request_id=OuterRef('pk'), fellow__in=fellows,
    )
    everyone = Q(assign_to_all=True) | Q(cohort__isnull=True)
    return query.annotate(
        target_total=Case(
            When(everyone, then=count_subquery(fellows)),
            default=count_subquery(fellows.filter(cohort_id=OuterRef('cohort_id'))),
        ),
        response_total=Case(
            When(everyone, then=count_subquery(responses)),
            default=count_subquery(responses.filter(fellow__cohort_id=OuterRef('cohort_id'))),
        ),
    )


def current_registrations(query):
    """Retain old poll responses in history, never as another current target."""
    return query.filter(
        Q(availability_request__isnull=True) |
        (Q(availability_request__is_active=True, assigned_to__in=active_fellows()) &
         (Q(availability_request__assign_to_all=True) | Q(availability_request__cohort_id__isnull=True)
          | Q(availability_request__cohort_id=F('assigned_to__cohort_id'))))
    )


def incomplete_tasks(query):
    submitted = AvailabilitySubmission.objects.filter(
        availability_request_id=OuterRef('availability_request_id'), fellow_id=OuterRef('assigned_to_id'),
    )
    return current_registrations(query).filter(
        Q(availability_request__isnull=True, status__in=[Task.Status.PENDING, Task.Status.IN_PROGRESS])
        | (Q(availability_request__isnull=False) & ~Exists(submitted))
    )


def overdue_tasks(query, *, now=None):
    now = now or timezone.localtime()
    return incomplete_tasks(query).filter(
        Q(due_date__lt=now.date()) | Q(due_date=now.date(), due_time__lte=now.time()),
    )


def task_cohort(cohort):
    return Q(scope='personal', assigned_to__cohort=cohort) | Q(scope='team', cohort=cohort)


def member_name(fellow):
    return fellow.user.get_full_name() or fellow.user.username


def poll_summary(poll):
    members = list(poll.target_fellows())
    submitted = set(poll.submissions.values_list('fellow_id', flat=True))
    audience = {f.pk for f in members}
    current = audience & submitted
    slots = poll.availability_slots.filter(fellow_id__in=current, is_available=True).values(
        'date', 'hour',
    ).annotate(total=Count('fellow_id', distinct=True)).order_by('-total', 'date', 'hour')[:3]
    return {
        'count': len(members),
        'responded': [member_name(f) for f in members if f.pk in submitted],
        'pending': [member_name(f) for f in members if f.pk not in submitted],
        'historical': [member_name(f) for f in Fellow.objects.filter(pk__in=submitted - audience).select_related('user')],
        'slots': slots,
    }

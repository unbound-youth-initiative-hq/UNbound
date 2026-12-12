from django.contrib.admin.views.main import ChangeList
from django.db.models import Case, Count, F, Max, Min, Q, Value, When
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404

from .models import AvailabilityRequest, BulkTaskAssignment, Task


# Older coordinator tasks have no publication ID. Match these fields for display only.
UNLINKED = Q(source=Task.Source.UNBOUND, availability_request__isnull=True, bulk_recipient__isnull=True)
MATCH_FIELDS = ('title', 'description', 'scope', 'due_date')


def assignment_groups(tasks):
    groups = tasks.order_by().values(
        kind=Case(
            When(bulk_recipient__isnull=False, then=Value('bulk')),
            When(availability_request__isnull=False, then=Value('poll')),
            When(UNLINKED, then=Value('matching')), default=Value('single'),
        ),
        parent_id=Case(
            When(bulk_recipient__isnull=False, then=F('bulk_recipient__assignment_id')),
            When(availability_request__isnull=False, then=F('availability_request_id')),
            When(UNLINKED, then=Value(None)), default=F('pk'),
        ),
        **{f'match_{field}': Case(When(UNLINKED, then=F(field))) for field in MATCH_FIELDS},
    )
    return groups.annotate(
        first_task=Min('pk'),
        label=Coalesce(Max('bulk_recipient__assignment__title'), Max('title')),
        deadline=Max('due_date'), registrations=Count('pk'),
        paused=Count('bulk_recipient', filter=Q(bulk_recipient__assignment__assign_to_future=False)),
        completed=Count('pk', filter=Q(status=Task.Status.COMPLETE)), latest=Max('created_at'),
    ).order_by('-latest', 'first_task')


class AssignmentChangeList(ChangeList):
    def get_results(self, request):
        # Paginate assignments. Admin actions and email drafts still use the matching task records.
        tasks, all_tasks = self.queryset, self.root_queryset
        self.queryset = assignment_groups(tasks)
        self.root_queryset = assignment_groups(all_tasks)
        super().get_results(request)
        self.queryset, self.root_queryset = tasks, all_tasks


def registration_group(kind, reference):
    if kind == 'bulk':
        assignment = get_object_or_404(BulkTaskAssignment, pk=reference)
        return assignment.title, Q(bulk_recipient__assignment=assignment)
    if kind == 'poll':
        poll = get_object_or_404(AvailabilityRequest, pk=reference)
        return f'WhenBound: {poll.title}', Q(availability_request=poll)
    if kind == 'matching':
        task = get_object_or_404(Task.objects.filter(UNLINKED), pk=reference)
        return task.title, UNLINKED & Q(**{field: getattr(task, field) for field in MATCH_FIELDS})
    task = get_object_or_404(Task, pk=reference, source=Task.Source.SELF, availability_request__isnull=True)
    return task.title, Q(pk=task.pk)

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from .models import BulkTaskAssignment, BulkTaskRecipient, Cohort, Fellow, Task


BULK_TASK_EDIT_FIELDS = ('title', 'description', 'due_date', 'icon')


def active_fellows():
    return Fellow.objects.filter(
        Q(cohort__isnull=True) | Q(cohort__is_active=True), role=Fellow.Role.FELLOW, user__is_active=True,
    )


def assignment_task_fields(assignment):
    return {
        'title': assignment.title,
        'description': assignment.description,
        'due_date': assignment.due_date,
        'icon': assignment.icon or (
            'fa-pen-to-square' if assignment.audience == BulkTaskAssignment.Audience.ALL_TEAM else 'fa-check'
        ),
    }


def update_assignment_tasks(assignment, changed_fields):
    values = {
        field: value for field, value in assignment_task_fields(assignment).items()
        if field in changed_fields
    }
    if values:
        Task.objects.filter(bulk_recipient__assignment=assignment).update(**values, updated_at=timezone.now())


def create_registrations(recipients):
    """Insert new tasks and their receipts together while holding the parent locks.

    Callers exclude every existing receipt, including deliberate exclusions.
    Database uniqueness is the final safeguard against overlapping enrollments.
    """
    tasks = []
    for receipt in recipients:
        assignment = receipt.assignment
        team = receipt.cohort_id is not None
        task = Task(
            **assignment_task_fields(assignment),
            color=assignment.color or ('#00B4D8' if team else '#e0a009'),
            source=Task.Source.UNBOUND, scope=Task.Scope.TEAM if team else Task.Scope.PERSONAL,
            assigned_to_id=receipt.fellow_id, cohort_id=receipt.cohort_id if team else receipt.fellow.cohort_id,
        )
        tasks.append(task)
    Task.objects.bulk_create(tasks, batch_size=500)
    for receipt, task in zip(recipients, tasks):
        receipt.task = task
    BulkTaskRecipient.objects.bulk_create(recipients, batch_size=500)
    return tasks


def assign_current_recipients(assignment):
    fellows = active_fellows().only('pk', 'cohort_id').order_by('pk')
    receipts = assignment.recipients.all()
    if assignment.audience == BulkTaskAssignment.Audience.ALL_TEAM:
        cohorts = Cohort.objects.filter(
            Exists(fellows.filter(cohort_id=OuterRef('pk'))),
            ~Exists(receipts.filter(cohort_id=OuterRef('pk'))),
        ).order_by('pk')
        recipients = [BulkTaskRecipient(assignment=assignment, cohort_id=pk)
                      for pk in cohorts.values_list('pk', flat=True)]
    else:
        if assignment.cohort_id:
            fellows = fellows.filter(cohort_id=assignment.cohort_id)
        recipients = [BulkTaskRecipient(assignment=assignment, fellow=fellow)
                      for fellow in fellows.filter(~Exists(receipts.filter(fellow_id=OuterRef('pk'))))]
    return create_registrations(recipients)


@transaction.atomic
def sync_assignment(assignment_id):
    assignment = BulkTaskAssignment.objects.select_for_update().filter(pk=assignment_id, assign_to_future=True).first()
    if assignment:
        assign_current_recipients(assignment)


@transaction.atomic
def sync_fellow_assignments(fellow_id):
    fellow = active_fellows().filter(pk=fellow_id).first()
    if not fellow:
        return
    from .models import AvailabilityRequest
    # Enroll on membership change, even if the fellow never opens Meeting Hub.
    polls = AvailabilityRequest.objects.filter(
        Q(assign_to_all=True) | Q(cohort_id=fellow.cohort_id) | Q(cohort__isnull=True),
        is_active=True,
    )
    AvailabilityRequest.sync_tasks_for_polls(polls, fellow=fellow)
    audience = BulkTaskAssignment.Audience
    audience_match = Q(audience=audience.ALL_INDIVIDUAL)
    recipient_match = Q(fellow=fellow)
    if fellow.cohort_id:
        audience_match |= Q(audience=audience.COHORT_INDIVIDUAL, cohort_id=fellow.cohort_id)
        audience_match |= Q(audience=audience.ALL_TEAM)
        recipient_match |= Q(cohort_id=fellow.cohort_id)
    recipients = BulkTaskRecipient.objects.filter(assignment_id=OuterRef('pk')).filter(recipient_match)
    assignments = BulkTaskAssignment.objects.filter(audience_match, ~Exists(recipients), assign_to_future=True)
    # A different new member of the same team may have just committed a receipt
    # while we waited for the parent. Recheck eligibility after acquiring locks.
    locked = list(assignments.order_by('pk').select_for_update())
    if locked:
        claimed = set(BulkTaskRecipient.objects.filter(
            recipient_match, assignment__in=locked,
        ).values_list('assignment_id', flat=True))
        create_registrations([
            BulkTaskRecipient(assignment=assignment, cohort_id=fellow.cohort_id)
            if assignment.audience == audience.ALL_TEAM else BulkTaskRecipient(assignment=assignment, fellow=fellow)
            for assignment in locked if assignment.pk not in claimed
        ])


@transaction.atomic
def publish_bulk_assignment(*, submission_id=None, attachment=None, **details):
    """A replay of the same Admin submission returns its assignment and no creation result."""
    if submission_id is None:
        assignment = BulkTaskAssignment.objects.create(**details)
    else:
        assignment, created = BulkTaskAssignment.objects.get_or_create(submission_id=submission_id, defaults=details)
        if not created:
            return assignment, None
    tasks = assign_current_recipients(assignment)
    if attachment:
        attachment.assignment = assignment
        attachment.save()
    # Catch an enrollment that committed while the new assignment was still invisible.
    if assignment.assign_to_future:
        transaction.on_commit(lambda: sync_assignment(assignment.pk), robust=True)
    return assignment, tasks


@transaction.atomic
def delete_bulk_assignments(assignment_ids):
    # Enrollment takes the same parent locks. Include any task it committed before deletion.
    locked = BulkTaskAssignment.objects.filter(pk__in=assignment_ids).order_by('pk').select_for_update()
    ids = list(locked.values_list('pk', flat=True))
    BulkTaskAssignment.objects.filter(pk__in=ids).delete()


@transaction.atomic
def adopt_existing_tasks(queryset, *, audience, cohort):
    tasks = list(queryset.order_by('pk').select_for_update(of=('self',)))
    if not tasks:
        raise ValidationError('Select the existing copies of one assignment.')

    team = audience == BulkTaskAssignment.Audience.ALL_TEAM
    scope = Task.Scope.TEAM if team else Task.Scope.PERSONAL
    details = {field: getattr(tasks[0], field) for field in ('title', 'description', 'due_date', 'icon', 'color')}
    matching = Task.objects.filter(
        **details, scope=scope, source=Task.Source.UNBOUND, availability_request__isnull=True,
        bulk_recipient__isnull=True,
    )
    if team:
        matching = matching.filter(cohort__isnull=False, assigned_to__isnull=True)
    else:
        matching = matching.filter(assigned_to__isnull=False)
        if cohort:
            matching = matching.filter(cohort=cohort)
    ids = [task.pk for task in tasks]
    if matching.filter(pk__in=ids).count() != len(tasks):
        raise ValidationError('Select matching UNbound tasks with this audience, each with the same task details.')
    if matching.exclude(pk__in=ids).exists():
        raise ValidationError('Select every existing copy of this assignment before continuing.')
    if Task.objects.filter(pk__in=ids, attachment__isnull=False).exists():
        raise ValidationError('Remove individual attachments before linking these tasks. You can add a shared attachment afterward.')
    targets = [task.cohort_id if team else task.assigned_to_id for task in tasks]
    if len(targets) != len(set(targets)):
        raise ValidationError('The selection has multiple tasks for the same recipient. Review those copies before continuing.')

    assignment = BulkTaskAssignment.objects.create(**details, audience=audience, cohort=cohort)
    BulkTaskRecipient.objects.bulk_create([
        BulkTaskRecipient(assignment=assignment, task=task, **{'cohort_id' if team else 'fellow_id': target})
        for task, target in zip(tasks, targets)
    ])
    assign_current_recipients(assignment)
    transaction.on_commit(lambda: sync_assignment(assignment.pk), robust=True)
    return assignment

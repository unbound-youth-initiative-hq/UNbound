"""Fellowship milestones. A link is only a shortcut unless a task rule is selected."""
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from .models import Badge, BadgeReview, Fellow, FellowBadge, Task
from .task_assignments import active_fellows

Rule = Badge.TriggerType
State = BadgeReview.Status

# Opt in from Badges after checking the catalogue. No migration overwrites a coordinator's rules.
SUGGESTED_RULES = {
    'one-small-step': (Rule.ATTENDANCE, 'Attend your first Fellowship meeting. A coordinator records attendance.'),
    'houston-we-have-a-problem': (Rule.EVIDENCE, 'Describe a community issue and what you learned from a stakeholder.'),
    'charting-the-stars': (Rule.EVIDENCE, 'Share your team’s problem statement and the goal it led to.'),
    'infinite-improbability-drive': (Rule.EVIDENCE, 'Share a creative idea you contributed during brainstorming.'),
    'to-infinity-and-beyond': (Rule.EVIDENCE, 'Describe or link your first prototype and explain what it solves.'),
    'lift-off': (Rule.EVIDENCE, 'Describe how your project helped a local stakeholder. Leave out personal details.'),
    'stress-test': (Rule.EVIDENCE, 'What did you test, what did you learn and what did you change?'),
    'unbound-bingo': (Rule.EVIDENCE, 'Complete BINGO, then tell the coordinator when you submitted it.'),
    'part-of-the-solar-system': (Rule.NOMINATION, 'Share your code with a fellow from another project you helped.'),
}


def unlock_hint(badge):
    rule = badge.trigger_type
    if rule == Rule.TASK_COUNT:
        n = badge.required_task_count
        return f'Complete {n} task{"s" if n != 1 else ""}.'
    if rule == Rule.PROJECT_PHASE:
        return f'Your cohort reaches {badge.required_phase}.'
    return {
        Rule.ATTENDANCE: 'Attend a confirmed meeting. A coordinator records attendance.',
        Rule.AVAILABILITY: 'Submit your availability in WhenBound.',
        Rule.COMPLETION: 'Complete the linked UNbound assignment to earn this badge.',
        Rule.APPROVAL: 'Complete the linked assignment for coordinator review.',
        Rule.NOMINATION: 'A fellow from another cohort can nominate you using your code.',
        Rule.EVIDENCE: 'Submit your work for coordinator review.',
    }.get(rule, 'A coordinator awards this milestone.')


def award(badge, people, feedback=''):
    """Caller holds the fellow locks. Never rewrite an earlier award or increment XP twice."""
    records = FellowBadge.objects.filter(badge=badge, fellow__in=people)
    existing = dict(records.values_list('fellow_id', 'earned'))
    granted = [p for p in people if not existing.get(p.pk)]
    if not granted:
        return []
    # Some recipients haven't opened Milestones yet. Batch both new and locked rows.
    fields = dict(earned=True, progress=100, earned_at=timezone.now(), announced=False, feedback=feedback)
    FellowBadge.objects.bulk_create([
        FellowBadge(fellow=p, badge=badge, **fields) for p in granted if p.pk not in existing
    ])
    if False in existing.values():
        records.filter(earned=False).update(**fields)
    totals = FellowBadge.objects.filter(fellow__in=granted, earned=True).order_by().values(
        'fellow_id',
    ).annotate(total=Sum('badge__xp_reward'))
    points = {row['fellow_id']: row['total'] for row in totals}
    for person in granted:
        person.xp_points = points[person.pk]
    Fellow.objects.bulk_update(granted, ['xp_points'])
    return granted


def task_rules(task):
    matches = Q(related_task_id=task.pk)
    registration = getattr(task, 'bulk_recipient', None)
    if registration:
        matches |= Q(related_assignment_id=registration.assignment_id)
    return Badge.objects.filter(matches, trigger_type__in=[Rule.COMPLETION, Rule.APPROVAL]).defer('icon_png')


def task_people(task):
    people = active_fellows()
    if task.scope == Task.Scope.TEAM:
        return people.filter(cohort_id=task.cohort_id) if task.cohort_id else people.none()
    return people.filter(pk=task.assigned_to_id)


@transaction.atomic
def handle_assignment(task):
    if task.status != Task.Status.COMPLETE or task.source != Task.Source.UNBOUND or task.availability_request_id:
        task.badge_reviews.filter(status=State.PENDING).update(status=State.CLOSED, decided_at=timezone.now())
        return
    rules = list(task_rules(task).order_by('pk'))
    if not rules:
        return
    people = list(task_people(task).select_for_update(of=('self',)).order_by('pk'))
    for badge in rules:
        if badge.trigger_type == Rule.COMPLETION:
            award(badge, people)
            continue
        earned = set(FellowBadge.objects.filter(
            badge=badge, fellow__in=people, earned=True,
        ).values_list('fellow_id', flat=True))
        candidates = [person for person in people if person.pk not in earned]
        if candidates:
            review, created = BadgeReview.objects.get_or_create(
                badge=badge, task=task, status=State.PENDING, defaults={'kind': Rule.APPROVAL},
            )
            if created:
                review.candidates.set(candidates)


def nomination_code(person):
    # No cross-cohort names, emails or member directory in the fellow API.
    return signing.dumps([person.pk, person.cohort_id], salt='badge-nomination')


@transaction.atomic
def request_review(person, badge_id, *, note, evidence_url='', code=''):
    badge = Badge.objects.select_for_update().defer('icon_png').get(pk=badge_id)
    if badge.trigger_type not in (Rule.EVIDENCE, Rule.NOMINATION):
        raise ValidationError('This badge does not accept submissions.')
    if not active_fellows().filter(pk=person.pk).exists():
        raise ValidationError('Only active fellows can submit a request.')
    target = person
    if badge.trigger_type == Rule.NOMINATION:
        try:
            pk, cohort_id = signing.loads(code, salt='badge-nomination', max_age=30 * 86400)
            if not person.cohort_id or not cohort_id or person.cohort_id == cohort_id:
                raise ValueError
            target = active_fellows().exclude(pk=person.pk).get(pk=pk, cohort_id=cohort_id)
        except (signing.BadSignature, ValueError, Fellow.DoesNotExist):
            raise ValidationError('Enter a current nomination code from a fellow in another cohort.')
    elif code:
        raise ValidationError('You can submit evidence only for yourself.')
    if FellowBadge.objects.filter(badge=badge, fellow=target, earned=True).exists():
        raise ValidationError('This milestone was already awarded.')
    if badge.reviews.filter(status=State.PENDING, candidates=target).exists():
        raise ValidationError('There is already a pending review for this milestone.')
    review = BadgeReview.objects.create(
        badge=badge, kind=badge.trigger_type, submitted_by=person, note=note, evidence_url=evidence_url,
    )
    review.candidates.add(target)
    return review


def eligible_people(review):
    people = active_fellows().filter(badge_reviews=review)
    if review.kind == Rule.APPROVAL:
        if not review.task_id:
            return people.none()
        people = people.filter(pk__in=task_people(review.task).values('pk'))
    if review.kind == Rule.NOMINATION:
        author = active_fellows().filter(pk=review.submitted_by_id).first()
        if not author or not author.cohort_id:
            return people.none()
        people = people.exclude(cohort_id=author.cohort_id).exclude(cohort=None)
    return people.exclude(pk__in=FellowBadge.objects.filter(
        badge_id=review.badge_id, earned=True,
    ).values('fellow_id')).select_related('user', 'cohort').order_by('pk')


@transaction.atomic
def decide(review_id, reviewer, decision, selected_ids, feedback):
    # Match task update lock order. A stale page must not grant a reopened assignment.
    task_id = BadgeReview.objects.values_list('task_id', flat=True).get(pk=review_id)
    if task_id:
        Task.objects.select_for_update().filter(pk=task_id).first()
    review = BadgeReview.objects.select_for_update(of=('self',)).select_related('badge', 'task').get(pk=review_id)
    if review.status != State.PENDING:
        raise ValidationError('This review has already been handled.')
    if decision == 'approve':
        if review.kind != review.badge.trigger_type:
            raise ValidationError('The badge rule changed. Close this request and review the new rule.')
        if review.kind == Rule.APPROVAL and (
            not review.task_id or review.task.status != Task.Status.COMPLETE
            or review.task.source != Task.Source.UNBOUND or review.task.availability_request_id
            or not task_rules(review.task).filter(pk=review.badge_id).exists()
        ):
            raise ValidationError('The completed assignment no longer matches this badge.')
        people = list(eligible_people(review).filter(pk__in=selected_ids).select_for_update(of=('self',)))
        if not people or {p.pk for p in people} != set(selected_ids):
            raise ValidationError('Select eligible participants from this request.')
        granted = award(review.badge, people, feedback)
        if not granted:
            raise ValidationError('No eligible recipients remain.')
        review.recipients.set(granted)
        review.status = State.APPROVED
    elif decision == 'return':
        if not feedback:
            raise ValidationError('Explain what needs to change before returning this request.')
        review.status = State.RETURNED
    elif decision == 'close':
        review.status = State.CLOSED
    else:
        raise ValidationError('Choose a review decision.')
    review.feedback = feedback
    review.reviewer = reviewer
    review.decided_at = timezone.now()
    review.save(update_fields=['feedback', 'reviewer', 'status', 'decided_at'])
    return review

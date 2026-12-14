from django import template
from django.db.models import F

from ..coordinator import overdue_tasks, poll_counts
from ..models import AvailabilityRequest, BadgeReview, Fellow, InviteCode, Task
from ..task_groups import assignment_groups

register = template.Library()


@register.simple_tag
def coordinator_counts(user):
    counts = {}
    if user.has_perms(['fellows.view_badgereview', 'fellows.view_fellow', 'fellows.view_badge']):
        counts['reviews'] = BadgeReview.objects.filter(status=BadgeReview.Status.PENDING).count()
    if user.has_perm('fellows.view_task') or user.has_perm('fellows.change_task'):
        work = overdue_tasks(Task.objects.filter(source=Task.Source.UNBOUND))
        counts['overdue'] = assignment_groups(work).count()
        counts['registrations'] = work.count()
    if user.has_perm('fellows.view_availabilityrequest') or user.has_perm('fellows.change_availabilityrequest'):
        active = AvailabilityRequest.objects.filter(is_active=True)
        counts['open_polls'] = active.count()
        counts['waiting'] = poll_counts(active).filter(target_total__gt=F('response_total')).count()
    if user.has_perm('fellows.view_fellow') or user.has_perm('fellows.change_fellow'):
        counts['unassigned'] = Fellow.objects.filter(role=Fellow.Role.FELLOW, cohort=None).count()
    if user.has_perm('fellows.view_invitecode') or user.has_perm('fellows.change_invitecode'):
        counts['available'] = InviteCode.available().count()
    return counts

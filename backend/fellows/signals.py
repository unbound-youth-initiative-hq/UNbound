from django.conf import settings
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.db.models.signals import post_save, pre_delete, pre_save
from django.dispatch import receiver
from django.utils import timezone

from .models import AvailabilityRequest, Badge, BadgeReview, Cohort, Fellow, InviteCode, Phase, Task
from .milestones import handle_assignment
from .task_assignments import sync_fellow_assignments


@receiver(pre_save, sender=Task)
def remember_assignment_status(sender, instance, raw, update_fields, **kwargs):
    instance._review_completion = False
    if raw or instance.source != Task.Source.UNBOUND or instance.availability_request_id:
        return
    if update_fields is not None and 'status' not in update_fields:
        return
    was_complete = bool(instance.pk and Task.objects.filter(pk=instance.pk, status=Task.Status.COMPLETE).exists())
    instance._review_completion = was_complete != (instance.status == Task.Status.COMPLETE)


@receiver(post_save, sender=Task)
def on_assignment_status(sender, instance, raw, **kwargs):
    if not raw and getattr(instance, '_review_completion', False):
        handle_assignment(instance)


@receiver(pre_delete, sender=Task)
def close_deleted_assignment_reviews(sender, instance, using, **kwargs):
    if instance.source == Task.Source.UNBOUND and instance.status == Task.Status.COMPLETE and not instance.availability_request_id:
        BadgeReview.objects.using(using).filter(task_id=instance.pk, status=BadgeReview.Status.PENDING).update(
            status=BadgeReview.Status.CLOSED, decided_at=timezone.now(),
        )


@receiver(pre_delete, sender=Cohort)
def protect_cohort_audience(sender, instance, using, **kwargs):
    # SET_NULL would turn a specifically targeted record into an untargeted one.
    invites = InviteCode.objects.using(using).filter(cohort=instance, is_active=True)
    polls = AvailabilityRequest.objects.using(using).filter(cohort=instance, assign_to_all=False)
    if invites.exists() or polls.exists():
        raise ProtectedError('Disable invitations and reassign targeted polls before deleting.', [*invites, *polls])


@receiver(pre_delete, sender=Phase)
def protect_phase_rules(sender, instance, using, **kwargs):
    rules = Badge.objects.using(using).filter(required_phase=instance.name)
    if rules.exists():
        raise ProtectedError('Reassign the badge rules first.', list(rules))


@receiver(post_save, sender=Fellow)
def enroll_in_bulk_tasks(sender, instance, raw, update_fields, **kwargs):
    if raw or (update_fields is not None and not {'role', 'cohort', 'cohort_id', 'user', 'user_id'} & update_fields):
        return
    transaction.on_commit(lambda: sync_fellow_assignments(instance.pk), robust=True)


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def sync_bulk_tasks_on_activation(sender, instance, created, raw, update_fields, **kwargs):
    if raw or created or not instance.is_active or (update_fields is not None and 'is_active' not in update_fields):
        return
    fellow_id = Fellow.objects.filter(user=instance).values_list('pk', flat=True).first()
    if fellow_id:
        transaction.on_commit(lambda: sync_fellow_assignments(fellow_id), robust=True)

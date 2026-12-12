from django.conf import settings
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver

from .models import AvailabilityRequest, Badge, Cohort, Fellow, InviteCode, Phase
from .task_assignments import sync_fellow_assignments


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

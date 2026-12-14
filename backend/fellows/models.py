from datetime import date, timedelta
from uuid import uuid4
from urllib.parse import urlsplit

from django.db import models
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator, URLValidator
from django.utils import timezone

from .artwork import BadgeArtwork
from .meeting_timezones import meeting_timezone_choices
from .resource_appearance import DEFAULT_ICONS, ICONS, ResourceType, infer_resource_type


def generate_random_code():
    import secrets
    import string
    chars = string.ascii_uppercase + string.digits
    part1 = ''.join(secrets.choice(chars) for _ in range(4))
    part2 = ''.join(secrets.choice(chars) for _ in range(4))
    return f"UNBOUND-{part1}-{part2}"


class CoordinatorSubmission(models.Model):
    """A receipt for a retried custom admin form, without storing codes or messages."""
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    kind = models.CharField(max_length=16)
    created_at = models.DateTimeField(auto_now_add=True)
    records = models.JSONField(default=list)


class SDG(models.Model):
    """UN Sustainable Development Goals (SDGs 1-17)."""
    code = models.PositiveIntegerField(unique=True, help_text="UN Goal Number (1-17)")
    name = models.CharField(max_length=150)
    color = models.CharField(max_length=20, default='#00B4D8')

    def __str__(self):
        return f"SDG {self.code}: {self.name}"

    class Meta:
        ordering = ['code']
        verbose_name = "SDG / UN Goal"
        verbose_name_plural = "SDGs / UN Goals"


class Chapter(models.Model):
    name = models.CharField(max_length=100)
    country = models.CharField(max_length=100)
    country_code = models.CharField(max_length=5)
    timezone = models.CharField(max_length=50, default='America/Monterrey')
    founded_year = models.PositiveIntegerField(null=True, blank=True)

    def __str__(self):
        return f"{self.name}, {self.country_code}"

    class Meta:
        ordering = ['name']


class Phase(models.Model):
    name = models.CharField(max_length=50, unique=True)
    description = models.CharField(max_length=240, blank=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'pk']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        # Preserve existing badge rules when staff rename a phase.
        from django.db import transaction
        with transaction.atomic():
            old_name = type(self).objects.filter(pk=self.pk).values_list('name', flat=True).first() if self.pk else None
            super().save(*args, **kwargs)
            if old_name and old_name != self.name:
                Badge.objects.filter(required_phase=old_name).update(required_phase=self.name)


class Cohort(models.Model):
    """Cohort holding shared project data, status phase, and UN goals."""
    name = models.CharField(max_length=100)
    project_name = models.CharField(max_length=200, blank=True, help_text="Name of the cohort's project")
    project_description = models.TextField(blank=True, help_text="Detailed summary of the cohort's project")
    phase = models.ForeignKey(Phase, on_delete=models.PROTECT, null=True, blank=True, related_name='cohorts', verbose_name='Current phase')
    selected_sdgs = models.ManyToManyField(SDG, blank=True, related_name='cohorts', help_text="Selected UN Sustainable Development Goals")

    start_date = models.DateField()
    end_date = models.DateField()
    is_active = models.BooleanField(default=True)

    @property
    def current_phase(self):
        return self.phase.name if self.phase_id else ''

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({'end_date': 'End date must be on or after the start date.'})

    def __str__(self):
        if self.project_name:
            return f"Cohort {self.name} — {self.project_name}"
        return f"Cohort {self.name}"

    class Meta:
        ordering = ['-start_date']


def validate_resource_url(url):
    try:
        parts = urlsplit(url)
        if parts.scheme == 'https' and parts.hostname and parts.username is None and parts.password is None:
            return
    except ValueError:
        pass
    raise ValidationError('Enter a valid HTTPS link without a username or password.')


class DriveResource(models.Model):
    title = models.CharField(max_length=150)
    url = models.URLField(
        'Resource URL', max_length=2048, validators=[validate_resource_url],
        help_text='Use an HTTPS link. For private files and forms, grant access at the destination.',
    )
    description = models.TextField(blank=True, db_default='')
    resource_type_override = models.CharField(
        'Display type', max_length=8, blank=True, default='', db_default='',
        choices=[('', 'Automatic'), *ResourceType.choices],
        help_text='Automatic detects the type from the URL.',
    )
    resource_icon_override = models.CharField(
        'Icon', max_length=8, blank=True, default='', db_default='',
        choices=[('', 'Automatic'), *((key, label) for key, (label, _) in ICONS.items())],
        help_text='Automatic picks the icon for the displayed type.',
    )

    class Meta:
        abstract = True
        ordering = ['title', 'pk']

    def __str__(self):
        return self.title

    @property
    def resource_type(self):
        if self.resource_type_override:
            return ResourceType(self.resource_type_override)
        return infer_resource_type(self.url)

    @property
    def kind(self):
        return self.resource_type.label

    @property
    def resource_icon_class(self):
        icon = self.resource_icon_override or DEFAULT_ICONS[self.resource_type]
        return ICONS[icon][1]


class CohortDriveLink(DriveResource):
    cohort = models.ForeignKey(Cohort, on_delete=models.CASCADE, related_name='drive_links')
    pinned_by = models.ForeignKey('Fellow', on_delete=models.CASCADE, null=True, blank=True, editable=False)
    is_published = models.BooleanField(default=True, db_default=True)

    class Meta(DriveResource.Meta):
        verbose_name = 'cohort resource or pin'
        verbose_name_plural = 'cohort resources and pins'


class SharedDriveResource(DriveResource):
    class Audience(models.TextChoices):
        SELECTED = 'selected', 'Selected cohorts'
        ALL = 'all', 'All cohorts (fellows with a cohort)'

    audience = models.CharField(max_length=8, choices=Audience.choices, default=Audience.SELECTED)
    cohorts = models.ManyToManyField(
        Cohort, blank=True, related_name='shared_drive_resources',
        help_text='Choose at least one cohort when the audience is Selected cohorts.',
    )
    is_published = models.BooleanField(default=True)

    publish_at = models.DateTimeField(null=True, blank=True, help_text='Optional. Leave blank to show immediately.')
    unpublish_at = models.DateTimeField(null=True, blank=True, help_text='Optional. Times are in Monterrey.')

    @classmethod
    def visible_in(cls, cohort_id):
        now = timezone.now()
        return cls.objects.filter(
            models.Exists(Cohort.objects.filter(pk=cohort_id, is_active=True)),
            models.Q(publish_at__isnull=True) | models.Q(publish_at__lte=now),
            models.Q(unpublish_at__isnull=True) | models.Q(unpublish_at__gt=now),
            models.Q(audience=cls.Audience.ALL) | models.Q(audience=cls.Audience.SELECTED, cohorts=cohort_id),
            is_published=True,
        ).distinct()

    class Meta(DriveResource.Meta):
        verbose_name = 'shared resource'


class ConfirmedMeeting(models.Model):
    cohort = models.ForeignKey(Cohort, on_delete=models.CASCADE, related_name='confirmed_meetings')
    title = models.CharField(max_length=200)
    starts_at = models.DateTimeField(help_text='Enter the start in Monterrey time.')
    ends_at = models.DateTimeField(help_text='Enter the end in Monterrey time.')
    meet_url = models.URLField(
        'Google Meet link', blank=True, max_length=512,
        validators=[RegexValidator(
            r'\Ahttps://meet\.google\.com/(?:[a-z]{3}-[a-z]{4}-[a-z]{3}|lookup/[\w-]+)/?(?:\?[^#\s]*)?\Z',
            'Enter a Google Meet call link.',
        )],
    )
    is_published = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['starts_at', 'pk']
        constraints = [
            models.CheckConstraint(condition=models.Q(ends_at__gt=models.F('starts_at')), name='meeting_ends_after_start'),
        ]

    def clean(self):
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValidationError({'ends_at': 'The meeting must end after it starts.'})

    def __str__(self):
        return self.title


class InviteCode(models.Model):
    code = models.CharField(
        max_length=50, 
        unique=True, 
        default=generate_random_code, 
        help_text="Unique invite code provided by Fellowship Execs."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True, help_text="Optional expiration date for this code.")
    max_uses = models.PositiveIntegerField(default=1, help_text="Number of times this code can be used (default: 1).")
    times_used = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True, help_text="Deactivate code manually if needed.")

    cohort = models.ForeignKey('Cohort', on_delete=models.SET_NULL, null=True, blank=True, help_text="Cohort automatically assigned upon registration.")
    role = models.CharField(
        max_length=10, 
        choices=[('fellow', 'Fellow'), ('mentor', 'Mentor'), ('exec', 'Executive')], 
        default='fellow'
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_invite_codes')

    @classmethod
    def available(cls):
        return cls.objects.filter(
            models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=timezone.now()),
            models.Q(cohort__isnull=True) | models.Q(cohort__is_active=True),
            is_active=True, times_used__lt=models.F('max_uses'),
        )

    def is_valid(self):
        if self.cohort_id and not self.cohort.is_active:
            return False, 'This cohort is inactive. Request a new code.'
        if not self.is_active:
            return False, "This invite code has been deactivated."
        if self.times_used >= self.max_uses:
            return False, "This invite code has already reached its maximum usage limit."
        if self.expires_at and timezone.now() >= self.expires_at:
            return False, "This invite code has expired."
        return True, "Valid code"

    def mark_as_used(self, user):
        from django.core.exceptions import ValidationError
        eligible = type(self).available().filter(pk=self.pk)
        if not eligible.update(times_used=models.F('times_used') + 1):
            raise ValidationError('This invitation is no longer available. Request a new code.')
        type(self).objects.filter(pk=self.pk, times_used__gte=models.F('max_uses')).update(is_active=False)
        self.refresh_from_db()

    def __str__(self):
        return f"Invitation #{self.pk} ({self.times_used}/{self.max_uses} used)"

    class Meta:
        ordering = ['-created_at']


class Fellow(models.Model):
    class AccentPalette(models.TextChoices):
        OCEAN = 'ocean', 'Ocean'
        SKY = 'sky', 'Sky'
        CORAL = 'coral', 'Coral'
        VIOLET = 'violet', 'Violet'
        MINT = 'mint', 'Mint'
        FOREST = 'forest', 'Forest'
        ROSE = 'rose', 'Rose'
        AMBER = 'amber', 'Amber'

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='fellow_profile'
    )
    accent_palette = models.CharField(
        max_length=12,
        choices=AccentPalette.choices,
        default=AccentPalette.OCEAN,
    )
    meeting_timezone = models.CharField(
        max_length=64, choices=meeting_timezone_choices, default='America/Monterrey',
    )
    chapter = models.ForeignKey(
        Chapter,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='fellows'
    )
    cohort = models.ForeignKey(
        Cohort,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='fellows'
    )

    class Role(models.TextChoices):
        FELLOW = 'fellow', 'Fellow'
        MENTOR = 'mentor', 'Mentor'
        EXEC = 'exec', 'Executive'

    role = models.CharField(
        max_length=10,
        choices=Role.choices,
        default=Role.FELLOW,
    )

    xp_points = models.PositiveIntegerField(default=0)

    google_access_token = models.TextField(blank=True)
    google_refresh_token = models.TextField(blank=True)
    google_token_expiry = models.DateTimeField(null=True, blank=True)

    selected_drive_folder_id = models.CharField(max_length=255, blank=True)
    selected_drive_folder_name = models.CharField(max_length=255, blank=True)

    @property
    def project_name(self):
        return self.cohort.project_name if self.cohort else ""

    @property
    def project_description(self):
        return self.cohort.project_description if self.cohort else ""

    @property
    def current_phase(self):
        return self.cohort.current_phase if self.cohort else ""

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username} ({self.get_role_display()})"

    class Meta:
        ordering = ['user__last_name', 'user__first_name']


class BulkTaskAssignment(models.Model):
    class Audience(models.TextChoices):
        COHORT_INDIVIDUAL = 'cohort_individual', 'One cohort — each fellow completes it'
        ALL_INDIVIDUAL = 'all_fellows_individual', 'All fellows — each gets an individual task'
        ALL_TEAM = 'all_cohorts_team', 'All fellows — one shared task per cohort'

    title = models.CharField(max_length=300)
    description = models.TextField(blank=True)
    due_date = models.DateField(null=True, blank=True)
    icon = models.CharField(max_length=20, blank=True)
    color = models.CharField(max_length=10, blank=True)
    audience = models.CharField(max_length=24, choices=Audience.choices)
    cohort = models.ForeignKey(Cohort, on_delete=models.CASCADE, null=True, blank=True)
    assign_to_future = models.BooleanField(
        default=True, help_text='Clear this to stop assigning to new recipients. Existing tasks stay assigned.',
    )
    submission_id = models.UUIDField(null=True, unique=True, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(audience='cohort_individual', cohort__isnull=False)
                | models.Q(audience__in=['all_fellows_individual', 'all_cohorts_team'], cohort__isnull=True),
                name='bulk_task_assignment_audience_cohort',
            ),
        ]

    def __str__(self):
        return self.title


def availability_task_visibility_filter(fellow):
    """Return a Task queryset filter for availability requests visible to this fellow."""
    if (
        not fellow
        or fellow.role != Fellow.Role.FELLOW
        or not fellow.user.is_active
        or (fellow.cohort_id and not fellow.cohort.is_active)
    ):
        return models.Q(availability_request__isnull=True)

    request_targets_fellow = (
        models.Q(availability_request__assign_to_all=True)
        | models.Q(availability_request__cohort__isnull=True)
    )
    if fellow.cohort_id:
        request_targets_fellow |= models.Q(
            availability_request__cohort_id=fellow.cohort_id
        )

    return models.Q(availability_request__isnull=True) | (
        models.Q(availability_request__is_active=True)
        & request_targets_fellow
    )


class Task(models.Model):
    class Scope(models.TextChoices):
        TEAM = 'team', 'Team'
        PERSONAL = 'personal', 'Personal'

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        IN_PROGRESS = 'in_progress', 'In Progress'
        COMPLETE = 'complete', 'Complete'

    class Source(models.TextChoices):
        UNBOUND = 'unbound', 'Assigned by UNbound'
        SELF = 'self', 'Self-created'

    title = models.CharField(max_length=300)
    description = models.TextField(blank=True)
    scope = models.CharField(max_length=10, choices=Scope.choices, default=Scope.PERSONAL)
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.PENDING)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.SELF)

    assigned_to = models.ForeignKey(Fellow, on_delete=models.CASCADE, related_name='tasks', null=True, blank=True)
    cohort = models.ForeignKey(Cohort, on_delete=models.SET_NULL, null=True, blank=True, related_name='tasks')

    icon = models.CharField(max_length=20, blank=True)
    color = models.CharField(max_length=10, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    due_date = models.DateField(null=True, blank=True)
    due_time = models.TimeField(null=True, blank=True, help_text='Optional Monterrey time for a self-created task.')

    google_task_id = models.CharField(max_length=200, blank=True)
    availability_request = models.ForeignKey(
        'AvailabilityRequest',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='tasks'
    )

    @property
    def published_attachment(self):
        recipient = getattr(self, 'bulk_recipient', None)
        owner = recipient.assignment if recipient else self
        attachment = getattr(owner, 'attachment', None)
        return attachment if attachment and attachment.is_published else None

    def can_manage(self, user):
        """Only the creator can change or delete a self-created assignment."""
        fellow = getattr(user, 'fellow_profile', None)
        return bool(
            fellow and self.source == self.Source.SELF
            and self.assigned_to_id == fellow.pk
        )

    def affected_fellows(self):
        """Fellows whose progress includes this task, including shared work."""
        audience = models.Q(pk=self.assigned_to_id)
        if self.scope == self.Scope.TEAM and self.cohort_id:
            audience |= models.Q(cohort_id=self.cohort_id)
        return Fellow.objects.filter(
            audience, role=Fellow.Role.FELLOW, user__is_active=True,
        ).select_related('user', 'cohort').order_by('pk')

    @classmethod
    def assign_task(
        cls,
        title,
        description='',
        scope=Scope.PERSONAL,
        due_date=None,
        target_mode='fellow',
        fellow=None,
        cohort=None,
        source=Source.UNBOUND,
        icon='',
        color='',
        availability_request=None,
    ):
        """
        Creates and assigns tasks according to the chosen distribution mode.
        - 'fellow': Single task for specific fellow.
        - 'cohort_team': Single team task for the cohort (one completion completes for cohort).
        - 'cohort_individual': Personal task for each member in the cohort.
        - 'all_cohorts_team': 1 shared team task per cohort with active fellows.
        - 'all_fellows_individual': 1 personal task per active fellow.
        """
        if target_mode in BulkTaskAssignment.Audience.values:
            from .task_assignments import publish_bulk_assignment

            if source != cls.Source.UNBOUND or availability_request is not None:
                raise ValueError('Bulk assignments are for coordinator tasks.')
            _, tasks = publish_bulk_assignment(
                title=title, description=description, due_date=due_date, icon=icon, color=color,
                audience=target_mode, cohort=cohort,
            )
            return tasks

        if target_mode == 'cohort_team' and cohort:
            scope, fellow = cls.Scope.TEAM, None
        elif fellow:
            cohort = cohort or fellow.cohort
        else:
            return []

        return [cls.objects.create(
            title=title, description=description, scope=scope, source=source, cohort=cohort,
            assigned_to=fellow, due_date=due_date, availability_request=availability_request,
            icon=icon or ('fa-pen-to-square' if scope == cls.Scope.TEAM else 'fa-check'),
            color=color or ('#00B4D8' if scope == cls.Scope.TEAM else '#e0a009'),
        )]

    def __str__(self):
        return f"[{self.get_status_display()}] {self.title}"

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(due_time__isnull=True) | models.Q(due_date__isnull=False, source='self'),
                name='task_due_time_requires_self_task_and_date',
            ),
        ]


def delete_assignment_and_recipient_tasks(collector, field, recipients, using):
    """Include recipient-owned tasks in Django's deletion preview and cascade."""
    # The nullable receipt -> task link allows an individual removal to survive later enrollment.
    tasks = Task.objects.using(using).filter(pk__in=recipients.values_list('task_id', flat=True))
    collector.collect(tasks, source=field.remote_field.model, fail_on_restricted=False)
    models.CASCADE(collector, field, recipients, using)


class BulkTaskRecipient(models.Model):
    assignment = models.ForeignKey(BulkTaskAssignment, on_delete=delete_assignment_and_recipient_tasks, related_name='recipients')
    fellow = models.ForeignKey(Fellow, on_delete=models.CASCADE, null=True, blank=True)
    cohort = models.ForeignKey(Cohort, on_delete=models.CASCADE, null=True, blank=True)
    # Keep the recipient if staff removes their task, so it stays removed.
    task = models.OneToOneField(Task, on_delete=models.SET_NULL, null=True, related_name='bulk_recipient')

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(fellow__isnull=False, cohort__isnull=True)
                | models.Q(fellow__isnull=True, cohort__isnull=False),
                name='bulk_task_recipient_one_target',
            ),
            models.UniqueConstraint(fields=['assignment', 'fellow'], name='bulk_task_unique_fellow'),
            models.UniqueConstraint(fields=['assignment', 'cohort'], name='bulk_task_unique_cohort'),
        ]


class TaskAttachment(DriveResource):
    task = models.OneToOneField(Task, on_delete=models.CASCADE, null=True, blank=True, related_name='attachment')
    assignment = models.OneToOneField(
        BulkTaskAssignment, on_delete=models.CASCADE, null=True, blank=True, related_name='attachment',
    )
    is_published = models.BooleanField(default=True)

    class Meta(DriveResource.Meta):
        constraints = [
            models.CheckConstraint(
                condition=models.Q(task__isnull=False, assignment__isnull=True)
                | models.Q(task__isnull=True, assignment__isnull=False),
                name='task_attachment_one_owner',
            ),
        ]


class GoogleTaskLink(models.Model):
    """Google task IDs belong to one Google user, even for shared assignments."""
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name='google_links')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    google_task_id = models.CharField(max_length=200)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['task', 'user'], name='unique_task_google_user'),
        ]


class AvailabilityRequest(models.Model):
    """WhenBound / availability request created by admin for a specific cohort or all fellows."""
    title = models.CharField(max_length=200, help_text="e.g. Sprint 3 Sync Availability")
    description = models.TextField(blank=True, help_text="Instructions or context for the fellows.")
    start_date = models.DateField(help_text="Start date of the availability window.")
    end_date = models.DateField(help_text="End date of the availability window.")
    selected_dates = models.JSONField(default=list, db_default=[], blank=True)
    start_hour = models.PositiveSmallIntegerField(default=9, help_text="Starting hour (0-23, default 9 for 9 AM).")
    end_hour = models.PositiveSmallIntegerField(default=18, help_text="Ending hour, exclusive (1-24; 24 is midnight).")

    cohort = models.ForeignKey(
        'Cohort',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='availability_requests',
        help_text="Target cohort. Leave blank if assigning to all fellows."
    )
    assign_to_all = models.BooleanField(
        default=False,
        help_text="If checked, this request applies to all active fellows regardless of cohort."
    )
    deadline = models.DateField(
        null=True,
        blank=True,
        help_text="Optional submission deadline for fellows."
    )
    is_active = models.BooleanField(
        default=True,
        help_text="Active requests are visible in the fellows' Meeting Hub."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_availability_requests'
    )

    window_fields = ('start_date', 'end_date', 'selected_dates', 'start_hour', 'end_hour')

    def candidate_dates(self):
        if self.selected_dates:
            return tuple(date.fromisoformat(value) for value in self.selected_dates)
        day_count = (self.end_date - self.start_date).days + 1
        return tuple(self.start_date + timedelta(days=offset) for offset in range(day_count))

    def clean(self):
        errors = {}
        if isinstance(self.start_date, date) and isinstance(self.end_date, date):
            if self.end_date < self.start_date:
                errors['end_date'] = 'End date must be on or after the start date.'
            elif (self.end_date - self.start_date).days >= 42:
                errors['end_date'] = 'A meeting request can cover at most 42 days.'
        if not isinstance(self.selected_dates, list):
            errors['selected_dates'] = 'Provide a list of meeting dates.'
        elif self.selected_dates:
            try:
                dates = sorted(set(self.candidate_dates()))
            except (TypeError, ValueError):
                errors['selected_dates'] = 'Enter valid meeting dates in YYYY-MM-DD format.'
            else:
                if dates[0] != self.start_date or dates[-1] != self.end_date:
                    errors['selected_dates'] = 'The first and last selected dates must match the meeting window.'
                self.selected_dates = [day.isoformat() for day in dates]
        if isinstance(self.start_hour, int) and not 0 <= self.start_hour <= 23:
            errors['start_hour'] = 'Choose a starting hour from 0 to 23.'
        if isinstance(self.end_hour, int) and not 1 <= self.end_hour <= 24:
            errors['end_hour'] = 'Choose an ending hour from 1 to 24 (midnight).'
        if isinstance(self.start_hour, int) and isinstance(self.end_hour, int) and self.end_hour <= self.start_hour:
            errors['end_hour'] = 'Ending hour must be after the starting hour.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        from django.db import transaction

        self.full_clean()
        with transaction.atomic():
            previous = type(self).objects.select_for_update().filter(pk=self.pk).first() if self.pk else None
            window_changed = previous and any(
                getattr(previous, name) != getattr(self, name)
                for name in self.window_fields
            )
            super().save(*args, **kwargs)
            if window_changed:
                # A response to the previous dates/hours is not a submission to the new window.
                self.availability_slots.all().delete()
                self.submissions.all().delete()
                self.tasks.update(status=Task.Status.PENDING)
            self.create_tasks_for_fellows()

    def target_fellows(self):
        """Active fellow accounts who should receive this availability request."""
        from .task_assignments import active_fellows
        target_fellows = active_fellows()
        if not self.assign_to_all and self.cohort_id:
            target_fellows = target_fellows.filter(cohort_id=self.cohort_id)
        return target_fellows.select_related('user', 'cohort')

    def create_tasks_for_fellows(self, fellow=None):
        """Repair one poll, optionally just for the current respondent."""
        return self.sync_tasks_for_polls(type(self).objects.filter(pk=self.pk), fellow=fellow)

    def task_defaults(self):
        if self.selected_dates:
            dates = ', '.join(day.strftime('%b %d') for day in self.candidate_dates())
        else:
            dates = f'{self.start_date:%b %d} – {self.end_date:%b %d}'
        return {
            'title': f"WhenBound: {self.title}",
            'description': self.description or f"Submit your availability for {dates}.",
            'scope': Task.Scope.PERSONAL,
            'source': Task.Source.UNBOUND,
            'icon': 'fa-calendar-check',
            'color': '#00B4D8',
            'due_date': self.deadline or self.start_date,
            'due_time': None,
        }

    @classmethod
    def sync_tasks_for_polls(cls, polls, *, fellow=None):
        """Lock in a stable order and fetch submissions and tasks once for the batch."""
        from django.db import transaction
        from .task_assignments import active_fellows

        with transaction.atomic():
            polls = list(polls.filter(is_active=True).order_by('pk').select_for_update(of=('self',)))
            if not polls:
                return []
            targets = active_fellows().only('id', 'cohort_id')
            if fellow is not None:
                targets = targets.filter(pk=fellow.pk)
            if all(p.cohort_id and not p.assign_to_all for p in polls):
                targets = targets.filter(cohort_id__in={p.cohort_id for p in polls})
            targets = list(targets)
            submitted = set(AvailabilitySubmission.objects.filter(
                availability_request__in=polls, fellow__in=targets,
            ).values_list('availability_request_id', 'fellow_id'))
            existing = {
                (task.availability_request_id, task.assigned_to_id): task
                for task in Task.objects.filter(
                    availability_request__in=polls, assigned_to__in=targets,
                ).order_by('-pk')
            }
            tasks, new_tasks, changed_tasks = [], [], []
            for poll in polls:
                values = poll.task_defaults()
                for recipient in targets:
                    if not poll.assign_to_all and poll.cohort_id and recipient.cohort_id != poll.cohort_id:
                        continue
                    pair = (poll.pk, recipient.pk)
                    fields = {
                        **values, 'cohort_id': recipient.cohort_id,
                        'status': Task.Status.COMPLETE if pair in submitted else Task.Status.PENDING,
                    }
                    task = existing.get(pair)
                    if task is None:
                        task = Task(assigned_to=recipient, availability_request=poll, **fields)
                        new_tasks.append(task)
                    elif any(getattr(task, name) != value for name, value in fields.items()):
                        for name, value in fields.items():
                            setattr(task, name, value)
                        changed_tasks.append(task)
                    tasks.append(task)
            Task.objects.bulk_create(new_tasks, batch_size=500)
            Task.objects.bulk_update(changed_tasks, [*values, 'cohort', 'status'], batch_size=250)
            return tasks

    def __str__(self):
        target = "All Cohorts" if self.assign_to_all or not self.cohort else f"Cohort {self.cohort.name}"
        return f"{self.title} ({self.start_date} to {self.end_date}) — {target}"

    class Meta:
        ordering = ['-created_at']
        verbose_name = "WhenBound Request"
        verbose_name_plural = "WhenBound Requests"


class AvailabilitySubmission(models.Model):
    """A submitted response, including a response with no available time slots."""
    availability_request = models.ForeignKey(
        AvailabilityRequest, on_delete=models.CASCADE, related_name='submissions'
    )
    fellow = models.ForeignKey(Fellow, on_delete=models.CASCADE, related_name='availability_submissions')
    submitted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['availability_request', 'fellow'], name='unique_availability_submission'
        )]

    def __str__(self):
        return f"{self.fellow} — {self.availability_request.title} (submitted)"


class MeetingAvailability(models.Model):
    availability_request = models.ForeignKey(
        AvailabilityRequest,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='availability_slots'
    )
    fellow = models.ForeignKey(Fellow, on_delete=models.CASCADE, related_name='availability_slots')
    date = models.DateField(null=True, blank=True)
    day_of_week = models.PositiveSmallIntegerField(null=True, blank=True)
    hour = models.PositiveSmallIntegerField()
    is_available = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        if self.date and self.day_of_week is None:
            self.day_of_week = (self.date.weekday() + 1) % 7
        super().save(*args, **kwargs)

    def __str__(self):
        if self.date:
            return f"{self.fellow} — {self.date} {self.hour}:00 ({'Free' if self.is_available else 'Busy'})"
        days = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
        dow = self.day_of_week if self.day_of_week is not None else 0
        return f"{self.fellow} — {days[dow]} {self.hour}:00"

    class Meta:
        ordering = ['date', 'day_of_week', 'hour']
        constraints = [
            models.UniqueConstraint(
                fields=['availability_request', 'fellow', 'date', 'hour'],
                name='unique_availability_request_slot'
            ),
            models.UniqueConstraint(
                fields=['fellow', 'day_of_week', 'hour'],
                condition=models.Q(availability_request__isnull=True),
                name='unique_legacy_availability_slot'
            )
        ]


class Badge(models.Model):
    class TriggerType(models.TextChoices):
        TASK_COUNT = 'task_count', 'Completed Task Count'
        PROJECT_PHASE = 'project_phase', 'Project Phase Reached'
        AVAILABILITY = 'availability', 'Meeting Availability Synced'
        MANUAL = 'manual', 'Manual / Admin Awarded'
        ATTENDANCE = 'attendance', 'First confirmed meeting attended'
        COMPLETION = 'completion', 'Specific UNbound assignment completed'
        APPROVAL = 'approval', 'Specific UNbound assignment approved'
        EVIDENCE = 'evidence', 'Evidence approved by a coordinator'
        NOMINATION = 'nomination', 'Peer nomination approved by a coordinator'

    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=100, unique=True, blank=True)
    description = models.TextField()
    color = models.CharField(max_length=20, default='#00B4D8')
    icon_class = models.CharField(max_length=50, default='fa-award')
    artwork = models.CharField(max_length=20, choices=BadgeArtwork, blank=True)
    icon_png = models.BinaryField(blank=True, default=bytes)
    order = models.PositiveIntegerField(default=0)
    related_task = models.ForeignKey(
        Task, blank=True, null=True, on_delete=models.SET_NULL, related_name='+',
        limit_choices_to={'source': Task.Source.UNBOUND},
        help_text='Fellows see the link when they can access this task. For a bulk publication, choose its assignment below.',
    )
    related_assignment = models.ForeignKey(
        BulkTaskAssignment, blank=True, null=True, on_delete=models.SET_NULL, related_name='+',
        help_text='Choose a bulk assignment to link each fellow to their own task.',
    )
    related_url = models.URLField(
        'Related resource URL', blank=True, db_default='', max_length=2048, validators=[validate_resource_url],
        help_text='Use an HTTPS link. Fellows can see the link even while the badge is locked.',
    )

    trigger_type = models.CharField(max_length=20, choices=TriggerType.choices, default=TriggerType.MANUAL)
    required_task_count = models.PositiveIntegerField(default=0, help_text="Number of completed tasks required to unlock.")
    required_phase = models.CharField(max_length=50, blank=True, help_text="Phase required for a project-phase award.")
    xp_reward = models.PositiveIntegerField(default=100, help_text="XP awarded when badge is earned.")
    instructions = models.CharField(
        max_length=300, blank=True, default='', db_default='',
        help_text='Optional instructions for fellows, such as which evidence to submit.',
    )

    def clean(self):
        super().clean()
        if sum(bool(destination) for destination in (self.related_task_id, self.related_assignment_id, self.related_url)) > 1:
            raise ValidationError('Choose one badge destination: a task, a bulk assignment, or a resource URL.')
        if self.trigger_type in (self.TriggerType.COMPLETION, self.TriggerType.APPROVAL):
            if not (self.related_task_id or self.related_assignment_id):
                raise ValidationError('Select the UNbound task or bulk assignment that earns this badge.')
            if self.related_task_id and (
                self.related_task.source != Task.Source.UNBOUND or self.related_task.availability_request_id
            ):
                raise ValidationError('Select a regular UNbound assignment. Polls use the availability rule.')

    def display_description_and_url(self):
        """Show a plain HTTPS link at the end of a legacy description as a resource."""
        description = self.description
        url = self.related_url
        if self.related_task_id or self.related_assignment_id:
            return description, url
        parts = description.strip().rsplit(maxsplit=1)
        if parts and parts[-1].startswith('https://') and (not url or url == parts[-1]):
            try:
                URLValidator(schemes=['https'])(parts[-1])
                validate_resource_url(parts[-1])
            except ValidationError:
                pass
            else:
                prefix = parts[0].rstrip(':').rstrip() if len(parts) == 2 else ''
                return prefix, parts[-1]
        return description, url

    def __str__(self):
        return self.name

    class Meta:
        ordering = ['order']
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(related_task__isnull=True, related_assignment__isnull=True)
                    | models.Q(related_task__isnull=True, related_url='')
                    | models.Q(related_assignment__isnull=True, related_url='')
                ),
                name='badge_at_most_one_destination',
            ),
        ]


class FellowBadge(models.Model):
    fellow = models.ForeignKey(Fellow, on_delete=models.CASCADE, related_name='badges')
    badge = models.ForeignKey('Badge', on_delete=models.CASCADE, related_name='fellow_badges')
    earned = models.BooleanField(default=False)
    progress = models.PositiveIntegerField(default=0)
    earned_at = models.DateTimeField(null=True, blank=True)
    announced = models.BooleanField(default=False, db_default=False, editable=False)
    feedback = models.CharField(max_length=500, blank=True, default='', db_default='',
                                help_text='Shown to the fellow when awarded.')

    def save(self, *args, **kwargs):
        if self.earned:
            self.earned_at = self.earned_at or timezone.now()
            self.progress = 100
        else:
            self.earned_at = None
            self.announced = False
            self.feedback = ''
        if kwargs.get('update_fields') and 'earned' in kwargs['update_fields']:
            kwargs['update_fields'] = set(kwargs['update_fields']) | {'earned_at', 'progress', 'announced', 'feedback'}
        super().save(*args, **kwargs)

    def __str__(self):
        status = "✓ Earned" if self.earned else f"{self.progress}%"
        return f"{self.fellow} — {self.badge.name} [{status}]"

    class Meta:
        unique_together = ['fellow', 'badge']


class MeetingAttendance(models.Model):
    meeting = models.ForeignKey(ConfirmedMeeting, on_delete=models.CASCADE, related_name='attendance')
    fellow = models.ForeignKey(Fellow, on_delete=models.CASCADE, related_name='attendance')
    present = models.BooleanField()
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    recorded_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['meeting', 'fellow'], name='one_meeting_attendance_per_fellow'),
        ]


class BadgeReview(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending review'
        APPROVED = 'approved', 'Approved'
        RETURNED = 'returned', 'Changes requested'
        CLOSED = 'closed', 'Closed'

    badge = models.ForeignKey(Badge, on_delete=models.CASCADE, related_name='reviews')
    kind = models.CharField(max_length=20, choices=Badge.TriggerType.choices)
    task = models.ForeignKey(Task, null=True, on_delete=models.SET_NULL, related_name='badge_reviews')
    # Capture who did the work. A later transfer must never add a new participant.
    candidates = models.ManyToManyField(Fellow, related_name='badge_reviews')
    recipients = models.ManyToManyField(Fellow, related_name='+')
    submitted_by = models.ForeignKey(Fellow, null=True, on_delete=models.SET_NULL, related_name='+')
    note = models.CharField(max_length=1000, blank=True)
    evidence_url = models.URLField(max_length=2048, blank=True, validators=[validate_resource_url])
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    feedback = models.CharField(max_length=500, blank=True)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    decided_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [
            models.UniqueConstraint(fields=['badge', 'task'], condition=models.Q(status='pending'),
                                    name='one_pending_review_per_badge_task'),
        ]

    def __str__(self):
        return f'{self.badge} · {self.get_status_display()}'


class ReminderBatch(models.Model):
    import uuid
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    queued_at = models.DateTimeField(null=True, blank=True)


class ReminderDelivery(models.Model):
    batch = models.ForeignKey(ReminderBatch, on_delete=models.CASCADE, related_name='deliveries')
    fellow = models.ForeignKey(Fellow, on_delete=models.CASCADE)
    email = models.EmailField()
    body = models.TextField()
    state = models.CharField(max_length=12, default='draft', choices=[(s, s.title()) for s in ('draft', 'queued', 'sending', 'sent', 'previewed', 'failed')])
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['batch', 'fellow'], name='unique_reminder_batch_fellow')]

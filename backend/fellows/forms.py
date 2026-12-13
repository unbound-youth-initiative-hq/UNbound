from datetime import date
from io import BytesIO
from uuid import uuid4
from urllib.parse import parse_qs, urlsplit

from django import forms
from django.core import signing
from django.db.models import Count, Max, Q
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from .artwork import TASK_ICONS
from .models import (
    AvailabilityRequest, Badge, Chapter, Cohort, CohortDriveLink, ConfirmedMeeting, Fellow,
    InviteCode, SDG, SharedDriveResource, TaskAttachment, validate_resource_url,
)
from .meeting_timezones import meeting_timezone_choices
from .task_assignments import active_fellows


class TaskIconSelect(forms.Select):
    class Media:
        css = {'all': ('https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.1/css/all.min.css',)}
        js = ('admin-task-icon.js',)

    def __init__(self):
        super().__init__(attrs={'data-task-icon': ''})


class TaskIconField(forms.ChoiceField):
    def __init__(self):
        super().__init__(choices=[('', 'Automatic'), *TASK_ICONS], required=False, widget=TaskIconSelect())

    def set_current_value(self, value, *, team):
        if value and value not in dict(TASK_ICONS):
            # Keep existing artwork available when editing older records.
            self.choices = [*self.choices, (value, 'Current icon (legacy)')]
        self.widget.attrs['data-default-icon'] = 'fa-pen-to-square' if team else 'fa-check'


def validate_custom_code(value, exclude=None):
    code = value.strip().upper()
    if len(code) > 50 or not code.isascii() or any(ch.isspace() for ch in code):
        raise forms.ValidationError('Use up to 50 letters, numbers or symbols without spaces.')
    if InviteCode.objects.exclude(pk=exclude).filter(code__iexact=code).exists():
        raise forms.ValidationError('An invitation already uses this code.')
    return code


class InviteEditForm(forms.ModelForm):
    class Meta:
        model = InviteCode
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['cohort'].queryset = Cohort.objects.filter(Q(is_active=True) | Q(pk=self.instance.cohort_id))
        self.fields['max_uses'].widget.attrs['min'] = 1

    def clean_code(self):
        return validate_custom_code(self.cleaned_data['code'], self.instance.pk)

    def clean(self):
        data = super().clean()
        uses = data.get('max_uses')
        if uses is not None and (uses < 1 or uses < self.instance.times_used):
            self.add_error('max_uses', 'Allow at least one use and at least as many as have already been claimed.')
        if data.get('is_active'):
            if data.get('cohort') and not data['cohort'].is_active:
                self.add_error('cohort', 'Choose an active cohort or disable the code.')
            if data.get('expires_at') and data['expires_at'] <= timezone.now():
                self.add_error('expires_at', 'Choose a future expiration or disable the code.')
            if uses and self.instance.times_used >= uses:
                self.add_error('max_uses', 'This code has no uses left. Disable it or increase the limit.')
        return data


class InviteBatchForm(forms.Form):
    submission_id = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4, required=False)
    role = forms.ChoiceField(choices=Fellow.Role.choices, initial=Fellow.Role.FELLOW, required=False)
    max_uses = forms.IntegerField(initial=1, min_value=1, required=False, label='Uses per code')
    code = forms.CharField(required=False, max_length=50, label='Custom code',
                           help_text='For a single code only. Leave blank to generate a random code.')
    expires_at = forms.DateTimeField(
        required=False, label='Expires at (Monterrey)', widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}),
    )

    audience = forms.ChoiceField(
        choices=[('', 'Choose an audience'), ('cohort', 'A specific cohort'), ('unassigned', 'Unassigned fellows')],
    )
    cohort = forms.ModelChoiceField(queryset=Cohort.objects.filter(is_active=True), required=False)
    count = forms.IntegerField(
        label='Number of codes', initial=1, required=False, min_value=1, max_value=100,
        help_text='Generate up to 100 codes. Each is single-use unless you change the limit.',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.is_bound and self.data.get(self.add_prefix('audience')) == 'unassigned':
            self.data = self.data.copy()
            self.data.pop(self.add_prefix('cohort'), None)

    def clean(self):
        data = super().clean()
        if data.get('audience') == 'cohort' and 'cohort' in data and data['cohort'] is None:
            self.add_error('cohort', 'Choose an active cohort.')
        elif data.get('audience') == 'unassigned':
            data['cohort'] = None
        data['role'] = data.get('role') or Fellow.Role.FELLOW
        data['max_uses'] = data.get('max_uses') or 1
        if data.get('code') and data.get('count') != 1:
            self.add_error('code', 'Generate one invitation to use a custom code.')
        if data.get('expires_at') and data['expires_at'] <= timezone.now():
            self.add_error('expires_at', 'Choose a future expiration.')
        return data

    def clean_count(self):
        return self.cleaned_data['count'] or 1


class AvailabilityRequestAdminForm(forms.ModelForm):
    audience = forms.ChoiceField(
        choices=[('', 'Choose recipients'), ('cohort', 'One cohort'), ('all', 'All fellows')],
        label='Audience',
    )
    confirm_retarget = forms.BooleanField(
        required=False, label='Apply this audience change and retain previous responses in history',
    )
    audience_snapshot = forms.CharField(required=False, widget=forms.HiddenInput)
    selected_dates = forms.CharField(
        required=False, label='Specific dates',
        widget=forms.Textarea(attrs={'rows': 4, 'placeholder': '2026-12-01\n2026-12-04'}),
        help_text='Enter dates as YYYY-MM-DD, one per line. This list sets the earliest and latest dates. '
                  'Leave it blank to include every day in the range below.',
    )
    reset_snapshot = forms.CharField(required=False, widget=forms.HiddenInput)
    confirm_response_reset = forms.BooleanField(
        required=False, label='Reset existing availability if I change the meeting window',
        help_text='The saved responses will be cleared and linked tasks will reopen. To preserve them, create a new poll instead.',
    )
    snapshot_salt = 'whenbound-window-reset'
    window_fields = AvailabilityRequest.window_fields

    class Meta:
        model = AvailabilityRequest
        fields = '__all__'
        labels = {
            'start_date': 'Earliest meeting date',
            'end_date': 'Latest meeting date',
            'start_hour': 'First selectable hour',
            'end_hour': 'End hour (exclusive)',
            'deadline': 'Respond by',
        }
        widgets = {
            'start_date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'end_date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        poll = self.instance
        # Older forms provided an explicit cohort or checkbox without the new selector.
        if self.is_bound and self.add_prefix('audience') not in self.data:
            self.data = self.data.copy()
            self.data[self.add_prefix('audience')] = (
                'all' if self.data.get('assign_to_all') else 'cohort' if self.data.get('cohort') else ''
            )
        if poll.pk:
            self.initial['audience'] = 'all' if poll.assign_to_all or not poll.cohort_id else 'cohort'
            if self.initial['audience'] == 'all':
                self.initial['cohort'] = None
        self.fields['cohort'].queryset = Cohort.objects.filter(Q(is_active=True) | Q(pk=poll.cohort_id))
        self.fields['cohort'].help_text = 'Only active fellows in this cohort will receive a task.'
        self.fields['start_date'].required = self.fields['end_date'].required = False
        self.initial['selected_dates'] = '\n'.join(self.initial.get('selected_dates') or [])
        if self.instance.pk and not self.is_bound:
            snapshot = self.response_snapshot()
            self.initial['reset_snapshot'] = signing.dumps(snapshot, salt=self.snapshot_salt)
            self.set_reset_help(snapshot)

    def check_retarget(self, data, old, new):
        from .coordinator import member_name
        fellows = active_fellows().select_related('user')
        before = {f.pk: member_name(f) for f in fellows if not old or f.cohort_id == old}
        after = {f.pk: member_name(f) for f in fellows if not new or f.cohort_id == new}
        snapshot = [self.instance.pk, old, new, sorted(before), sorted(after)]
        try:
            saved = signing.loads(data.get('audience_snapshot') or '', salt='poll-audience')
        except signing.BadSignature:
            saved = None
        if data.get('confirm_retarget') and saved == snapshot:
            return
        self.data = self.data.copy()
        self.data['audience_snapshot'] = signing.dumps(snapshot, salt='poll-audience', compress=True)
        self.data.pop('confirm_retarget', None)
        added = ', '.join(after[k] for k in sorted(after.keys() - before.keys())) or 'none'
        removed = ', '.join(before[k] for k in sorted(before.keys() - after.keys())) or 'none'
        self.add_error('confirm_retarget', f'Review the change. Added — {added}. Removed — {removed}.')

    def response_snapshot(self):
        submissions = self.instance.submissions.aggregate(count=Count('pk'), latest=Max('submitted_at'))
        slots = self.instance.availability_slots.aggregate(count=Count('pk'), last_id=Max('pk'))
        return [
            self.instance.pk, *[str(getattr(self.instance, field)) for field in self.window_fields],
            submissions['count'], str(submissions['latest']), slots['count'], slots['last_id'],
        ]

    def set_reset_help(self, snapshot):
        response_count = snapshot[-4]
        help_text = self.fields['confirm_response_reset'].help_text
        self.fields['confirm_response_reset'].help_text = f'{response_count} submitted so far. {help_text}'

    def clean(self):
        data = super().clean()
        audience, cohort = data.get('audience'), data.get('cohort')
        if audience == 'all' and cohort:
            self.add_error('cohort', 'Clear the cohort before selecting all fellows.')
        elif audience == 'cohort' and (not cohort or self.data.get('assign_to_all')):
            self.add_error('cohort', 'Choose one cohort only.')
        elif audience == 'cohort' and cohort and not cohort.is_active and data.get('is_active'):
            self.add_error('cohort', 'Choose an active cohort or keep this poll inactive.')
        elif audience and 'cohort' in data:
            poll = self.instance
            old = None if poll.assign_to_all else poll.cohort_id
            new = cohort.pk if cohort else None
            if poll.pk and old != new:
                self.check_retarget(data, old, new)
            poll.assign_to_all = audience == 'all'
            # Also support this ModelForm outside the Admin fieldsets.
            if 'assign_to_all' in data:
                data['assign_to_all'] = poll.assign_to_all
        try:
            dates = sorted({date.fromisoformat(value) for value in data.get('selected_dates', '').split()})
        except ValueError:
            self.add_error('selected_dates', 'Enter a valid date on each line using YYYY-MM-DD.')
            return data
        data['selected_dates'] = [day.isoformat() for day in dates]
        if dates:
            data['start_date'], data['end_date'] = dates[0], dates[-1]
        else:
            for key in ('start_date', 'end_date'):
                if not data.get(key) and key not in self.errors:
                    self.add_error(key, 'Enter a date for the range or list specific dates above.')
        if self.errors or not self.instance.pk or all(
            data.get(field) == getattr(self.instance, field) for field in self.window_fields
        ):
            return data
        snapshot = self.response_snapshot()
        if not (snapshot[-4] or snapshot[-2]):
            return data
        try:
            confirmed_snapshot = signing.loads(data.get('reset_snapshot') or '', salt=self.snapshot_salt)
        except signing.BadSignature:
            confirmed_snapshot = None
        if data.get('confirm_response_reset') and confirmed_snapshot == snapshot:
            return data
        self.set_reset_help(snapshot)
        # Retain entered dates but require a fresh acknowledgment of the current responses.
        self.data = self.data.copy()
        self.data[self.add_prefix('reset_snapshot')] = signing.dumps(snapshot, salt=self.snapshot_salt)
        self.data.pop(self.add_prefix('confirm_response_reset'), None)
        self.add_error('confirm_response_reset', 'Review the current response count and confirm the reset to change the window.')
        return data


class DrivePinForm(forms.ModelForm):
    class Meta:
        model = CohortDriveLink
        fields = ['title', 'url']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'input-field'}),
            'url': forms.URLInput(attrs={'class': 'input-field', 'placeholder': 'https://drive.google.com/…'}),
        }

    def clean_url(self):
        url = self.cleaned_data['url']
        parts = urlsplit(url)
        if parts.netloc in {'drive.google.com', 'docs.google.com'}:
            if CohortDriveLink(url=url).kind in {'Folder', 'File', 'Form'}:
                return url
            if parts.netloc == 'drive.google.com' and parts.path == '/open' and parse_qs(parts.query).get('id'):
                return url
        raise forms.ValidationError('Paste the sharing link for a Google Drive file or folder.')


class CohortLinkForm(forms.ModelForm):
    confirm_duplicate = forms.BooleanField(required=False, label='Keep another copy of this cohort link')

    class Meta:
        model = CohortDriveLink
        fields = '__all__'

    def clean(self):
        data = super().clean()
        team = data.get('cohort')
        team_id = team.pk if team else self.instance.cohort_id
        if (team_id and data.get('url') and data.get('is_published') and not data.get('confirm_duplicate')
                and set(self.changed_data) & {'cohort', 'url', 'is_published'}):
            same = CohortDriveLink.objects.filter(
                cohort_id=team_id, url=data['url'], is_published=True,
            ).exclude(pk=self.instance.pk)
            if same.exists() or SharedDriveResource.visible_in(team_id).filter(url=data['url']).exists():
                self.add_error('confirm_duplicate', 'This cohort already has the link. Check the current card before adding another.')
        return data


class SharedDriveResourceForm(forms.ModelForm):
    confirm_expansion = forms.BooleanField(required=False, label='Share with the additional cohorts')
    confirm_duplicate = forms.BooleanField(required=False, label='Publish this link again for the same audience')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['cohorts'].queryset = Cohort.objects.filter(
            Q(is_active=True) | Q(shared_drive_resources=self.instance.pk) if self.instance.pk else Q(is_active=True)
        ).distinct()
        self.fields['audience'].help_text = 'All cohorts excludes unassigned fellows and inactive cohorts.'
        if self.is_bound and self.data.get(self.add_prefix('audience')) == 'all':
            self.data = self.data.copy()
            self.data.pop(self.add_prefix('cohorts'), None)

    class Meta:
        model = SharedDriveResource
        fields = [
            'title', 'url', 'description', 'resource_type_override', 'resource_icon_override',
            'audience', 'cohorts', 'is_published', 'publish_at', 'unpublish_at',
        ]

    def clean(self):
        cleaned = super().clean()
        audience = cleaned.get('audience')
        if audience == SharedDriveResource.Audience.SELECTED and 'cohorts' in cleaned and not cleaned['cohorts']:
            self.add_error('cohorts', 'Choose at least one cohort for this resource.')
        elif audience == SharedDriveResource.Audience.ALL and 'cohorts' in cleaned:
            cleaned['cohorts'] = []
        if (self.instance.pk and self.instance.is_published and cleaned.get('is_published')
                and self.instance.audience == 'selected' and not cleaned.get('confirm_expansion')):
            if audience == 'all':
                self.add_error('confirm_expansion', 'This will also reach other active cohorts and future cohorts.')
            elif audience == 'selected' and cleaned.get('cohorts'):
                added = cleaned['cohorts'].exclude(pk__in=self.instance.cohorts.all())
                if added:
                    names = ', '.join(str(team) for team in added)
                    self.add_error('confirm_expansion', f'Additional cohorts will see this link — {names}.')
        start, end = cleaned.get('publish_at'), cleaned.get('unpublish_at')
        if start and end and end <= start:
            self.add_error('unpublish_at', 'End publication after the start time.')
        if (cleaned.get('url') and cleaned.get('is_published') and not cleaned.get('confirm_duplicate')
                and set(self.changed_data) & {'url', 'audience', 'cohorts', 'is_published', 'publish_at', 'unpublish_at'}):
            same = SharedDriveResource.objects.filter(url=cleaned['url'], is_published=True).exclude(pk=self.instance.pk)
            pins = CohortDriveLink.objects.filter(url=cleaned['url'], is_published=True, cohort__is_active=True)
            if audience == 'selected':
                selected = cleaned.get('cohorts') or []
                same = same.filter(Q(audience='all') | Q(cohorts__in=selected))
                pins = pins.filter(cohort__in=selected)
            if end:
                same = same.filter(Q(publish_at=None) | Q(publish_at__lt=end))
            same = same.filter(Q(unpublish_at=None) | Q(unpublish_at__gt=start or timezone.now()))
            if same.exists() or pins.exists():
                self.add_error('confirm_duplicate', 'Some recipients already have this link. Review it before publishing twice.')
        return cleaned


class TaskAttachmentForm(forms.ModelForm):
    class Meta:
        model = TaskAttachment
        fields = ['title', 'url', 'description', 'resource_type_override', 'resource_icon_override']
        widgets = {'description': forms.Textarea(attrs={'rows': 2})}


class ColorForm(forms.ModelForm):
    color = forms.RegexField(
        regex=r'^#[a-fA-F0-9]{6}$', initial='#00B4D8', max_length=7,
        error_messages={'invalid': 'Choose a color or enter six hexadecimal digits after #.'},
    )


class MilestoneSubmissionForm(forms.Form):
    note = forms.CharField(max_length=1000)
    evidence_url = forms.CharField(required=False, max_length=2048, validators=[validate_resource_url])
    code = forms.CharField(required=False, max_length=200)

    def clean_evidence_url(self):
        from django.core.validators import URLValidator
        url = self.cleaned_data['evidence_url']
        if url:
            URLValidator(schemes=['https'])(url)
        return url


class BadgeAdminForm(ColorForm):
    required_task_count = forms.IntegerField(required=False, min_value=0, initial=0, label='Completed tasks required')
    custom_icon = forms.FileField(required=False, help_text=(
        'Optional PNG, JPEG or WebP, up to 2 MB and 2048 × 2048 pixels. '
        'An uploaded icon takes priority over the artwork selection.'
    ))
    remove_custom_icon = forms.BooleanField(required=False, label='Remove uploaded icon')

    class Meta:
        model = Badge
        fields = '__all__'

    def clean(self):
        data = super().clean()
        trigger = data.get('trigger_type')
        if trigger == Badge.TriggerType.PROJECT_PHASE and not data.get('required_phase'):
            self.add_error('required_phase', 'Choose the phase that earns this badge.')
        if trigger == Badge.TriggerType.TASK_COUNT and not data.get('required_task_count'):
            self.add_error('required_task_count', 'Require at least one completed task.')
        if trigger != Badge.TriggerType.PROJECT_PHASE:
            data['required_phase'] = ''
        if trigger != Badge.TriggerType.TASK_COUNT:
            data['required_task_count'] = 0
        return data

    def clean_custom_icon(self):
        upload = self.cleaned_data['custom_icon']
        if not upload:
            return None
        if upload.size > 2 * 1024 * 1024:
            raise forms.ValidationError('Choose an image no larger than 2 MB.')
        try:
            with Image.open(upload, formats=('PNG', 'JPEG', 'WEBP')) as image:
                if max(image.size) > 2048:
                    raise forms.ValidationError('Choose an image no larger than 2048 × 2048 pixels.')
                image.thumbnail((192, 192), Image.Resampling.LANCZOS)
                pixels = image.convert('RGBA')
                pixels.info.clear()
                output = BytesIO()
                pixels.save(output, 'PNG')
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as error:
            raise forms.ValidationError('Choose a readable PNG, JPEG or WebP image.') from error
        return output.getvalue()

    def save(self, commit=True):
        image = self.cleaned_data['custom_icon']
        if image or self.cleaned_data['remove_custom_icon']:
            self.instance.icon_png = image or b''
        return super().save(commit=commit)


class MeetingForm(forms.ModelForm):
    confirm_overlap = forms.BooleanField(required=False, label='Publish despite this overlap')

    class Meta:
        model = ConfirmedMeeting
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['cohort'].queryset = Cohort.objects.filter(Q(is_active=True) | Q(pk=self.instance.cohort_id))

    def clean(self):
        data = super().clean()
        start, end = data.get('starts_at'), data.get('ends_at')
        if self.instance.pk and 'cohort' in self.changed_data and self.instance.attendance.exists():
            self.add_error('cohort', 'Attendance has been recorded. Create a new meeting for another cohort.')
        if start and end and start < end and data.get('cohort') and data.get('is_published') and not data.get('confirm_overlap'):
            conflict = ConfirmedMeeting.objects.filter(
                cohort=data['cohort'], is_published=True, starts_at__lt=end, ends_at__gt=start,
            ).exclude(pk=self.instance.pk).first()
            if conflict:
                self.add_error('confirm_overlap', f'Overlaps with {conflict.title}. Change the time or confirm both meetings.')
        return data


class ChapterForm(forms.ModelForm):
    timezone = forms.ChoiceField(choices=meeting_timezone_choices, initial='America/Monterrey')

    class Meta:
        model = Chapter
        fields = '__all__'


class GoalForm(ColorForm):
    code = forms.IntegerField(min_value=1, max_value=17, label='UN goal number')

    class Meta:
        model = SDG
        fields = '__all__'


class CohortForm(forms.ModelForm):
    confirm_archive = forms.BooleanField(required=False, label='Archive this cohort and disable its remaining invitation codes')

    class Meta:
        model = Cohort
        fields = '__all__'
        help_texts = {'is_active': 'Clear to archive this cohort. You will review the impact before saving.'}

    def clean(self):
        data = super().clean()
        cohort = self.instance
        if cohort.pk and cohort.is_active and not data.get('is_active') and not data.get('confirm_archive'):
            from .coordinator import incomplete_tasks, task_cohort
            from .models import Task
            invites = InviteCode.available().filter(cohort=cohort).count()
            open_work = incomplete_tasks(Task.objects.filter(task_cohort(cohort))).count()
            polls = AvailabilityRequest.objects.filter(is_active=True).filter(
                Q(assign_to_all=True) | Q(cohort=cohort) | Q(cohort=None)
            ).count()
            self.add_error('confirm_archive', (
                f'Review {invites} available codes, {open_work} unfinished registrations and {polls} active polls. '
                'Archiving disables outstanding codes, pauses new distribution and hides shared resources and polls. '
                'Existing non-poll tasks and progress are retained.'
            ))
        return data


class RosterActionForm(forms.Form):
    feedback = forms.CharField(required=False, max_length=500, label='Message for new recipients',
                               widget=forms.Textarea(attrs={'rows': 2}))
    cohort = forms.ModelChoiceField(queryset=Cohort.objects.filter(is_active=True), required=False)
    badges = forms.ModelMultipleChoiceField(
        queryset=Badge.objects.filter(trigger_type__in=[
            Badge.TriggerType.MANUAL, Badge.TriggerType.EVIDENCE, Badge.TriggerType.ATTENDANCE,
            Badge.TriggerType.NOMINATION,
        ]).defer('icon_png'),
        required=False, widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, award=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.pop('cohort' if award else 'badges')
        if not award:
            self.fields.pop('feedback')
        self.fields['badges' if award else 'cohort'].required = True

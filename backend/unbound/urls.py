from django.contrib import admin
from django.urls import path, include
from rest_framework.routers import DefaultRouter
from django.views.generic import RedirectView
from django.contrib.auth.views import LogoutView
from fellows import views

router = DefaultRouter()
router.register(r'tasks', views.TaskViewSet, basename='task')
router.register(r'meetings', views.MeetingAvailabilityViewSet, basename='meeting')

urlpatterns = [
    path('readyz', views.portal_ready, name='portal-ready'),
    path('favicon.ico', RedirectView.as_view(url='/static/favicon-light.png')),
    path('admin/logout/', LogoutView.as_view(next_page='/admin/login/'), name='admin-logout'),
    path('admin/', admin.site.urls),
    path('accounts/register/', views.register_code_view, name='register_code'),
    path('accounts/', include('allauth.urls')),
    
    # API Endpoints
    path('api/google/account/', views.GoogleAccountView.as_view(), name='google-account'),
    path('api/google/calendar/', views.GoogleCalendarEventsView.as_view(), name='google-calendar-events'),
    path('api/google/drive/', views.GoogleDrivePersonalFilesView.as_view(), name='google-drive-files'),
    path('api/google-drive/personal-files/', views.GoogleDrivePersonalFilesView.as_view(), name='google-drive-personal'),
    path('api/google-drive/shared-files/', views.GoogleDriveSharedFilesView.as_view(), name='google-drive-shared'),
    path('api/google-drive/folders/', views.GoogleDriveFoldersView.as_view(), name='google-drive-folders'),
    path('api/google-drive/set-folder/', views.GoogleDriveSetFolderView.as_view(), name='google-drive-set-folder'),
    path('api/google/tasks/', views.GoogleTasksView.as_view(), name='google-tasks'),
    path('api/google/tasks/<str:task_id>/', views.GoogleTaskDetailView.as_view(), name='google-task-detail'),
    path('api/badges/', views.BadgesAPIView.as_view(), name='badges-api'),
    path('api/badges/celebrate/', views.BadgeCelebrationView.as_view(), name='badge-celebration'),
    path('api/badges/<int:pk>/submit/', views.BadgeSubmissionView.as_view(), name='badge-submit'),
    path('api/cohort/sdgs/', views.CohortSDGsAPIView.as_view(), name='cohort-sdgs-api'),
    path('api/', include(router.urls)),
    
    # UNbound custom views
    path('', RedirectView.as_view(url='/dashboard/', permanent=False), name='index'),
    path('dashboard/', views.dashboard_view, name='dashboard'),
    path('dashboard/badges/<int:pk>/icon.png', views.badge_icon, name='badge-icon'),
    path('dashboard/drive/', views.dashboard_view, {'drive': True}, name='dashboard-drive'),
    path('dashboard/drive/pins/<int:pk>/remove/', views.remove_drive_pin, name='remove-drive-pin'),
    path('dashboard/meetings/<int:pk>/calendar.ics', views.download_meeting, name='meeting-calendar'),

    path('api/dashboard/overview/', views.DashboardOverviewAPIView.as_view(), name='dashboard-overview-api'),
    path('api/dashboard/preferences/', views.DashboardPreferencesAPIView.as_view(), name='dashboard-preferences-api'),
]

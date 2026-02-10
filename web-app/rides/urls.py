from django.urls import path
from . import views

urlpatterns = [
    # 注册接口: http://127.0.0.1:8000/api/register/
    # Method: POST
    path('api/register/', views.register_api, name='register_api'),

    # 登录接口: POST /api/login/
    path('api/login/', views.login_api, name='login_api'),

    # 登出接口: POST /api/logout/
    path('api/logout/', views.logout_api, name='logout_api'),

    # 登录状态检查: GET /api/auth/status/
    path('api/auth/status/', views.auth_status_api, name='auth_status_api'),
    
    path('api/user/update/', views.user_profile_update_api, name='user_update'),

    # Email test/status endpoint (auth required)
    path('api/email/test/', views.email_test_api, name='email_test_api'),

    # 司机资料: POST(create) / PUT(update) /api/driver/
    path('api/driver/', views.driver_profile_api, name='driver_profile_api'),

    # Special requests options dropdown
    path('api/special-requests/', views.special_requests_options_api, name='special_requests_options_api'),

    # Ride collection
    path('api/rides/', views.rides_collection_api, name='rides_collection_api'),

    # My rides
    path('api/my-rides/', views.my_rides_api, name='my_rides_api'),

    # Search open rides
    path('api/rides/search/', views.rides_search_api, name='rides_search_api'),

    # Ride detail / edit
    path('api/rides/<int:ride_id>/', views.ride_detail_api, name='ride_detail_api'),

    # Ride actions
    path('api/rides/<int:ride_id>/join/', views.join_ride_api, name='join_ride_api'),
    path('api/rides/<int:ride_id>/leave/', views.leave_ride_api, name='leave_ride_api'),
    path('api/rides/<int:ride_id>/sharer/party-size/', views.update_sharer_party_size_api, name='update_sharer_party_size_api'),
    path('api/rides/<int:ride_id>/claim/', views.claim_ride_api, name='claim_ride_api'),
    path('api/rides/<int:ride_id>/cancel/', views.cancel_ride_api, name='cancel_ride_api'),
    path('api/rides/<int:ride_id>/complete/', views.complete_ride_api, name='complete_ride_api'),
]
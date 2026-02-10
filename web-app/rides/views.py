from datetime import timezone as dt_timezone
import json
import logging
import os
from django.conf import settings
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_exempt

from .models import Driver, Ride, RideSharer


logger = logging.getLogger(__name__)


_ALLOWED_VEHICLE_TYPES = {
    'REGULAR',
    'LARGE',
    'PREMIUM',
}

_VEHICLE_TYPE_CAPACITY = {
    'REGULAR': 4,
    'LARGE': 6,
    'PREMIUM': 6,
}


_SPECIAL_REQUEST_OPTIONS = [
    {'value': 'Large trunk space', 'label': 'Large trunk space'},
    {'value': 'Wheelchair accessible', 'label': 'Wheelchair accessible'},
    {'value': 'Child seat', 'label': 'Child seat'},
    {'value': 'Pet friendly', 'label': 'Pet friendly'},
    {'value': 'Extra legroom', 'label': 'Extra legroom'},
]


def _normalize_vehicle_type(raw_value):
    if raw_value is None:
        return None
    value = str(raw_value).strip()
    if not value:
        return None
    key = value.upper()
    if key not in _ALLOWED_VEHICLE_TYPES:
        raise ValueError(
            f"Invalid vehicle_type. Allowed: {', '.join(sorted(_ALLOWED_VEHICLE_TYPES))}"
        )
    return key


def _vehicle_capacity(vehicle_type: str | None) -> int | None:
    if not vehicle_type:
        return None

    key = str(vehicle_type).strip().upper()
    return _VEHICLE_TYPE_CAPACITY.get(key)


def _split_special_requests(raw_value):
    """Accept comma-delimited strings ("a, b"), lists, or None; return a cleaned list."""
    if raw_value is None:
        return []

    if isinstance(raw_value, (list, tuple)):
        items = raw_value
    else:
        items = str(raw_value).split(',')

    cleaned = []
    for item in items:
        value = (str(item) if item is not None else '').strip()
        if value:
            cleaned.append(value)
    return cleaned


def _special_request_set(raw_value):
    return {v.strip().lower() for v in _split_special_requests(raw_value) if v.strip()}


def _json_response(*, success: bool, message: str, data=None, status: int = 200):
    return JsonResponse(
        {
            'success': bool(success),
            'message': message,
            'data': data,
        },
        status=status,
    )


def _json_ok(data=None, *, message: str = 'success', status: int = 200):
    return _json_response(success=True, message=message, data=data, status=status)


def _json_error(message: str, *, status: int = 400, data=None):
    return _json_response(success=False, message=message, data=data, status=status)


def _parse_json_body(request):
    if not request.body:
        return {}
    try:
        return json.loads(request.body)
    except json.JSONDecodeError:
        raise ValueError('Invalid JSON body')


def _require_auth(request):
    if not request.user.is_authenticated:
        return _json_error('Authentication required', status=401)
    return None


def _status_public(status_value: str) -> str:
    return (status_value or '').upper()


def _dt_to_iso(dt):
    if not dt:
        return None
    return dt.astimezone(dt_timezone.utc).isoformat().replace('+00:00', 'Z')


def _parse_arrival_time(raw_value: str):
    dt = parse_datetime(raw_value) if raw_value else None
    if not dt:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone=dt_timezone.utc)
    return dt


def _driver_info(driver_user: User | None):
    if not driver_user:
        return None
    try:
        profile = driver_user.driver_profile
        return {
            'name': driver_user.get_full_name() or driver_user.username,
            'plate': profile.license_plate,
            'vehicle_type': profile.vehicle_type,
            'max_passengers': profile.max_passengers,
            'special_vehicle_info': profile.special_vehicle_info,
        }
    except Driver.DoesNotExist:
        return {
            'name': driver_user.get_full_name() or driver_user.username,
        }


def _send_notification_email(*, subject: str, message: str, recipient_list: list[str]):
    recipients = [e for e in (recipient_list or []) if e]
    if not recipients:
        return
    try:
        send_mail(
            subject=subject,
            message=message,
            from_email=None,
            recipient_list=recipients,
            fail_silently=False,
        )
    except Exception:
        logger.exception('Failed to send email subject=%s recipients=%s', subject, recipients)


@csrf_exempt
def email_test_api(request):
    """GET /api/email/test/ (status) | POST /api/email/test/ (send a test email).

    Safety: requires authentication. By default, only allows sending to the current user's email.
    """
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    if request.method == 'GET':
        return _json_ok(
            {
                'email_backend': getattr(settings, 'EMAIL_BACKEND', None),
                'email_host': getattr(settings, 'EMAIL_HOST', None),
                'email_port': getattr(settings, 'EMAIL_PORT', None),
                'email_host_user': getattr(settings, 'EMAIL_HOST_USER', None),
                'email_use_tls': getattr(settings, 'EMAIL_USE_TLS', None),
                'email_use_ssl': getattr(settings, 'EMAIL_USE_SSL', None),
                'default_from_email': getattr(settings, 'DEFAULT_FROM_EMAIL', None),
                'email_timeout': getattr(settings, 'EMAIL_TIMEOUT', None),
                'has_email_password': bool(getattr(settings, 'EMAIL_HOST_PASSWORD', '')),
                'gmail_api_configured': bool(
                    os.getenv('GMAIL_API_CLIENT_ID')
                    and os.getenv('GMAIL_API_CLIENT_SECRET')
                    and os.getenv('GMAIL_API_REFRESH_TOKEN')
                ),
                'has_gmail_api_client_id': bool(os.getenv('GMAIL_API_CLIENT_ID')),
                'has_gmail_api_client_secret': bool(os.getenv('GMAIL_API_CLIENT_SECRET')),
                'has_gmail_api_refresh_token': bool(os.getenv('GMAIL_API_REFRESH_TOKEN')),
                'gmail_api_sender': os.getenv('GMAIL_API_SENDER', ''),
            },
            message='success',
            status=200,
        )

    if request.method != 'POST':
        return _json_error('Only GET and POST methods allowed', status=405)

    try:
        data = _parse_json_body(request)
    except ValueError as e:
        return _json_error(str(e), status=400)

    to_email = (data.get('to') or request.user.email or '').strip()
    if not to_email:
        return _json_error(
            'No recipient email. Provide "to" in body or set an email on your user.',
            status=400,
        )

    # Avoid becoming an open relay.
    if (to_email or '').lower() != (request.user.email or '').lower() and not request.user.is_superuser:
        return _json_error('Can only send test email to the current user email', status=403)

    subject = (data.get('subject') or 'Test email from Ride App').strip()
    message = data.get('message') or 'If you received this email, SMTP is configured correctly.'

    _send_notification_email(
        subject=subject,
        message=message,
        recipient_list=[to_email],
    )

    return _json_ok(
        {
            'sent_to': to_email,
            'email_backend': getattr(settings, 'EMAIL_BACKEND', None),
        },
        message='Email send attempted (check server logs for errors)',
        status=200,
    )

@csrf_exempt  
def register_api(request):
    """
    Backend-only API for user registration.
    Method: POST
    Body: { "username": "...", "password": "...", "email": "...", "first_name": "...", "last_name": "..." }
    """
    try:
        if request.method != 'POST':
            return _json_error('Only POST method allowed', status=405)

        data = _parse_json_body(request)
        
        username = data.get('username')
        password = data.get('password')
        email = data.get('email', '')
        first_name = data.get('first_name', '')
        last_name = data.get('last_name', '')

        if email:
            try:
                validate_email(email)
            except ValidationError:
                return _json_error('Invalid email format', status=400)

        # Basic validation (extend as needed).
        if not username or not password:
            return _json_error('Username and password are required', status=400)

        # Create user (create_user handles password hashing).
        user = User.objects.create_user(
            username=username,
            password=password,
            email=email,
            first_name=first_name,
            last_name=last_name
        )

        # Registration succeeded.
        logger.info('auth.register success user_id=%s username=%s', user.id, user.username)
        return _json_ok(
            {
                'user_id': user.id,
                'username': user.username,
            },
            message='User registered successfully',
            status=201,
        )

    except IntegrityError:
        # Handle duplicate-username DB constraint.
        logger.info('auth.register conflict username_taken')
        return _json_error('Username already exists', status=409)
        
    except ValueError as e:
        return _json_error(str(e), status=400)
        
    except Exception as e:
        return _json_error(str(e), status=500)


@csrf_exempt
def login_api(request):
    """POST /api/login/  Body: {"username": "...", "password": "..."}"""
    if request.method != 'POST':
        return _json_error('Only POST method allowed', status=405)

    if request.user.is_authenticated:
        return _json_error(
            'Already logged in. Please logout first.',
            status=409,
            data={'username': request.user.username},
        )

    try:
        data = _parse_json_body(request)
        username = data.get('username')
        password = data.get('password')
        if not username or not password:
            return _json_error('Username and password are required', status=400)

        user = authenticate(request, username=username, password=password)
        if not user:
            logger.info('auth.login failed username=%s', username)
            return _json_error('Invalid credentials', status=401)

        login(request, user)
        request.session.set_expiry(settings.SESSION_COOKIE_AGE)
        logger.info('auth.login success user_id=%s username=%s', user.id, user.username)
        return _json_ok(
            {
                'user_id': user.id,
                'username': user.username,
            },
            message='Login successful',
            status=200,
        )
    except ValueError as e:
        return _json_error(str(e), status=400)


@csrf_exempt
def logout_api(request):
    """POST /api/logout/  Logs out the current user (idempotent)."""
    if request.method != 'POST':
        return _json_error('Only POST method allowed', status=405)

    was_authenticated = bool(getattr(request, 'user', None) and request.user.is_authenticated)
    if was_authenticated:
        logger.info('auth.logout user_id=%s username=%s', request.user.id, request.user.username)
    logout(request)
    return _json_ok(
        None,
        message='Logout successful' if was_authenticated else 'Already logged out',
        status=200,
    )


@csrf_exempt
def auth_status_api(request):
    """GET /api/auth/status/  Returns current session authentication status."""
    if request.method != 'GET':
        return _json_error('Only GET method allowed', status=405)

    if request.user.is_authenticated:
        is_driver = Driver.objects.filter(user=request.user).exists()
        return _json_ok(
            {
                'logged_in': True,
                'user': {
                    'id': request.user.id,
                    'username': request.user.username,
                    'email': request.user.email,
                    'first_name': request.user.first_name,
                    'last_name': request.user.last_name,
                    'is_driver': is_driver,
                },
            },
            message='success',
            status=200,
        )

    return _json_ok(
        {
            'logged_in': False,
            'user': None,
            'is_driver': False,
        },
        message='success',
        status=200,
    )

@csrf_exempt
def user_profile_update_api(request):
    """
    PUT /api/user/update/
    Body: { "first_name": "...", "last_name": "...", "email": "...", "password": "..." }
    Updates user profile information. Fields are optional.
    """
    # Verify authentication.
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    # Only allow PUT.
    if request.method != 'PUT':
        return _json_error('Only PUT method allowed', status=405)

    try:
        data = _parse_json_body(request)
        user = request.user
        fields_updated = False

        # Update basic fields.
        if 'first_name' in data:
            user.first_name = str(data['first_name']).strip()
            fields_updated = True
        
        if 'last_name' in data:
            user.last_name = str(data['last_name']).strip()
            fields_updated = True

        if 'email' in data:
            email = str(data['email']).strip()
            if email:
                try:
                    validate_email(email)
                except ValidationError:
                    return _json_error('Invalid email format', status=400)
                
                # Check whether the email is already used by another user (optional).
                if User.objects.filter(email=email).exclude(pk=user.pk).exists():
                     return _json_error('Email already in use', status=409)
            
            user.email = email
            fields_updated = True

        # Update password (special handling).
        new_password = data.get('password')
        if new_password:
            # set_password handles hashing.
            user.set_password(new_password)
            user.save()
            # After changing the password, the session hash changes; update it to keep the user logged in.
            update_session_auth_hash(request, user)
            fields_updated = True
        elif fields_updated:
            # If password wasn't changed but other fields were, persist changes.
            user.save()

        return _json_ok(
            {
                'user_id': user.id,
                'username': user.username,
                'email': user.email,
                'first_name': user.first_name,
                'last_name': user.last_name,
            },
            message='User profile updated successfully'
        )

    except ValueError as e:
        return _json_error(str(e), status=400)
    except Exception as e:
        logger.exception("Error updating user profile")
        return _json_error("Internal server error", status=500)

@csrf_exempt
def special_requests_options_api(request):
    """GET /api/special-requests/  Returns dropdown options for ride/driver special-request matching."""
    if request.method != 'GET':
        return _json_error('Only GET method allowed', status=405)

    return _json_ok(
        {
            'options': _SPECIAL_REQUEST_OPTIONS,
        },
        message='success',
        status=200,
    )


@csrf_exempt
def driver_profile_api(request):
    """GET /api/driver/ (fetch) | POST /api/driver/ (create) | PUT /api/driver/ (update)"""
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    if request.method not in ('GET', 'POST', 'PUT'):
        return _json_error('Only GET, POST and PUT methods allowed', status=405)

    if request.method == 'GET':
        try:
            profile = request.user.driver_profile
        except Driver.DoesNotExist:
            return _json_ok(
                {
                    'is_driver': False,
                    'profile': None,
                },
                message='success',
                status=200,
            )

        return _json_ok(
            {
                'is_driver': True,
                'profile': {
                    'driver_id': profile.id,
                    'vehicle_type': profile.vehicle_type,
                    'vehicle_color': getattr(profile, 'vehicle_color', ''),
                    'license_plate': profile.license_plate,
                    'max_passengers': profile.max_passengers,
                    'special_vehicle_info': profile.special_vehicle_info,
                },
            },
            message='success',
            status=200,
        )

    try:
        data = _parse_json_body(request)
        vehicle_type = data.get('vehicle_type')
        license_plate = data.get('license_plate')
        max_passengers = data.get('max_passengers')
        special_vehicle_info = data.get('special_vehicle_info')

        # Model also has vehicle_color; accept it if provided, else allow empty string.
        vehicle_color = data.get('vehicle_color', '')

        if not vehicle_type or not license_plate or max_passengers is None:
            return _json_error('vehicle_type, license_plate, and max_passengers are required', status=400)

        try:
            vehicle_type = _normalize_vehicle_type(vehicle_type)
        except ValueError as e:
            return _json_error(str(e), status=400)

        try:
            max_passengers = int(max_passengers)
        except (TypeError, ValueError):
            return _json_error('max_passengers must be an integer', status=400)
        if max_passengers <= 0:
            return _json_error('max_passengers must be > 0', status=400)

        capacity_limit = _vehicle_capacity(vehicle_type)
        if capacity_limit is not None and max_passengers > capacity_limit:
            return _json_error(
                f"max_passengers exceeds vehicle capacity for {vehicle_type} (max {capacity_limit})",
                status=400,
            )

        created = False
        with transaction.atomic():
            profile, created = Driver.objects.get_or_create(
                user=request.user,
                defaults={
                    'vehicle_type': vehicle_type,
                    'vehicle_color': vehicle_color,
                    'license_plate': license_plate,
                    'max_passengers': max_passengers,
                    'special_vehicle_info': special_vehicle_info,
                },
            )
            if not created:
                profile.vehicle_type = vehicle_type
                profile.vehicle_color = vehicle_color
                profile.license_plate = license_plate
                profile.max_passengers = max_passengers
                profile.special_vehicle_info = special_vehicle_info
                profile.save(update_fields=[
                    'vehicle_type',
                    'vehicle_color',
                    'license_plate',
                    'max_passengers',
                    'special_vehicle_info',
                ])

        return _json_ok(
            {'driver_id': profile.id},
            message='Driver profile created' if created else 'Driver profile updated',
            status=201 if (request.method == 'POST' and created) else 200,
        )
    except ValueError as e:
        return _json_error(str(e), status=400)


@csrf_exempt
def rides_collection_api(request):
    """POST /api/rides/ (create ride)"""
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    if request.method != 'POST':
        return _json_error('Only POST method allowed', status=405)

    # Restriction: if you're currently driving an active ride, you can't request a ride as owner.
    if Ride.objects.filter(driver=request.user, status=Ride.Status.CONFIRMED).exists():
        return _json_error(
            'Cannot create a ride while you are the driver of an active ride',
            status=409,
        )

    # Restriction: if you're currently a sharer in an active ride, you can't request a ride as owner.
    if RideSharer.objects.filter(user=request.user, ride__status__in=(Ride.Status.CONFIRMED)).exists():
        return _json_error(
            'Cannot create a ride while you are a sharer in an active ride',
            status=409,
        )

    try:
        data = _parse_json_body(request)
        destination = data.get('destination')
        arrival_time_raw = data.get('arrival_time')
        owner_party_size = data.get('owner_party_size', 1)
        is_sharable = bool(data.get('is_sharable', False))
        vehicle_type_req = data.get('vehicle_type_req')
        special_requests = data.get('special_requests')

        if not destination or not arrival_time_raw:
            return _json_error('destination and arrival_time are required', status=400)

        arrival_time = _parse_arrival_time(arrival_time_raw)
        if not arrival_time:
            return _json_error('arrival_time must be an ISO datetime string', status=400)

        try:
            owner_party_size = int(owner_party_size)
        except (TypeError, ValueError):
            return _json_error('owner_party_size must be an integer', status=400)
        if owner_party_size <= 0:
            return _json_error('owner_party_size must be > 0', status=400)

        if is_sharable and not vehicle_type_req:
            return _json_error('vehicle_type_req is required when is_sharable is true', status=400)

        try:
            vehicle_type_req = _normalize_vehicle_type(vehicle_type_req)
        except ValueError as e:
            return _json_error(str(e), status=400)

        # Enforce capacity whenever a requested vehicle type is provided.
        if vehicle_type_req:
            capacity_limit = _vehicle_capacity(vehicle_type_req)
            if capacity_limit is not None and owner_party_size > capacity_limit:
                return _json_error(
                    f"owner_party_size exceeds vehicle capacity for {vehicle_type_req} (max {capacity_limit})",
                    status=400,
                )

        if is_sharable:
            if not vehicle_type_req:
                return _json_error('vehicle_type_req is required when is_sharable is true', status=400)

        ride = Ride.objects.create(
            owner=request.user,
            destination=destination,
            arrival_time=arrival_time,
            owner_party_size=owner_party_size,
            is_sharable=is_sharable,
            vehicle_type_requested=vehicle_type_req,
            special_requests=special_requests,
            status=Ride.Status.OPEN,
        )

        logger.info(
            'ride.create ride_id=%s owner_id=%s destination=%s arrival_time=%s sharable=%s vehicle_type_req=%s owner_party_size=%s',
            ride.id,
            request.user.id,
            ride.destination,
            _dt_to_iso(ride.arrival_time),
            ride.is_sharable,
            ride.vehicle_type_requested,
            ride.owner_party_size,
        )

        return _json_ok(
            {'ride_id': ride.id, 'status': _status_public(ride.status)},
            message='Ride created',
            status=201,
        )
    except ValueError as e:
        return _json_error(str(e), status=400)


@csrf_exempt
def my_rides_api(request):
    """GET /api/my-rides/"""
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    if request.method != 'GET':
        return _json_error('Only GET method allowed', status=405)

    user = request.user
    owned = Ride.objects.filter(owner=user)
    driven = Ride.objects.filter(driver=user)
    shared = Ride.objects.filter(ridesharer__user=user)

    rides = (owned | driven | shared).distinct().order_by('-updated_at')
    payload = []
    for ride in rides:
        if ride.owner_id == user.id:
            role = 'owner'
        elif ride.driver_id == user.id:
            role = 'driver'
        else:
            role = 'sharer'

        can_edit = role == 'owner' and ride.status == Ride.Status.OPEN
        item = {
            'id': ride.id,
            'role': role,
            'status': _status_public(ride.status),
            'destination': ride.destination,
            'arrival_time': _dt_to_iso(ride.arrival_time),
            'can_edit': can_edit,
        }

        if ride.status == Ride.Status.CONFIRMED and role in ('owner', 'sharer'):
            item['driver_info'] = _driver_info(ride.driver)

        payload.append(item)

    return _json_ok(payload, message='success', status=200)


@csrf_exempt
def ride_detail_api(request, ride_id: int):
    """GET /api/rides/{id}/ | PUT /api/rides/{id}/"""
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    try:
        ride = Ride.objects.get(id=ride_id)
    except Ride.DoesNotExist:
        return _json_error('Ride not found', status=404)

    user = request.user

    if request.method == 'GET':
        is_owner = ride.owner_id == user.id
        is_driver = ride.driver_id == user.id
        is_sharer = RideSharer.objects.filter(ride=ride, user=user).exists()
        if not (is_owner or is_driver or is_sharer):
            return _json_error('No permission', status=403)

        resp = {
            'id': ride.id,
            'status': _status_public(ride.status),
            'destination': ride.destination,
            'arrival_time': _dt_to_iso(ride.arrival_time),
            'is_sharable': ride.is_sharable,
            'vehicle_type_req': ride.vehicle_type_requested,
            'special_requests': ride.special_requests,
            'total_passengers': ride.total_passengers,
        }

        if ride.status in (Ride.Status.CONFIRMED, Ride.Status.CLOSED) and (is_owner or is_sharer):
            resp['driver_info'] = _driver_info(ride.driver)

        if is_owner or is_sharer:
            sharers = RideSharer.objects.filter(ride=ride).select_related('user').order_by('id')
            resp['passengers'] = {
                'owner': {
                    'id': ride.owner_id,
                    'username': ride.owner.username,
                    'email': ride.owner.email,
                    'first_name': ride.owner.first_name,
                    'last_name': ride.owner.last_name,
                    'party_size': ride.owner_party_size,
                },
                'sharers': [
                    {
                        'id': s.user_id,
                        'username': s.user.username,
                        'email': s.user.email,
                        'first_name': s.user.first_name,
                        'last_name': s.user.last_name,
                        'party_size': s.party_size,
                    }
                    for s in sharers
                ],
            }

        if is_driver:
            sharers = RideSharer.objects.filter(ride=ride).select_related('user').order_by('id')
            resp['driver_id'] = ride.driver_id
            resp['passengers'] = {
                'owner': {
                    'id': ride.owner_id,
                    'username': ride.owner.username,
                    'email': ride.owner.email,
                    'first_name': ride.owner.first_name,
                    'last_name': ride.owner.last_name,
                    'party_size': ride.owner_party_size,
                },
                'sharers': [
                    {
                        'id': s.user_id,
                        'username': s.user.username,
                        'email': s.user.email,
                        'first_name': s.user.first_name,
                        'last_name': s.user.last_name,
                        'party_size': s.party_size,
                    }
                    for s in sharers
                ],
            }

        return _json_ok(resp, message='success', status=200)

    if request.method == 'PUT':
        try:
            with transaction.atomic():
                ride = Ride.objects.select_for_update().get(id=ride_id)

                if ride.owner_id != user.id:
                    return _json_error('Only the owner can edit this ride', status=403)
                if ride.status != Ride.Status.OPEN:
                    return _json_error('Ride is not editable unless status is OPEN', status=409)

                try:
                    data = _parse_json_body(request)
                except ValueError as e:
                    return _json_error(str(e), status=400)

                destination = data.get('destination', ride.destination)
                arrival_time_raw = data.get('arrival_time')
                owner_party_size = data.get('owner_party_size', ride.owner_party_size)
                is_sharable = data.get('is_sharable', ride.is_sharable)
                vehicle_type_req = data.get('vehicle_type_req', ride.vehicle_type_requested)
                special_requests = data.get('special_requests', ride.special_requests)

                try:
                    vehicle_type_req = _normalize_vehicle_type(vehicle_type_req)
                except ValueError as e:
                    return _json_error(str(e), status=400)

                arrival_time = ride.arrival_time
                if arrival_time_raw is not None:
                    arrival_time = _parse_arrival_time(arrival_time_raw)
                    if not arrival_time:
                        return _json_error('arrival_time must be an ISO datetime string', status=400)

                try:
                    owner_party_size = int(owner_party_size)
                except (TypeError, ValueError):
                    return _json_error('owner_party_size must be an integer', status=400)
                if owner_party_size <= 0:
                    return _json_error('owner_party_size must be > 0', status=400)

                if bool(is_sharable) and not vehicle_type_req:
                    return _json_error('vehicle_type_req is required when is_sharable is true', status=400)

                # Enforce capacity whenever a requested vehicle type is provided.
                if vehicle_type_req:
                    capacity_limit = _vehicle_capacity(vehicle_type_req)
                    if capacity_limit is not None and owner_party_size > capacity_limit:
                        return _json_error(
                            f"owner_party_size exceeds vehicle capacity for {vehicle_type_req} (max {capacity_limit})",
                            status=400,
                        )

                # If any sharer has joined, editing cancels the old ride for all sharers,
                # and a new OPEN ride is created for the owner automatically.
                sharers = list(RideSharer.objects.filter(ride=ride).select_related('user'))
                if sharers:
                    old_ride_id = ride.id
                    destination_old = ride.destination
                    arrival_old = _dt_to_iso(ride.arrival_time)

                    sharer_emails = [s.user.email for s in sharers if s.user.email]
                    owner_email_local = (ride.owner.email or '').strip()

                    ride.status = Ride.Status.CLOSED
                    ride.save(update_fields=['status', 'updated_at'])

                    new_ride = Ride.objects.create(
                        owner=request.user,
                        destination=destination,
                        arrival_time=arrival_time,
                        owner_party_size=owner_party_size,
                        is_sharable=bool(is_sharable),
                        vehicle_type_requested=vehicle_type_req,
                        special_requests=special_requests,
                        status=Ride.Status.OPEN,
                    )

                    new_ride_id = new_ride.id

                    def _notify_cancelled_due_to_edit():
                        recipients = {e for e in ([owner_email_local] + sharer_emails) if e}
                        if not recipients:
                            return

                        body = (
                            'A ride you are part of has been CANCELLED because the owner edited the ride. '
                            'A new ride request was created.\n'
                            f'Old Ride ID: {old_ride_id}\n'
                            f'New Ride ID: {new_ride_id}\n'
                            f'Destination (old): {destination_old}\n'
                            f'Arrival Time (old): {arrival_old}\n'
                        )
                        _send_notification_email(
                            subject=f'Ride {old_ride_id} cancelled (owner edited)',
                            message=body,
                            recipient_list=sorted(recipients),
                        )

                    transaction.on_commit(_notify_cancelled_due_to_edit)

                    logger.info(
                        'ride.edit_cancelled old_ride_id=%s new_ride_id=%s owner_id=%s',
                        old_ride_id,
                        new_ride.id,
                        request.user.id,
                    )

                    return _json_ok(
                        {
                            'old_ride_id': old_ride_id,
                            'new_ride_id': new_ride.id,
                            'status': _status_public(new_ride.status),
                        },
                        message='Ride cancelled due to edit; new ride created',
                        status=205,
                    )

                ride.destination = destination
                ride.arrival_time = arrival_time
                ride.owner_party_size = owner_party_size
                ride.is_sharable = bool(is_sharable)
                ride.vehicle_type_requested = vehicle_type_req
                ride.special_requests = special_requests
                ride.save()

                logger.info('ride.edit ride_id=%s owner_id=%s', ride.id, request.user.id)
                return _json_ok({'ride_id': ride.id}, message='Ride updated', status=200)
        except Ride.DoesNotExist:
            return _json_error('Ride not found', status=404)

    return _json_error('Method not allowed', status=405)


@csrf_exempt
def rides_search_api(request):
    """GET /api/rides/search/?role=driver|sharer"""
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    if request.method != 'GET':
        return _json_error('Only GET method allowed', status=405)

    role = request.GET.get('role')
    if role not in ('driver', 'sharer'):
        return _json_error('role must be driver or sharer', status=400)

    qs = Ride.objects.filter(status=Ride.Status.OPEN).order_by('arrival_time')

    if role == 'driver':
        try:
            driver_profile = request.user.driver_profile
        except Driver.DoesNotExist:
            return _json_error('Driver profile required', status=409)

        matches = []
        for ride in qs:
            if ride.owner_id == request.user.id:
                continue
            if ride.total_passengers > driver_profile.max_passengers:
                continue

            if ride.vehicle_type_requested:
                if (ride.vehicle_type_requested or '').upper() != (driver_profile.vehicle_type or '').upper():
                    continue

            if ride.special_requests:
                ride_requests = _special_request_set(ride.special_requests)
                driver_capabilities = _special_request_set(driver_profile.special_vehicle_info)
                if ride_requests and not ride_requests.issubset(driver_capabilities):
                    continue
            matches.append(
                {
                    'id': ride.id,
                    'status': _status_public(ride.status),
                    'destination': ride.destination,
                    'arrival_time': _dt_to_iso(ride.arrival_time),
                    'owner_party_size': ride.owner_party_size,
                    'total_passengers': ride.total_passengers,
                    'vehicle_type_req': ride.vehicle_type_requested,
                    'special_requests': ride.special_requests,
                }
            )
        return _json_ok(matches, message='success', status=200)

    # sharer search
    destination = request.GET.get('destination')
    window_start_raw = request.GET.get('window_start')
    window_end_raw = request.GET.get('window_end')
    party_size_raw = request.GET.get('party_size')
    vehicle_type_req_raw = request.GET.get('vehicle_type_req')

    if (
        not destination
        or not window_start_raw
        or not window_end_raw
        or not party_size_raw
        or not vehicle_type_req_raw
    ):
        return _json_error(
            'destination, window_start, window_end, party_size, and vehicle_type_req are required',
            status=400,
        )

    window_start = _parse_arrival_time(window_start_raw)
    window_end = _parse_arrival_time(window_end_raw)
    if not window_start or not window_end:
        return _json_error('window_start/window_end must be ISO datetime strings', status=400)
    if window_end < window_start:
        return _json_error('window_end must be >= window_start', status=400)

    try:
        party_size = int(party_size_raw)
    except (TypeError, ValueError):
        return _json_error('party_size must be an integer', status=400)
    if party_size <= 0:
        return _json_error('party_size must be > 0', status=400)

    try:
        vehicle_type_req = _normalize_vehicle_type(vehicle_type_req_raw)
    except ValueError as e:
        return _json_error(str(e), status=400)

    qs = qs.filter(
        is_sharable=True,
        destination=destination,
        arrival_time__gte=window_start,
        arrival_time__lte=window_end,
        vehicle_type_requested__iexact=vehicle_type_req,
    )

    # Sharers should not see their own rides.
    qs = qs.exclude(owner=request.user)

    capacity_limit = _vehicle_capacity(vehicle_type_req)
    results = []
    for ride in qs:
        if capacity_limit is not None and (ride.total_passengers + party_size) > capacity_limit:
            continue
        results.append(
            {
                'id': ride.id,
                'status': _status_public(ride.status),
                'destination': ride.destination,
                'arrival_time': _dt_to_iso(ride.arrival_time),
                'owner_party_size': ride.owner_party_size,
                'total_passengers': ride.total_passengers,
                'is_sharable': ride.is_sharable,
                'vehicle_type_req': ride.vehicle_type_requested,
                'vehicle_capacity': capacity_limit,
                'remaining_capacity': (capacity_limit - ride.total_passengers) if capacity_limit is not None else None,
                'special_requests': ride.special_requests,
                'party_size_requested': party_size,
            }
        )
    return _json_ok(results, message='success', status=200)


@csrf_exempt
def join_ride_api(request, ride_id: int):
    """POST /api/rides/{id}/join/  Body: {"party_size": 1, "destination": "...", "window_start": "...", "window_end": "...", "vehicle_type_req": "Large"}"""
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    if request.method != 'POST':
        return _json_error('Only POST method allowed', status=405)

    try:
        data = _parse_json_body(request)

        party_size = data.get('party_size', 1)
        party_size = int(party_size)
        if party_size <= 0:
            return _json_error('party_size must be > 0', status=400)

        destination = data.get('destination')
        window_start_raw = data.get('window_start')
        window_end_raw = data.get('window_end')
        vehicle_type_req_raw = data.get('vehicle_type_req')
        if not destination or not window_start_raw or not window_end_raw or not vehicle_type_req_raw:
            return _json_error(
                'destination, window_start, window_end, and vehicle_type_req are required',
                status=400,
            )

        try:
            vehicle_type_req = _normalize_vehicle_type(vehicle_type_req_raw)
        except ValueError as e:
            return _json_error(str(e), status=400)

        window_start = _parse_arrival_time(window_start_raw)
        window_end = _parse_arrival_time(window_end_raw)
        if not window_start or not window_end:
            return _json_error('window_start/window_end must be ISO datetime strings', status=400)
        if window_end < window_start:
            return _json_error('window_end must be >= window_start', status=400)

    except ValueError as e:
        return _json_error(str(e), status=400)
    except (TypeError, ValueError):
        return _json_error('party_size must be an integer', status=400)

    try:
        with transaction.atomic():
            ride = Ride.objects.select_for_update().get(id=ride_id)

            # Mutual exclusivity: sharers cannot join while they have any active owner/driver ride,
            # or while already sharing another active ride.
            if Ride.objects.filter(
                driver=request.user,
                status=Ride.Status.CONFIRMED,
            ).exists():
                return _json_error(
                    'Cannot join a ride while you are the driver of an active ride',
                    status=409,
                )

            if Ride.objects.filter(
                owner=request.user,
                status__in=(Ride.Status.CONFIRMED),
            ).exists():
                return _json_error(
                    'Cannot join a ride while you have an active ride as an owner',
                    status=409,
                )

            if RideSharer.objects.filter(
                user=request.user,
                ride__status__in=(Ride.Status.CONFIRMED),
            ).exclude(ride_id=ride_id).exists():
                return _json_error(
                    'Cannot join a ride while you are a sharer in another active ride',
                    status=409,
                )

            if ride.status != Ride.Status.OPEN:
                return _json_error('Ride is not joinable unless status is OPEN', status=409)
            if not ride.is_sharable:
                return _json_error('Ride is not sharable', status=409)
            if ride.owner_id == request.user.id:
                return _json_error('Owner cannot join their own ride as sharer', status=400)

            if ride.destination != destination:
                return _json_error('Ride destination does not match search criteria', status=409)
            if ride.arrival_time < window_start or ride.arrival_time > window_end:
                return _json_error('Ride arrival_time does not match search criteria', status=409)
            if (ride.vehicle_type_requested or '').upper() != (vehicle_type_req or '').upper():
                return _json_error('Ride vehicle_type_req does not match search criteria', status=409)

            capacity_limit = _vehicle_capacity(ride.vehicle_type_requested)
            if capacity_limit is None:
                return _json_error('Ride is missing vehicle_type_req; cannot enforce capacity', status=409)
            if (ride.total_passengers + party_size) > capacity_limit:
                return _json_error(
                    f"Ride capacity exceeded for {ride.vehicle_type_requested} (max {capacity_limit})",
                    status=409,
                    data={
                        'vehicle_capacity': capacity_limit,
                        'total_passengers': ride.total_passengers,
                        'party_size_requested': party_size,
                    },
                )

            try:
                RideSharer.objects.create(ride=ride, user=request.user, party_size=party_size)
            except IntegrityError:
                return _json_error('Already joined this ride', status=409)

            logger.info(
                'ride.join ride_id=%s sharer_id=%s party_size=%s',
                ride.id,
                request.user.id,
                party_size,
            )

            return _json_ok(
                {
                    'ride_id': ride.id,
                    'vehicle_capacity': capacity_limit,
                    'total_passengers': ride.total_passengers,
                },
                message='Joined ride',
                status=200,
            )
    except Ride.DoesNotExist:
        return _json_error('Ride not found', status=404)


@csrf_exempt
def leave_ride_api(request, ride_id: int):
    """POST /api/rides/{id}/leave/  Sharer leaves an OPEN ride."""
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    if request.method != 'POST':
        return _json_error('Only POST method allowed', status=405)

    try:
        with transaction.atomic():
            ride = Ride.objects.select_for_update().get(id=ride_id)
            if ride.status != Ride.Status.OPEN:
                return _json_error('Ride is not editable unless status is OPEN', status=409)
            if ride.owner_id == request.user.id:
                return _json_error('Owner cannot leave their own ride as sharer', status=400)

            try:
                sharer = RideSharer.objects.select_for_update().get(ride=ride, user=request.user)
            except RideSharer.DoesNotExist:
                return _json_error('Not a sharer on this ride', status=404)

            sharer.delete()

            logger.info('ride.leave ride_id=%s sharer_id=%s', ride.id, request.user.id)

            capacity_limit = _vehicle_capacity(ride.vehicle_type_requested)
            total_passengers = ride.total_passengers
            remaining_capacity = (
                (capacity_limit - total_passengers) if capacity_limit is not None else None
            )

            return _json_ok(
                {
                    'ride_id': ride.id,
                    'total_passengers': total_passengers,
                    'vehicle_capacity': capacity_limit,
                    'remaining_capacity': remaining_capacity,
                },
                message='Left ride',
                status=200,
            )
    except Ride.DoesNotExist:
        return _json_error('Ride not found', status=404)


@csrf_exempt
def update_sharer_party_size_api(request, ride_id: int):
    """PUT /api/rides/{id}/sharer/party-size/  Sharer updates party size on an OPEN ride."""
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    if request.method != 'PUT':
        return _json_error('Only PUT method allowed', status=405)

    try:
        data = _parse_json_body(request)
        party_size = data.get('party_size')
        party_size = int(party_size)
        if party_size <= 0:
            return _json_error('party_size must be > 0', status=400)
    except ValueError as e:
        return _json_error(str(e), status=400)
    except (TypeError, ValueError):
        return _json_error('party_size must be an integer', status=400)

    try:
        with transaction.atomic():
            ride = Ride.objects.select_for_update().get(id=ride_id)
            if ride.status != Ride.Status.OPEN:
                return _json_error('Ride is not editable unless status is OPEN', status=409)
            if ride.owner_id == request.user.id:
                return _json_error('Owner cannot update sharer party size on their own ride', status=400)

            try:
                sharer = RideSharer.objects.select_for_update().get(ride=ride, user=request.user)
            except RideSharer.DoesNotExist:
                return _json_error('Not a sharer on this ride', status=404)

            capacity_limit = _vehicle_capacity(ride.vehicle_type_requested)
            if capacity_limit is None:
                return _json_error('Ride is missing vehicle_type_req; cannot enforce capacity', status=409)

            current_total = ride.total_passengers
            new_total = current_total - int(sharer.party_size) + int(party_size)
            if new_total > capacity_limit:
                return _json_error(
                    f"Ride capacity exceeded for {ride.vehicle_type_requested} (max {capacity_limit})",
                    status=409,
                    data={
                        'vehicle_capacity': capacity_limit,
                        'total_passengers': current_total,
                        'current_party_size': sharer.party_size,
                        'party_size_requested': party_size,
                    },
                )

            sharer.party_size = party_size
            sharer.save(update_fields=['party_size'])

            logger.info(
                'ride.sharer_party_size_update ride_id=%s sharer_id=%s party_size=%s',
                ride.id,
                request.user.id,
                sharer.party_size,
            )

            total_passengers = ride.total_passengers
            remaining_capacity = capacity_limit - total_passengers

            return _json_ok(
                {
                    'ride_id': ride.id,
                    'party_size': sharer.party_size,
                    'total_passengers': total_passengers,
                    'vehicle_capacity': capacity_limit,
                    'remaining_capacity': remaining_capacity,
                },
                message='Sharer party size updated',
                status=200,
            )
    except Ride.DoesNotExist:
        return _json_error('Ride not found', status=404)


@csrf_exempt
def claim_ride_api(request, ride_id: int):
    """POST /api/rides/{id}/claim/"""
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    if request.method != 'POST':
        return _json_error('Only POST method allowed', status=405)

    try:
        with transaction.atomic():
            # Lock the driver profile row so one driver can't concurrently claim two rides.
            try:
                driver_profile = Driver.objects.select_for_update().get(user=request.user)
            except Driver.DoesNotExist:
                return _json_error('Driver profile required', status=409)

            # Restriction: if you currently have an active ride as an owner, you can't claim rides as a driver.
            owns_active = Ride.objects.filter(
                owner=request.user,
                status__in=(Ride.Status.OPEN, Ride.Status.CONFIRMED),
            ).exists()
            if owns_active:
                return _json_error(
                    'Cannot claim rides while you have an active ride as an owner',
                    status=409,
                )

            # Restriction: if you are currently a sharer in an active ride, you can't claim rides as a driver.
            shares_active = RideSharer.objects.filter(
                user=request.user,
                ride__status__in=(Ride.Status.OPEN, Ride.Status.CONFIRMED),
            ).exists()
            if shares_active:
                return _json_error(
                    'Cannot claim rides while you are a sharer in an active ride',
                    status=409,
                )

            # # Enforce: a driver may only have one active ride at a time.
            # already_active = Ride.objects.filter(
            #     driver=request.user,
            #     status=Ride.Status.CONFIRMED,
            # ).exists()
            # if already_active:
            #     return _json_error(
            #         'Driver already has an active ride; complete it before claiming another',
            #         status=409,
            #     )

            ride = Ride.objects.select_for_update().get(id=ride_id)
            if ride.status != Ride.Status.OPEN:
                return _json_error('Ride is not claimable unless status is OPEN', status=409)

            if ride.owner_id == request.user.id:
                return _json_error('Cannot claim your own ride', status=409)

            if ride.total_passengers > driver_profile.max_passengers:
                return _json_error('Ride passenger count exceeds driver capacity', status=409)
            if ride.vehicle_type_requested:
                if (ride.vehicle_type_requested or '').upper() != (driver_profile.vehicle_type or '').upper():
                    return _json_error('Vehicle type does not match ride requirement', status=409)

            if ride.special_requests:
                ride_requests = _special_request_set(ride.special_requests)
                driver_capabilities = _special_request_set(driver_profile.special_vehicle_info)
                if ride_requests and not ride_requests.issubset(driver_capabilities):
                    return _json_error('Special request does not match driver vehicle info', status=409)

            ride.driver = request.user
            ride.status = Ride.Status.CONFIRMED
            ride.save(update_fields=['driver', 'status', 'updated_at'])

            logger.info('ride.claim ride_id=%s driver_id=%s', ride.id, request.user.id)

            # Homework requirement: once CONFIRMED, the ride is locked, and owner+sharers are notified by email.
            ride_id_local = ride.id
            destination_local = ride.destination
            arrival_local = _dt_to_iso(ride.arrival_time)
            owner_email_local = ride.owner.email
            driver_display = request.user.get_full_name() or request.user.username

            def _notify_confirmed():
                sharer_emails = list(
                    RideSharer.objects.filter(ride_id=ride_id_local)
                    .select_related('user')
                    .values_list('user__email', flat=True)
                )
                recipients = {e for e in ([owner_email_local] + sharer_emails) if e}
                if not recipients:
                    return

                body = (
                    'Your ride has been CONFIRMED and is now locked.\n\n'
                    f'Ride ID: {ride_id_local}\n'
                    f'Destination: {destination_local}\n'
                    f'Arrival Time: {arrival_local}\n'
                    f'Driver: {driver_display}\n'
                )
                _send_notification_email(
                    subject=f'Ride {ride_id_local} confirmed',
                    message=body,
                    recipient_list=sorted(recipients),
                )

            transaction.on_commit(_notify_confirmed)
    except Ride.DoesNotExist:
        return _json_error('Ride not found', status=404)

    return _json_ok(
        {'ride_id': ride.id, 'status': _status_public(ride.status)},
        message='Ride claimed',
        status=200,
    )


@csrf_exempt
def complete_ride_api(request, ride_id: int):
    """POST /api/rides/{id}/complete/"""
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    if request.method != 'POST':
        return _json_error('Only POST method allowed', status=405)

    try:
        with transaction.atomic():
            ride = Ride.objects.select_for_update().get(id=ride_id)
            if ride.driver_id != request.user.id:
                return _json_error('Only the assigned driver can complete this ride', status=403)
            if ride.status != Ride.Status.CONFIRMED:
                return _json_error('Ride can only be completed when status is CONFIRMED', status=409)

            ride.status = Ride.Status.CLOSED
            ride.save(update_fields=['status', 'updated_at'])

            logger.info('ride.complete ride_id=%s driver_id=%s', ride.id, request.user.id)

            # Notify participants after commit.
            ride_id_local = ride.id
            destination_local = ride.destination
            arrival_local = _dt_to_iso(ride.arrival_time)
            driver_display = request.user.get_full_name() or request.user.username
            owner_email_local = ride.owner.email

            def _notify_completed():
                sharer_emails = list(
                    RideSharer.objects.filter(ride_id=ride_id_local)
                    .select_related('user')
                    .values_list('user__email', flat=True)
                )
                recipients = {e for e in ([owner_email_local] + sharer_emails) if e}
                driver_email = (request.user.email or '').strip()
                if driver_email:
                    recipients.add(driver_email)
                if not recipients:
                    return

                body = (
                    'Your ride has been marked as COMPLETED (CLOSED).\n\n'
                    f'Ride ID: {ride_id_local}\n'
                    f'Destination: {destination_local}\n'
                    f'Arrival Time: {arrival_local}\n'
                    f'Driver: {driver_display}\n'
                )
                _send_notification_email(
                    subject=f'Ride {ride_id_local} completed',
                    message=body,
                    recipient_list=sorted(recipients),
                )

            transaction.on_commit(_notify_completed)
    except Ride.DoesNotExist:
        return _json_error('Ride not found', status=404)
    return _json_ok(
        {'ride_id': ride.id, 'status': _status_public(ride.status)},
        message='Ride completed',
        status=200,
    )


@csrf_exempt
def cancel_ride_api(request, ride_id: int):
    """POST /api/rides/{id}/cancel/  Owner-only; only when status is OPEN."""
    auth_error = _require_auth(request)
    if auth_error:
        return auth_error

    if request.method != 'POST':
        return _json_error('Only POST method allowed', status=405)

    try:
        with transaction.atomic():
            ride = Ride.objects.select_for_update().get(id=ride_id)

            if ride.owner_id != request.user.id:
                return _json_error('Only the owner can cancel this ride', status=403)
            if ride.status != Ride.Status.OPEN:
                return _json_error('Ride can only be cancelled when status is OPEN', status=409)

            sharers = list(RideSharer.objects.filter(ride=ride).select_related('user'))
            sharer_emails = [s.user.email for s in sharers if s.user.email]

            ride_id_local = ride.id
            destination_local = ride.destination
            arrival_local = _dt_to_iso(ride.arrival_time)
            owner_email_local = (ride.owner.email or '').strip()

            ride.status = Ride.Status.CLOSED
            ride.save(update_fields=['status', 'updated_at'])

            logger.info('ride.cancel ride_id=%s owner_id=%s', ride.id, request.user.id)

            def _notify_cancelled():
                recipients = {e for e in ([owner_email_local] + sharer_emails) if e}
                if not recipients:
                    return

                body = (
                    'Your ride has been CANCELLED (CLOSED) by the owner.\n\n'
                    f'Ride ID: {ride_id_local}\n'
                    f'Destination: {destination_local}\n'
                    f'Arrival Time: {arrival_local}\n'
                )
                _send_notification_email(
                    subject=f'Ride {ride_id_local} is cancelled',
                    message=body,
                    recipient_list=sorted(recipients),
                )

            transaction.on_commit(_notify_cancelled)
    except Ride.DoesNotExist:
        return _json_error('Ride not found', status=404)

    return _json_ok({'ride_id': ride_id}, message='Ride cancelled', status=200)
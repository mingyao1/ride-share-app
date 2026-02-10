# Ride Sharing Service API Documentation

## 1. Overview

This API is built with **Django** and **PostgreSQL**. It supports the three required roles in the assignment: **Owner**, **Driver**, and **Sharer**.

- **Authentication**: Django session-based auth (or token auth, depending on deployment).
- **Database**: PostgreSQL.
- **Response format**: All endpoints follow a consistent wrapper:

```json
{
  "success": true,
  "message": "success",
  "data": {}
}
```

### Email Notifications (Assignment Requirement)

The system sends email notifications in these cases:

- After a Driver **claims** a ride (ride becomes `CONFIRMED` and locked): notify the Owner and all Sharers.
- After a Driver **completes** a ride (ride becomes `CLOSED`): notify the Owner and all Sharers (and the Driver as well if the Driver has an email configured).
- After an Owner **cancels** a ride, or an Owner **edits** a ride that already has Sharers (the old ride becomes `CLOSED`): notify all Sharers.

#### Sending real emails (SMTP or HTTPS API)

Some VM/network environments block SMTP ports (465/587), causing SMTP delivery to fail. If that happens, use the **Gmail API (HTTPS)** option.

##### Gmail API (HTTPS) configuration (recommended)

When the following environment variables are set, the backend automatically switches to a Gmail API-based EmailBackend (HTTPS/443; no SMTP ports required):

- `GMAIL_API_CLIENT_ID`
- `GMAIL_API_CLIENT_SECRET`
- `GMAIL_API_REFRESH_TOKEN`
- `GMAIL_API_SENDER` (the Gmail address that owns the refresh token)

Required scope: `https://www.googleapis.com/auth/gmail.send`

##### SMTP configuration

By default, if `EMAIL_HOST` is not set, the backend uses the console email backend (emails are printed to backend logs). To send real emails, set these environment variables (examples: `proj/.env.example` or `docker-deploy/.env.example`):

- `EMAIL_HOST`
- `EMAIL_PORT` (commonly 587)
- `EMAIL_HOST_USER`
- `EMAIL_HOST_PASSWORD`
- `EMAIL_USE_TLS=true` (common)
- `DEFAULT_FROM_EMAIL`

---

## 2. Authentication (Users)

### Register

- **Endpoint**: `POST /api/register/`
- **Description**: Create a new user account.
- **Body**:

```json
{
  "username": "mingyao_li",
  "password": "secure_password",
  "email": "mingyao@example.com",
  "first_name": "Mingyao",
  "last_name": "Li"
}
```

- **Response**: `201 Created`

### Login

- **Endpoint**: `POST /api/login/`
- **Description**: Log in.
- **Body**: `{ "username": "...", "password": "..." }`
- **Response**:
  - `200 OK` (Set-Cookie / Token)
  - `409 Conflict`: already logged in (call `POST /api/logout/` first)

### Logout

- **Endpoint**: `POST /api/logout/`
- **Description**: Log out (clears current session/token). This endpoint is **idempotent**: it returns `200 OK` even if not logged in.
- **Body**: *(none)*
- **Response**: `200 OK`

### Check Login Status

- **Endpoint**: `GET /api/auth/status/`
- **Description**: Check whether the current session is logged in.
- **Body**: *(none)*
- **Response**: `200 OK`

```json
{
  "success": true,
  "message": "success",
  "data": {
    "logged_in": true,
    "user": {
      "id": 1,
      "username": "alice",
      "email": "alice@example.com",
      "first_name": "Alice",
      "last_name": "Z",
      "is_driver": true
    }
  }
}
```

- **Notes**:
  - `user.is_driver` is `true` if the current user has a Driver profile.

---

## 3. Driver Management

### Get Driver Profile

- **Endpoint**: `GET /api/driver/`
- **Description**: Get the current user's driver profile (vehicle info).
- **Permission**: Logged-in user
- **Response**: `200 OK`

If the user is not a driver yet:

```json
{
  "success": true,
  "message": "success",
  "data": {
    "is_driver": false,
    "profile": null
  }
}
```

If the user has a driver profile:

```json
{
  "success": true,
  "message": "success",
  "data": {
    "is_driver": true,
    "profile": {
      "driver_id": 1,
      "vehicle_type": "LARGE",
      "vehicle_color": "Blue",
      "license_plate": "NC-568-HW1",
      "max_passengers": 6,
      "special_vehicle_info": "Large trunk space"
    }
  }
}
```

### Register / Update Driver Profile

- **Endpoint**: `POST /api/driver/` (register) | `PUT /api/driver/` (update)
- **Description**: Register as a driver or update vehicle info. Each driver can have only one vehicle.
- **Permission**: Logged-in user
- **Body**:

```jsonc
{
  "vehicle_type": "Large", // MUST be one of: Regular | Large | Premium
  "vehicle_color": "Blue", // Optional
  "license_plate": "NC-568-HW1",
  "max_passengers": 6, // Regular <= 4; Large/Premium <= 6
  "special_vehicle_info": "Large trunk space" // Optional free-text
}
```

- **Response**: `201 Created` / `200 OK`

---

## 4. Ride Management (Core)

### Create Ride (Owner)

- **Endpoint**: `POST /api/rides/`
- **Description**: Create a new ride request.
- **Body**:

```jsonc
{
  "destination": "Duke Chapel",
  "arrival_time": "2026-02-01T15:00:00Z",
  "owner_party_size": 2,
  "is_sharable": true, // whether sharers can join
  "vehicle_type_req": "Large", // required when is_sharable=true; one of: Regular | Large | Premium
  "special_requests": "Large trunk space" // optional free-text
}
```

- **Notes**:
  - `special_requests` supports multiple items separated by commas, e.g. `"Pet friendly, Child seat"`.
  - Search does **not** filter by `special_requests`; it is forwarded to drivers for decision-making.
  - To reduce typos/mismatch, frontend should use the dropdown values from `GET /api/special-requests/`.

- **Response**: `201 Created`

```json
{
  "success": true,
  "message": "success",
  "data": { "ride_id": 101, "status": "OPEN" }
}
```

### Special Requests Options

- **Endpoint**: `GET /api/special-requests/`
- **Description**: Returns dropdown options for `special_requests` / `special_vehicle_info` (for exact string matching on the frontend).
- **Response**: `200 OK`

```json
{
  "success": true,
  "message": "success",
  "data": {
    "options": [
      { "value": "Large trunk space", "label": "Large trunk space" },
      { "value": "Wheelchair accessible", "label": "Wheelchair accessible" }
    ]
  }
}
```

### List My Rides

- **Endpoint**: `GET /api/my-rides/`
- **Description**: List all rides the current user participates in (as Owner, Driver, or Sharer).
- **Response**: `200 OK`

```jsonc
[
  {
    "id": 101,
    "role": "owner", // computed: owner | driver | sharer
    "status": "OPEN",
    "destination": "Duke Chapel",
    "arrival_time": "2026-02-01T15:00:00Z",
    "can_edit": true
  },
  {
    "id": 105,
    "role": "sharer",
    "status": "CONFIRMED",
    "driver_info": { "name": "Bob", "plate": "XYZ-123" }
  }
]
```

### Edit Ride (Owner)

- **Endpoint**: `PUT /api/rides/{id}/`
- **Description**: Edit a ride. Only allowed when `status=OPEN`.

- **System logic when there are already Sharers**:
  - The **original ride** is set to `CLOSED` (for all Sharers), and all Sharers are notified by email.
  - The system **automatically creates a new `OPEN` ride** for the Owner using the updated parameters.
  - Sharers are **not moved** to the new ride (they only receive the cancellation notice for the original ride).
  - The API returns `205 Reset Content`; the frontend should refresh using `new_ride_id`.

- **Body**: same as “Create Ride”
- **Response**:
  - `200 OK`: edit succeeded (no Sharers were on the ride)
  - `205 Reset Content`: the old ride was cancelled due to edit (Sharers existed)

Example (`205 Reset Content`):

```json
{
  "success": true,
  "message": "Ride cancelled due to edit; new ride created",
  "data": {
    "old_ride_id": 101,
    "new_ride_id": 202,
    "status": "OPEN"
  }
}
```

### Get Ride Detail

- **Endpoint**: `GET /api/rides/{id}/`
- **Description**: Get ride detail.
- **Visibility**:
  - If `status=CONFIRMED`, Owner/Sharer can see driver info.
  - If `status=CONFIRMED`, Driver can see all passenger info (Owner + Sharers).

- **Notes**:
  - The response includes `owner_id` and `driver_id` for frontend permission/UI decisions.

---

## 5. Ride Actions (Search & Match)

### Search Open Rides

- **Endpoint**: `GET /api/rides/search/`
- **Description**: Search rides with `status=OPEN` using a role-based mode.

#### Mode 1: Driver search (`?role=driver`)

Backend logic: filter `status=OPEN`.

Filters:
1. `(owner_party + sharer_party) <= driver.max_passengers`
2. If the ride has `vehicle_type_req`, it must match the driver's `vehicle_type`.
3. `special_requests` is **not** used as a backend filter; it is forwarded for the driver to review.

#### Mode 2: Sharer search (`?role=sharer`)

Required params: `destination`, `window_start`, `window_end`, `party_size`, `vehicle_type_req`.

Backend logic: filter `status=OPEN` AND `is_sharable=true`.

Filters:
- Same destination
- `arrival_time` is within `[window_start, window_end]`
- `vehicle_type_req` matches (must be one of: Regular | Large | Premium)

Capacity rule:
- Regular vehicles: max 4 total passengers
- Large/Premium vehicles: max 6 total passengers
- Results guarantee: `ride.total_passengers + party_size <= capacity(vehicle_type_req)`

### Join Ride (Sharer)

- **Endpoint**: `POST /api/rides/{id}/join/`
- **Description**: Join an `OPEN` ride that allows sharing.
- **Body**:

```json
{
  "party_size": 1,
  "destination": "Duke Chapel",
  "window_start": "2026-02-01T14:00:00Z",
  "window_end": "2026-02-01T16:00:00Z",
  "vehicle_type_req": "Large"
}
```

- **Response**: `200 OK`

### Leave Ride (Sharer)

- **Endpoint**: `POST /api/rides/{id}/leave/`
- **Description**: Leave a shared ride while it is still `OPEN` (deletes the sharer record).
- **Permission**: Logged-in user (must be a sharer on this ride)
- **Response**: `200 OK`

### Update Sharer Party Size

- **Endpoint**: `PUT /api/rides/{id}/sharer/party-size/`
- **Description**: Update the sharer's own party size while the ride is still `OPEN` (must satisfy capacity constraints).
- **Body**:

```json
{
  "party_size": 2
}
```

- **Capacity rule**:
  - Must satisfy `ride.total_passengers - old_party_size + new_party_size <= capacity(vehicle_type_req)`.
- **Response**: `200 OK`

### Claim Ride (Driver)

- **Endpoint**: `POST /api/rides/{id}/claim/`
- **Description**: Driver claims a ride. Ride becomes `CONFIRMED`, and the system emails all participants.
- **Response**: `200 OK`

### Cancel Ride (Owner)

- **Endpoint**: `POST /api/rides/{id}/cancel/`
- **Description**: Owner cancels an `OPEN` ride. Ride becomes `CLOSED`, and all joined Sharers are notified by email.
- **Permission**: Logged-in user (must be the ride owner)
- **Constraints**:
  - Only allowed when `status=OPEN`.
- **Response**: `200 OK`

### Complete Ride (Driver)

- **Endpoint**: `POST /api/rides/{id}/complete/`
- **Description**: Driver completes a ride. Ride becomes `CLOSED`.
- **Response**: `200 OK`

---

## 6. Data Models (Reference)

### Ride Status Enum

- `OPEN`: waiting for a driver to claim; Owner/Sharer may edit/join.
- `CONFIRMED`: claimed by a driver; not editable.
- `CLOSED`: completed or cancelled.

### Database Schema (Simplified)

- **User**: Django built-in
- **DriverProfile**: `user_id (FK)`, `vehicle_type`, `license_plate`, `max_passengers`, `special_vehicle_info`
- **Ride**: `owner_id (FK)`, `driver_id (FK, null)`, `status`, `destination`, `arrival_time`, `is_sharable`, `special_requests`
- **RideSharer**: `ride_id (FK)`, `user_id (FK)`, `party_size`

## Risk Logs

- A driver can see rides they created as a normal user (Owner rides).
- Vehicle type should be restricted (use a dropdown; do not accept arbitrary strings).
- Forward passenger special requests to the driver (do not try to do exact-match filtering in the backend).
- Sharers must specify `vehicle_type_req` when searching/joining so capacity can be enforced.
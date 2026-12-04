# Vehicle Fuel & Mileage Tracking System

A role-based fleet fuel monitoring, mileage calculation, GPS verification, and audit management system built with FastAPI and React.

Designed for fleet operators using tablets and fleet owners using mobile or web dashboards.

---

## 1. Technology Stack

| Component | Technology |
|---|---|
| Backend | Python, FastAPI |
| Frontend | React.js, Vite |
| ORM | SQLAlchemy |
| Database | SQLite (Development), PostgreSQL (Production target) |
| Database Migrations | Alembic |
| Authentication | JWT, OAuth2, RBAC |
| Image Validation | Pillow |
| Photo Storage | Private AWS S3 with authorized presigned URLs |
| GPS | Browser Geolocation API, Haversine formula |
| Maps | Leaflet, OpenStreetMap |
| API Integration | Axios |
| Testing | Pytest |
| API Documentation | Swagger UI, ReDoc |

OpenStreetMap Nominatim provides free geocoding. Private AWS S3 must be configured for fuel photo uploads.

---

## 2. Key Features

### Role-Based Access Control

**Operator**

- Secure login.
- View registered vehicles and authorized petrol pumps.
- Verify current GPS location.
- Capture mandatory photos using the live camera.
- Extract and verify odometer and fuel readings from the captured photos.
- Submit fuel entries.
- View own fuel entry history and verification status.

**Owner**

- Secure login.
- Create and manage operator accounts.
- Register fleet vehicles.
- Register authorized petrol pumps.
- View and filter fuel entries.
- View securely stored photos.
- Review GPS location, submitted values and evidence photos.
- Review distance and mileage calculations.
- Approve or reject pending fuel entries.

### GPS and Geofence Verification

- Live GPS verification before photo uploads.
- Haversine distance calculation between the operator and registered petrol pump.
- Configurable geofence radius for each pump.
- GPS accuracy validation.
- Short-lived GPS verification token valid for 15 minutes.
- GPS token associated with the authenticated user and petrol pump.
- Location revalidation during final fuel entry submission.
- Invalid, expired or mismatched tokens are rejected.

### Secure Photo Capture and Storage

Four mandatory live-camera photos are required:

| Photo Type | Description |
|---|---|
| FUEL_TANK | Vehicle fuel filler area where petrol or diesel is added |
| ODOMETER | Vehicle dashboard odometer |
| PUMP_DISPLAY | Fuel dispenser display |
| RECEIPT | Printed fuel receipt |

Features:

- Live camera capture, preview and retake.
- No gallery upload option in the operator interface.
- Image format and file size validation.
- Private AWS S3 storage only; the database stores object keys.
- Authenticated retrieval issues short-lived presigned URLs.
- Authenticated photo retrieval.
- Photo ownership and petrol pump association validation.
- Prevention of uploaded photo reuse after submission.

New submissions use `FUEL_TANK` in place of `PLATE`. Existing entries with a
`PLATE` photo remain available as historical vehicle evidence.

### Owner Verification

Gemini 3.1 Flash Lite receives only the odometer, pump display, and receipt photos.
The fuel-tank photo is stored as evidence for owner review and is not sent to
Gemini. Vehicle plate reading and matching are not performed. Receipt volume and
amount must match the pump display. Unclear or inconsistent readings are rejected;
entry values are never typed manually. Every successful entry remains pending
until an owner reviews the details and photos and approves or rejects it. A
rejection requires a reason. Operators enter the driver's name separately from
their own account, and the owner portal displays both the driver and submitter.

### Automatic Distance and Mileage Calculation

Distance traveled:

`Distance = Current Odometer - Previous Odometer`

Mileage for every entry:

`Mileage = (Current Odometer - Previous Valid Odometer) / Fuel Litres for This Entry`

The previous odometer is the latest non-rejected entry for the vehicle. The first
entry uses the vehicle's registered starting odometer. If an entry is rejected,
it is excluded from the odometer sequence and subsequent distances and mileage
are recalculated.

Example:

| Entry | Previous Odometer | Current Odometer | Fuel |
|---|---:|---:|---:|
| First | 44,000 km (initial) | 45,000 km | 50 L |
| Second | 45,000 km | 45,200 km | 20 L |

First entry mileage = (45,000 - 44,000) / 50 = **20 km/L**

Second entry mileage = (45,200 - 45,000) / 20 = **10 km/L**

### Data Validation and Security

- Mandatory GPS verification.
- Four mandatory distinct photo types.
- Positive fuel quantity validation.
- Strictly increasing odometer readings.
- Duplicate petrol pump validation.
- Duplicate vehicle registration validation.
- JWT authentication and role-based authorization.
- GPS token and access token purpose separation.
- Photo ownership validation.
- Concurrent submission protection.
- Concurrent owner review protection.
- Rejection reason required when rejecting an entry.
- Rejected entries are excluded when determining the next odometer and mileage.

### Review History

The fuel entry stores its current review state:

- `status`
- `reviewed_by`
- `reviewed_at`
- `rejection_reason`

The four-table schema does not retain a separate event-by-event audit log.

---

## 3. Project Structure

```text
Fleet-Management/
├── backend/
│   ├── app/
│   │   ├── core/
│   │   │   ├── config.py
│   │   │   ├── database.py
│   │   │   ├── security.py
│   │   │   ├── geofence.py
│   │   │   ├── mileage.py
│   │   │   └── gemini.py
│   │   ├── models/
│   │   ├── routes/
│   │   ├── schemas/
│   │   ├── services/
│   │   │   └── storage.py
│   │   └── main.py
│   ├── alembic/
│   │   └── versions/
│   ├── tests/
│   ├── uploads/
│   ├── Makefile
│   ├── ruff.toml
│   ├── alembic.ini
│   ├── .env.example
│   ├── requirements.txt
│   ├── seed.py
│   └── test_core_flow.py
├── frontend/
│   ├── src/
│   │   ├── api/
│   │   ├── components/
│   │   ├── context/
│   │   ├── hooks/
│   │   ├── layouts/
│   │   ├── pages/
│   │   │   ├── operator/
│   │   │   └── owner/
│   │   ├── utils/
│   │   ├── App.jsx
│   │   └── main.jsx
│   ├── .prettierrc.json
│   ├── .env.example
│   ├── eslint.config.js
│   ├── package.json
│   ├── package-lock.json
│   └── vite.config.js
├── Makefile
├── .gitignore
├── IMPLEMENTATION_PLAN.md
└── README.md
```

Local environment files, uploaded images, databases and installed dependencies are generated separately and should not be committed to Git.

---

## 4. Prerequisites

Install the following:

- Python 3.12 or later, compatible with project dependencies.
- Node.js 20 or later.
- npm.
- Git.
- PostgreSQL (optional for local development).

---

## 5. Backend Setup

### Step 1: Create Virtual Environment

```bash
cd backend

python3 -m venv .venv

source .venv/bin/activate
```

For Windows PowerShell:

```powershell
.venv\Scripts\Activate.ps1
```

### Step 2: Install Dependencies

```bash
python -m pip install --upgrade pip

pip install -r requirements.txt
```

### Step 3: Configure Environment Variables

For a fresh installation:

```bash
cp .env.example .env
```

Update the local environment configuration.

Example development configuration:

```env
DATABASE_URL=sqlite:///./fuel_tracker.db
SECRET_KEY=replace-with-a-secure-random-secret
S3_BUCKET_NAME=your-private-bucket
AWS_REGION=ap-south-1
GEMINI_API_KEY=your_gemini_api_key
GEMINI_MODEL=gemini-3.1-flash-lite
PETROL_PUMP_DUPLICATE_DISTANCE_METERS=20
NOMINATIM_USER_AGENT="VehicleManagement/1.0 (contact: admin@example.com)"
DEFAULT_GEOFENCE_RADIUS_METERS=100
MAX_ALLOWED_GPS_ACCURACY_METERS=50
ACCESS_TOKEN_EXPIRE_MINUTES=1440
```

Copy the `GEMINI_SYSTEM_PROMPT` setting from `backend/.env.example` into `backend/.env`.

Generate a secure JWT secret:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

Use the generated value as SECRET_KEY.

Refer to .env.example and app/core/config.py for the supported configuration variables.

Never commit the actual .env file.

### Step 4: Apply Database Migrations

```bash
alembic upgrade head
```

Verify the current database revision:

```bash
alembic current
```

Expected revision for the current schema:

```text
0009_four_table_erd (head)
```

For existing databases, take a backup before applying migrations. Revision 0007
recalculates mileage using non-rejected entries. Revision 0008 adds the extracted
fuel total; historical entries keep a null amount. Revision 0009 moves photo keys
onto fuel entries, removes the separate photo metadata and audit tables, and adds
indexes for operator and creation-date filters; it requires all linked historical
photos to already be stored in S3.

### Step 5: Seed Starter Data

For a fresh, disposable local development database:

```bash
python seed.py
```

Review the seed script before execution. Do not run development seeding against an existing production database.

The development seed accounts documented in the original setup are:

| Role | Username | Development Password |
|---|---|---|
| Owner | owner | owner123 |
| Operator | operator | operator123 |

Confirm the current seed script creates these accounts. These credentials are intended only for local testing and must not be used in production.

### Step 6: Start Backend Server

```bash
uvicorn app.main:app --reload --port 8000
```

Available URLs:

| Service | URL |
|---|---|
| Backend | http://localhost:8000 |
| Swagger UI | http://localhost:8000/docs |
| ReDoc | http://localhost:8000/redoc |

---

## 6. Frontend Setup

Open a separate terminal.

### Step 1: Install Dependencies

```bash
cd frontend

npm ci
```

### Step 2: Configure Environment Variables

For a fresh installation:

```bash
cp .env.example .env
```

Set the backend API URL:

```env
VITE_API_BASE_URL=http://localhost:8000/api
```

### Step 3: Start Frontend

```bash
npm run dev
```

Open:

http://localhost:5173

Both backend and frontend servers must be running.

### Step 4: Production Build

```bash
npm run build
```

The generated frontend build is available in the dist directory.

---

## 7. Application Workflow

### Owner Workflow

1. Login as owner.
2. Register a vehicle with its initial odometer reading.
3. Register a petrol pump with GPS coordinates and geofence radius.
4. Create an operator account.
5. View submitted fuel entries.
6. Review vehicle details, GPS location and captured photos.
7. Review image-extracted odometer and fuel values and calculated mileage.
8. Approve or reject the fuel entry.
9. Provide a rejection reason when rejecting an entry.

The owner vehicle list shows the latest fuel-entry odometer only after an entry
exists; it does not display the registered initial odometer.

### Operator Workflow

1. Login as operator.
2. Select a registered vehicle.
3. Select an authorized petrol pump.
4. Allow browser location access.
5. Verify the current GPS location.
6. Capture the vehicle fuel-tank/filler-area photo.
7. Capture the odometer photo.
8. Capture separate live photos of the fuel dispenser display and printed receipt.
9. Submit the photos for automatic reading and cross-checking.
10. View submission status, distance and mileage in fuel entry history.

### Backend Processing

1. Validate authentication and role.
2. Validate the GPS verification token.
3. Revalidate the submitted GPS coordinates.
4. Validate vehicle and petrol pump.
5. Validate uploaded photos and ownership.
6. Extract odometer and fuel readings from the images with Gemini, then cross-check the pump
   display against the receipt.
7. Calculate distance and mileage using the previous valid odometer and extracted fuel volume.
8. Store the fuel entry with PENDING status and extracted total amount.
9. Record the audit information.

---

## 8. API Overview

| Method | Endpoint | Description |
|---|---|---|
| POST | /api/auth/login | Authenticate user |
| GET | /api/auth/me | Current user profile |
| POST | /api/auth/create-operator | Owner creates operator |
| GET | /api/auth/operators | Owner lists operators |
| GET | /api/vehicles/ | List fleet vehicles |
| POST | /api/vehicles/ | Register vehicle |
| GET | /api/petrol-pumps/ | List authorized petrol pumps |
| POST | /api/petrol-pumps/ | Register petrol pump; nearby locations return 409 |
| PUT | /api/petrol-pumps/{id} | Update petrol pump with the same location validation |
| GET | /api/petrol-pumps/geocode/search | Search address with rate-limited Nominatim |
| GET | /api/petrol-pumps/geocode/reverse | Resolve map coordinates to an address |
| POST | /api/fuel-entries/verify-location | Verify GPS and generate GPS token |
| POST | /api/fuel-entries/upload-photo | Secure photo upload |
| POST | /api/fuel-entries/ | Submit fuel entry |
| GET | /api/fuel-entries/ | List and filter fuel entries |
| GET | /api/fuel-entries/{id} | Retrieve fuel entry details |
| PATCH | /api/fuel-entries/{id}/verify | Owner approves or rejects entry |

Photo retrieval uses the authenticated application URL; after ownership checks, the backend issues a short-lived private S3 presigned URL. The four-table migration assumes historical linked photos are already stored in S3; if any remain local, stop and arrange a data migration before applying it.

Refer to Swagger UI for exact request schemas, response schemas, authentication requirements and any additional endpoints.

### Authentication

Protected endpoints require:

```text
Authorization: Bearer <access_token>
```

The login API uses OAuth2 form data.

### Secure Photo Upload

The photo upload endpoint accepts multipart form data containing:

- file
- photo_type
- petrol_pump_id
- gps_verification_token

The GPS verification token must also be included in the final fuel entry submission.

---

## 9. Database Overview

| Table | Purpose |
|---|---|
| users | Owner and operator accounts |
| vehicles | Registered fleet vehicles |
| petrol_pumps | Authorized pump locations |
| fuel_entries | Fuel transactions, four S3 photo keys, GPS, mileage and review state |

### Entity Relationship Diagram

```mermaid
erDiagram
    USERS {
        string id PK
        string username UK
        string password_hash
        string role
        string full_name
        boolean is_active
        datetime created_at
    }
    VEHICLES {
        string id PK
        string vehicle_number UK
        string model
        float current_odometer
        boolean is_active
        datetime created_at
    }
    PETROL_PUMPS {
        string id PK
        string name UK "lower(trim(name))"
        string address
        float latitude
        float longitude
        float radius_meters
        boolean is_active
        datetime created_at
    }
    FUEL_ENTRIES {
        string id PK
        string vehicle_id FK
        string petrol_pump_id FK
        string operator_id FK
        string reviewed_by FK
        string driver_name
        string fuel_tank_photo_key UK
        string odometer_photo_key UK
        string pump_display_photo_key UK
        string receipt_photo_key UK
        float current_odometer
        float fuel_litres
        float fuel_amount
        float kms_driven
        float mileage_kmpl
        float latitude
        float longitude
        float accuracy_m
        float distance_from_pump_m
        string status
        string rejection_reason
        datetime reviewed_at
        datetime created_at
    }

    VEHICLES ||--o{ FUEL_ENTRIES : fuels
    PETROL_PUMPS ||--o{ FUEL_ENTRIES : serves
    USERS ||--o{ FUEL_ENTRIES : submits
    USERS o|--o{ FUEL_ENTRIES : reviews
```

Uploads are stored in private S3 first. On submission, the four S3 keys are saved
directly on `fuel_entries`; only the odometer, pump display, and receipt images
are read for Gemini. Unique photo-key constraints prevent reusing an image.
`vehicles.current_odometer` holds the latest valid reading (or the registered
starting reading before the first entry). The previous reading is derived from
the entry sequence; it is not stored as a separate fuel-entry field. GPS
verification is enforced before insertion, so `is_location_verified` is not
stored. OCR metadata and separate upload, entry-photo, and audit-log tables are
not part of this schema.

### Database Migrations

| Revision | Description |
|---|---|
| 0001 | Initial database schema |
| 0002 | Secure photo storage |
| 0003 | Petrol pump uniqueness constraints |
| 0004 | Photo and petrol pump binding |
| 0005 | Legacy OCR verification fields (historical) |
| 0006 | Default new photo records to S3 |
| 0007 | Backfill odometer-based mileage and preserve the retired refill flag |
| 0008 | Add Gemini-extracted fuel purchase total |
| 0009 | Move S3 keys to fuel entries, align the four-table ERD and add filter indexes |

Always use Alembic to upgrade an existing database when the schema changes.
Back up the database before applying revision 0009: it removes the separate photo
metadata and audit tables. The migration stops if linked photos are still stored
locally. Ensure those photos and their existing records are already stored in S3
before applying revision 0009. This revision also adds indexes for operator and
creation-date filters.

---

## 10. PostgreSQL Configuration

SQLite is the default local development database.

PostgreSQL is the intended production database.

Create a dedicated PostgreSQL database and configure:

```env
DATABASE_URL=postgresql+psycopg2://username:password@localhost:5432/fuel_tracker
```

Install the PostgreSQL driver if it is not already installed:

```bash
pip install psycopg2-binary
```

Apply migrations:

```bash
alembic upgrade head
```

Use separate databases for development, testing and production.

Live PostgreSQL migration and concurrency verification must be completed before production deployment.

---

## 11. Automated Testing

Activate the backend virtual environment.

```bash
cd backend

source .venv/bin/activate

python -m pytest -v
```

For a concise test report:

```bash
python -m pytest -q
```

Test coverage includes:

- Authentication and authorization.
- Vehicle and petrol pump validation.
- GPS and geofence verification.
- GPS token security.
- Secure photo upload and retrieval.
- Photo ownership and reuse prevention.
- Mileage calculation.
- First-entry mileage using the vehicle's initial odometer.
- Mileage recalculation after an entry is rejected.
- Fuel entry submission.
- Owner approval and rejection.
- Concurrent submissions and reviews.
- Database migrations.

### Formatting and Style Checks

Activate the backend virtual environment and install the frontend dependencies first. Run these
commands from the repository root or the `backend/` directory:

```bash
make format
make stylecheck
```

`make format` formats Python with Ruff and frontend source with Prettier.
`make stylecheck` runs Ruff and ESLint and checks formatting with Ruff and Prettier.

---

## 12. Manual Testing Checklist

- Owner and operator login.
- Invalid login credentials.
- Role-based access restrictions.
- Vehicle registration and duplicate validation.
- Petrol pump registration and duplicate validation.
- GPS permission denied.
- Location outside authorized geofence.
- GPS accuracy validation.
- GPS token expiry.
- Live camera capture and retake.
- Mandatory photo validation.
- Invalid image rejection.
- Fuel entry submission.
- Invalid and decreasing odometer validation.
- Duplicate submission prevention.
- Mileage calculation for the initial and subsequent entries.
- Mileage recalculation after an owner rejects an entry.
- Owner photo viewing.
- Owner approval and rejection.
- Rejection reason validation.
- Fuel entry history and filters.

---

## 13. Troubleshooting

### Unable to Reach the Server

Confirm that the backend is running on port 8000 and that the frontend API URL is configured correctly.

Check the backend terminal for API errors.

### Gemini Image Reading Returns 502

Successful `POST /api/fuel-entries/upload-photo` responses confirm that the photos were uploaded;
Gemini processes them later when `POST /api/fuel-entries/` is submitted. A 502 from the latter
means the backend could not complete the Gemini reading request. The status alone does not identify
the cause, since some upstream Gemini errors are returned with a generic message.

Check that `GEMINI_API_KEY` in `backend/.env` is valid and enabled for the Gemini API, that
`GEMINI_MODEL` names a model available to that key (default: `gemini-3.1-flash-lite`), and that
the associated Google project has available quota. Also check backend internet access and the
response body's `detail` for timeout or connection messages. Never share or commit the API key.

### Database Schema or Migration Errors

Back up the database and apply pending migrations:

```bash
alembic upgrade head
```

Restart the backend afterward.

### Camera or GPS Not Working

- Allow camera and location permissions in the browser.
- Use localhost for local development.
- Use HTTPS for deployment or testing from another device.
- Ensure the device supports camera and location access.

### Frontend Dependency Issues

```bash
npm ci
npm run build
```

---

## 14. Security and Deployment Notes

- Never commit environment secrets, database files or uploaded photos.
- Configure a private S3 bucket with public access blocked and use IAM roles where possible.
- Use a strong JWT secret.
- Replace all development credentials before deployment.
- Configure restricted CORS origins in production.
- Use HTTPS for frontend and backend communication.
- Use persistent, access-controlled photo storage.
- Maintain regular database and photo backups.
- Browser GPS and camera restrictions reduce misuse but cannot completely prevent device-level spoofing.
- GPS verification tokens are time-limited and bound to the user and pump; they are not single-use tokens.
- Fuel-entry values and evidence photos must be reviewed by an owner before approval.
- Complete live PostgreSQL verification and manual end-to-end testing before production deployment.

---

## 15. Git Branches

| Branch | Purpose |
|---|---|
| main | Integrated backend and frontend |

The current working branch is `main`.

---

## 16. Project Status

Backend and frontend implementation have been integrated into a single repository.

Current remaining activities:

- Complete manual functional testing.
- Verify live PostgreSQL migrations and concurrency.
- Resolve reported bugs.
- Complete production configuration.
- Final review and merge into main.
# Vehicle Fuel & Mileage Tracking System

A role-based fleet fuel monitoring, mileage calculation, GPS verification, OCR validation, and audit management system built with FastAPI and React.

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
| OCR | Tesseract, Pytesseract, Pillow |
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
- Enter odometer reading and fuel quantity.
- Submit fuel entries.
- View own fuel entry history and verification status.

**Owner**

- Secure login.
- Create and manage operator accounts.
- Register fleet vehicles.
- Register authorized petrol pumps.
- View and filter fuel entries.
- View securely stored photos.
- Review GPS location and OCR verification results.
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
| PLATE | Vehicle registration plate |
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
- Dedicated uploaded_photos and entry_photos database tables.

### OCR Verification

Local Tesseract OCR is used to extract numeric readings from odometer and receipt images.

The extracted readings are compared against manually entered values.

| OCR Status | Description |
|---|---|
| MATCH | Extracted reading matches the entered value |
| MISMATCH | Extracted reading differs from the entered value |
| UNREADABLE | Image cannot be reliably interpreted |

Mismatched, unreadable or ambiguous readings are flagged for manual owner review.

OCR does not automatically approve fuel entries.

### Automatic Distance and Mileage Calculation

Distance traveled:

`Distance = Current Odometer - Previous Odometer`

Full-tank mileage:

`Mileage = Distance Since Previous Full Refill / Total Fuel Added Since Previous Full Refill`

Partial refills are included in the next full-tank mileage calculation.

Example:

| Entry | Odometer | Fuel | Refill Type |
|---|---:|---:|---|
| First | 45,000 km | 100 L | Full |
| Second | 45,200 km | 20 L | Partial |
| Third | 45,600 km | 80 L | Full |

Distance = 600 km

Total fuel consumed for calculation = 20 + 80 = 100 L

Mileage = 600 / 100 = **6 km/L**

The first full-tank entry establishes the mileage calculation baseline.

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

### Audit Logging

Audit records track:

- Fuel entry creation.
- OCR verification remarks.
- Owner approval.
- Owner rejection.
- Action timestamps and rejection reasons.

---

## 3. Project Structure

```text
vehicle_management/
├── backend/
│   ├── app/
│   │   ├── core/
│   │   │   ├── config.py
│   │   │   ├── database.py
│   │   │   ├── security.py
│   │   │   ├── geofence.py
│   │   │   └── ocr.py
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
│   ├── .env.example
│   ├── package.json
│   ├── package-lock.json
│   └── vite.config.js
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
- Tesseract OCR.
- Git.
- PostgreSQL (optional for local development).

### Install Tesseract OCR

macOS:

```bash
brew install tesseract
```

Ubuntu/Linux:

```bash
sudo apt update
sudo apt install tesseract-ocr
```

Windows:

Install Tesseract OCR and add its executable directory to the system PATH.

Verify installation:

```bash
tesseract --version
```

---

## 5. Backend Setup

### Step 1: Create Virtual Environment

```bash
cd vehicle_management/backend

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
PETROL_PUMP_DUPLICATE_DISTANCE_METERS=20
NOMINATIM_USER_AGENT="VehicleManagement/1.0 (contact: admin@example.com)"
DEFAULT_GEOFENCE_RADIUS_METERS=100
MAX_ALLOWED_GPS_ACCURACY_METERS=50
ACCESS_TOKEN_EXPIRE_MINUTES=1440
```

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

Expected revision for the current integrated release:

```text
0005_ocr_verification_fields (head)
```

For existing databases, take a backup before applying migrations.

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
cd vehicle_management/frontend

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
7. Review OCR verification and mileage results.
8. Approve or reject the fuel entry.
9. Provide a rejection reason when rejecting an entry.

### Operator Workflow

1. Login as operator.
2. Select a registered vehicle.
3. Select an authorized petrol pump.
4. Allow browser location access.
5. Verify the current GPS location.
6. Capture the license plate photo.
7. Capture the odometer photo.
8. Capture separate live photos of the fuel dispenser display and printed receipt.
9. Enter the current odometer reading.
10. Enter fuel quantity in litres.
11. Select full or partial refill.
12. Submit the fuel entry.
13. View submission status in fuel entry history.

### Backend Processing

1. Validate authentication and role.
2. Validate the GPS verification token.
3. Revalidate the submitted GPS coordinates.
4. Validate vehicle and petrol pump.
5. Validate uploaded photos and ownership.
6. Validate odometer and fuel quantity.
7. Perform OCR verification.
8. Calculate distance and mileage where applicable.
9. Store the fuel entry with PENDING status.
10. Record the audit information.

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

Photo retrieval uses the authenticated application URL; after ownership checks, the backend issues a short-lived private S3 presigned URL. Historical local photos remain in the database and can be moved to S3 using `backend/scripts/migrate_local_photos_to_s3.py`.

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
| fuel_entries | Fuel transactions, GPS, OCR and mileage information |
| uploaded_photos | Secure uploaded photo metadata and ownership |
| entry_photos | Photos associated with fuel entries |
| audit_logs | Entry creation and verification audit records |

### Database Migrations

| Revision | Description |
|---|---|
| 0001 | Initial database schema |
| 0002 | Secure photo storage |
| 0003 | Petrol pump uniqueness constraints |
| 0004 | Photo and petrol pump binding |
| 0005 | OCR verification fields |
| 0006 | Default new photo records to S3 |

Always use Alembic to upgrade an existing database when the schema changes.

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
cd vehicle_management/backend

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
- OCR verification.
- Mileage calculation.
- Fuel entry submission.
- Owner approval and rejection.
- Concurrent submissions and reviews.
- Database migrations.

### Latest Reported Test Results

| Verification | Result |
|---|---|
| Backend automated tests | 140 passed |
| Skipped tests | 1 |
| Frontend production build | Passed |
| Local SQLite OCR migration | Applied successfully |
| Backend and frontend Git integration | Verified |

The live PostgreSQL migration test was skipped because a dedicated PostgreSQL test database was not configured.

Manual end-to-end testing is still required.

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
- OCR matching and mismatching values.
- Unreadable OCR images.
- Full and partial refill mileage calculation.
- Owner photo viewing.
- Owner approval and rejection.
- Rejection reason validation.
- Fuel entry history and filters.

---

## 13. Troubleshooting

### Unable to Reach the Server

Confirm that the backend is running on port 8000 and that the frontend API URL is configured correctly.

Check the backend terminal for API errors.

### Missing OCR Database Columns

If an error such as the following occurs:

```text
no such column: fuel_entries.ocr_odometer_status
```

Back up the database and apply the pending migrations:

```bash
alembic upgrade head
```

Restart the backend afterward.

### Camera or GPS Not Working

- Allow camera and location permissions in the browser.
- Use localhost for local development.
- Use HTTPS for deployment or testing from another device.
- Ensure the device supports camera and location access.

### OCR Not Working

Verify that Tesseract is installed:

```bash
tesseract --version
```

Use clear images with readable numeric values and adequate lighting.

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
- OCR results are advisory and require owner review when uncertain.
- Complete live PostgreSQL verification and manual end-to-end testing before production deployment.

---

## 15. Git Branches

| Branch | Purpose |
|---|---|
| main | Stable release branch |
| feature/fuel-entry-validation | Backend implementation |
| feature/frontend-integration | Frontend implementation |
| feature/full-integration | Combined backend and frontend |

The active development and testing branch is feature/full-integration.

All new changes should be reviewed and tested before merging into main.

---

## 16. Project Status

Backend and frontend implementation have been integrated into a single repository.

Current remaining activities:

- Complete manual functional testing.
- Verify live PostgreSQL migrations and concurrency.
- Resolve reported bugs.
- Validate OCR using real vehicle and fuel receipt images.
- Complete production configuration.
- Final review and merge into main.
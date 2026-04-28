# Playto Pay — Payout Engine

Cross-border payout infrastructure for Indian merchants. Merchants accumulate balance from international customer payments and withdraw to Indian bank accounts.

## Stack

- **Backend**: Django 4.2 + DRF, PostgreSQL, Celery + Redis
- **Frontend**: React 18 + Tailwind CSS
- **Background jobs**: Celery worker + Celery Beat (periodic reaper)

---

## Quick Start (Docker)

```bash
docker-compose up --build
```

- Frontend: http://localhost:3000
- Backend API: http://localhost:8000/api/v1
- Admin: http://localhost:8000/admin

Seed data is loaded automatically on first startup.

---

## Local Development

### Backend

```bash
cd backend

# Create virtualenv
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

pip install -r requirements.txt

# Set up .env
cp .env.example .env
# Edit .env with your DB credentials

# Run migrations
python manage.py migrate

# Seed merchants
python manage.py seed_merchants

# Start Django
python manage.py runserver

# Start Celery worker (separate terminal)
celery -A config worker --loglevel=info

# Start Celery Beat for periodic tasks (separate terminal)
celery -A config beat --loglevel=info --scheduler django_celery_beat.schedulers:DatabaseScheduler
```

### Frontend

```bash
cd frontend
npm install
npm start
```

---

## Environment Variables

```env
SECRET_KEY=your-secret-key
DEBUG=True
DB_NAME=playto_pay
DB_USER=postgres
DB_PASSWORD=postgres
DB_HOST=localhost
DB_PORT=5432
REDIS_URL=redis://localhost:6379/0
ALLOWED_HOSTS=localhost,127.0.0.1
CORS_ALLOW_ALL_ORIGINS=True
```

---

## API Reference

### Merchants

```
GET  /api/v1/merchants/                          List all merchants
GET  /api/v1/merchants/{merchant_id}/            Dashboard (balance, ledger, payouts)
```

### Payouts

```
POST /api/v1/payouts/                            Create payout (spec endpoint)
GET  /api/v1/merchants/{merchant_id}/payouts/    List payouts
POST /api/v1/merchants/{merchant_id}/payouts/    Create payout
GET  /api/v1/merchants/{merchant_id}/payouts/{payout_id}/  Payout detail
```

#### Create Payout Request

```http
POST /api/v1/merchants/{merchant_id}/payouts/
Idempotency-Key: <uuid>
Content-Type: application/json

{
  "amount_paise": 50000,
  "bank_account_id": "<uuid>"
}
```

#### Response (201 Created)

```json
{
  "id": "...",
  "merchant": "...",
  "bank_account": "...",
  "amount_paise": 50000,
  "status": "pending",
  "attempt_count": 0,
  "failure_reason": "",
  "created_at": "...",
  "updated_at": "..."
}
```

---

## Running Tests

```bash
cd backend
python manage.py test payouts
```

Tests cover:
- **Concurrency**: Two simultaneous 60-rupee requests against 100-rupee balance → exactly one succeeds
- **Idempotency**: Same key returns identical response, no duplicate payout
- **State machine**: Illegal transitions (completed→pending, failed→completed) are rejected
- **Balance invariant**: SUM(ledger) always equals displayed balance

---

## Payout Lifecycle

```
pending → processing → completed
                    ↘ failed
```

- **pending**: Funds held, payout queued for processing
- **processing**: Bank transfer in flight
- **completed**: Transfer confirmed, debit ledger entry created
- **failed**: Transfer rejected, held funds automatically released (no ledger debit)

Payouts stuck in `processing` for >30 seconds are retried with exponential backoff (2s, 4s, 8s). After 3 attempts, permanently failed.

---

## Seed Data

Three merchants are seeded with credit history:

| Merchant | Balance |
|---|---|
| Arjun Sharma Design Studio | ₹9,250.00 |
| Priya Nair Freelance Dev | ₹17,500.00 |
| Ravi Kumar Content Agency | ₹6,750.00 |

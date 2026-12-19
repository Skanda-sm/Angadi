# Angadi Khata — Multi-Shop Credit Ledger (Udhaar Khata)

Production-hardened implementation of `Credit_Ledger_System_Design_v2.xlsx` featuring **Installable Mobile PWA**, **Multi-Shop Owner Switching & PostgreSQL RLS Isolation**, and **Voice Command Ledger Entry**.

## Implemented Features & Hardening
- **Multi-Shop & Strict Tenant Isolation**:
  - Shop registration (`POST /api/v1/auth/register-shop` + OTP activation with anti-enumeration & unverified-phone reclaim).
  - Multi-shop owners can create additional shops (`POST /api/v1/shops/mine`) and switch active shop context in one tap (`POST /api/v1/auth/switch-shop`), issuing a fresh shop-scoped JWT.
  - PostgreSQL Row-Level Security (`FORCE ROW LEVEL SECURITY` + `SET LOCAL app.current_shop`), split DB roles (`angadi_migrator` owner vs `angadi_runtime` `NOSUPERUSER NOBYPASSRLS`), composite `(shop_id, customer_id)` foreign key, `TenantManager`, and `404` on foreign-shop access.
- **3-Month Credit Ledger, Immutability & Sync**:
  - Append-only `transactions` table (model guards, PostgreSQL/SQLite `UPDATE`/`DELETE` triggers, and `REVOKE UPDATE, DELETE` from `angadi_runtime`).
  - Exact `Decimal` math, `Idempotency-Key` replay/conflict handling, `SELECT FOR UPDATE` concurrency safety, owner reversals, adjustments/write-offs, and printable PDF receipts (`/transactions/{id}/receipt`).
  - Dynamic 1–12 month calendar window with **Previous balance** row, **Show older entries**, **No payment in 3 months** badge, FIFO ageing, collections trend, CSV/XLSX exports, and DPDP data export/anonymization.
  - Hybrid MongoDB (`customer_ledger_view`) + SQL delta read path with automatic checksum verification and SQL fallback; Celery Beat schedule for `00:00` sync, `01:00`/`02:00`/`04:00` retries, `03:00` reconciliation (1% sample daily, full weekly), and `04:30` token/export cleanup; durable `AuditOutbox` SQL fallback when MongoDB is unavailable.
- **Voice Command Ledger Entry (`POST /api/v1/voice/parse`)**:
  - Supports Web Speech API + text fallback for commands like `"Add 500 for Ramesh for rice"` or `"Suresh paid 1000 by UPI"`, with shop-scoped fuzzy customer matching and mandatory confirm-before-save.
- **Mobile-First Installable PWA**:
  - Dedicated screens for `#/home`, `#/customers`, `#/customers/:id`, `#/transactions`, `#/reports`, `#/reminders`, `#/staff`, `#/settings`, `#/account`, and `#/shops`.
  - Automatic file-hash `sw.js` cache versioning (network-first app shell, never caching `/api/`), `manifest.webmanifest`, one-tap install banner, TOTP 2FA, forced temporary-password change, and optional device PIN lock.
- **Platform Admin Console (`#/admin-login` & `#/platform`)**:
  - Dedicated Platform Admin Portal to inspect all shop owners, owned shops, customer/staff counts, suspend/activate shops or owners, reset owner passwords, and run nightly ledger syncs.
  - **Admin-Only Owner Creation**: Public shop registration is disabled by default (`ALLOW_PUBLIC_REGISTRATION=False`); only the Platform Admin can create new shop owners (`POST /api/v1/platform/owners`).
  - Create an initial admin via `create_platform_admin` CLI or set `BOOTSTRAP_ADMIN_PHONE` and `BOOTSTRAP_ADMIN_PASSWORD` environment variables (with mandatory first-login TOTP 2FA enrollment).

## Quick Start (Local Development)
```powershell
cd c:\Users\Asus\OneDrive\Desktop\Angadi
python backend\manage.py migrate
python backend\manage.py seed_demo
python backend\manage.py runserver 127.0.0.1:8000
```

## Production Stack (Docker Compose)
1. Copy `.env.example` to `.env` and set strong random `DJANGO_SECRET_KEY`, `JWT_SIGNING_KEY`, real `DJANGO_ALLOWED_HOSTS`, DB/Redis/Mongo passwords, and `OTP_PROVIDER` (`msg91` or `twilio`).
2. Start services:
```bash
docker compose up --build -d
```
3. Run PostgreSQL backup & restore verification drills using `scripts/backup_pg.sh` and `scripts/restore_drill.sh`.

## Verification
```powershell
python backend\manage.py test apps.core apps.accounts apps.ledger --verbosity=2
python backend\manage.py run_nightly_sync --reconcile
```

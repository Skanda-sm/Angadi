import random
import threading
from datetime import date, datetime, timedelta
from datetime import timezone as dt_tz
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.db import connection
from django.utils import timezone
from rest_framework.test import APITestCase, APITransactionTestCase

from apps.accounts.models import Plan, Shop, ShopMembership, User
from apps.accounts.services import ensure_default_plans, issue_access_token
from apps.core.clients import reset_client_caches
from apps.core.tenant import shop_tenant_context
from apps.ledger.models import AuditOutbox, Customer, LedgerSyncQueue, LedgerSyncRun, Transaction
from apps.ledger.services.read_service import compute_doc_checksum, get_customer_ledger_view
from apps.ledger.services.sync_service import run_nightly_sync, run_reconciliation
from apps.ledger.window import subtract_calendar_months


class LedgerCoreAnd3MonthTests(APITestCase):
    def setUp(self):
        reset_client_caches()
        self.plan = ensure_default_plans()
        self.owner = User(
            full_name="Test Owner",
            phone="+919555000111",
            role=User.Role.OWNER,
            phone_verified_at=timezone.now(),
        )
        self.owner.set_password("OwnerPass@2026")
        self.owner.save()

        self.shop = Shop.objects.create(
            name="Test Kirana",
            owner_name="Test Owner",
            phone="+919555000111",
            plan=self.plan,
            status=Shop.Status.ACTIVE,
        )
        self.owner.shop = self.shop
        self.owner.save(update_fields=["shop"])
        ShopMembership.objects.create(
            user=self.owner, shop=self.shop, role="OWNER", is_default=True
        )
        self.token, _, _ = issue_access_token(self.owner, self.shop, "OWNER")
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.token}"}

    def _create_cust(self, name="Ramesh", **kwargs):
        return Customer.all_tenants.create(
            shop=self.shop, name=name, created_by=self.owner, **kwargs
        )

    def test_exact_worked_ledger_example_8858_5690_3168(self):
        cust = self._create_cust("Ramesh")
        for idx, amt in enumerate(["1200.00", "2658.00", "3000.00", "2000.00"], start=1):
            r = self.client.post(
                f"/api/v1/customers/{cust.id}/credits",
                {"amount": amt, "description": f"Bill {idx}"},
                format="json",
                HTTP_Idempotency_Key=f"c-{idx}",
                **self.auth,
            )
            self.assertEqual(r.status_code, 201)

        pay = self.client.post(
            f"/api/v1/customers/{cust.id}/payments",
            {"amount": "5690.00", "payment_mode": "UPI", "note": "Partial"},
            format="json",
            HTTP_Idempotency_Key="p-1",
            **self.auth,
        )
        self.assertEqual(pay.status_code, 201)
        self.assertEqual(pay.data["balance_before"], "8858.00")
        self.assertEqual(pay.data["balance_after"], "3168.00")

        # Receipt PDF works
        rec_pdf = self.client.get(
            f"/api/v1/transactions/{pay.data['transaction']['id']}/receipt?format=pdf", **self.auth
        )
        self.assertEqual(rec_pdf.status_code, 200)
        self.assertEqual(rec_pdf["Content-Type"], "application/pdf")

        # Overpayment rejected
        over = self.client.post(
            f"/api/v1/customers/{cust.id}/payments",
            {"amount": "4000.00", "payment_mode": "CASH"},
            format="json",
            HTTP_Idempotency_Key="p-over",
            **self.auth,
        )
        self.assertEqual(over.status_code, 422)
        self.assertEqual(over.data["error"]["code"], "OVERPAYMENT")

        settle = self.client.post(
            f"/api/v1/customers/{cust.id}/payments",
            {"amount": "3168.00", "payment_mode": "CASH"},
            format="json",
            HTTP_Idempotency_Key="p-2",
            **self.auth,
        )
        self.assertEqual(settle.status_code, 201)
        self.assertEqual(settle.data["balance_after"], "0.00")

    def test_plan_limits_customers_and_monthly_transactions(self):
        tiny_plan = Plan.objects.create(
            name="Tiny", max_customers=1, max_staff=1, max_txn_per_month=2
        )
        self.shop.plan = tiny_plan
        self.shop.save(update_fields=["plan"])

        c1 = self.client.post(
            "/api/v1/customers", {"name": "First"}, format="json", **self.auth
        )
        self.assertEqual(c1.status_code, 201)
        c2 = self.client.post(
            "/api/v1/customers", {"name": "Second"}, format="json", **self.auth
        )
        self.assertEqual(c2.status_code, 422)
        self.assertEqual(c2.data["error"]["code"], "PLAN_LIMIT_REACHED")

        cid = c1.data["id"]
        for i in range(2):
            r = self.client.post(
                f"/api/v1/customers/{cid}/credits",
                {"amount": "100.00"},
                format="json",
                HTTP_Idempotency_Key=f"ptxn-{i}",
                **self.auth,
            )
            self.assertEqual(r.status_code, 201)

        over_txn = self.client.post(
            f"/api/v1/customers/{cid}/credits",
            {"amount": "100.00"},
            format="json",
            HTTP_Idempotency_Key="ptxn-over",
            **self.auth,
        )
        self.assertEqual(over_txn.status_code, 422)
        self.assertEqual(over_txn.data["error"]["code"], "PLAN_LIMIT_REACHED")

    def test_xss_safety_and_mongo_operator_injection_rejected(self):
        xss_name = "<script>alert(1)</script>"
        c = self.client.post(
            "/api/v1/customers", {"name": xss_name}, format="json", **self.auth
        )
        self.assertEqual(c.status_code, 201)
        self.assertEqual(c.data["name"], xss_name)
        pdf = self.client.get(f"/api/v1/customers/{c.data['id']}/statement?format=pdf", **self.auth)
        self.assertEqual(pdf.status_code, 200)

        # Mongo operator injection in JSON body or query string rejected
        inj_post = self.client.post(
            f"/api/v1/customers/{c.data['id']}/credits",
            {"amount": "50.00", "extra": {"$ne": None}},
            format="json",
            HTTP_Idempotency_Key="inj-1",
            **self.auth,
        )
        self.assertEqual(inj_post.status_code, 400)

        inj_get = self.client.get('/api/v1/customers?q={"$ne": null}', **self.auth)
        self.assertEqual(inj_get.status_code, 400)

    def test_validation_idempotency_reversal_and_immutability(self):
        cust = self._create_cust("Suresh")

        for bad in ["0", "-50", "10.123", "abc"]:
            r = self.client.post(
                f"/api/v1/customers/{cust.id}/credits",
                {"amount": bad},
                format="json",
                HTTP_Idempotency_Key=f"bad-{bad}",
                **self.auth,
            )
            self.assertEqual(r.status_code, 400)

        past_dt = (timezone.now() - timedelta(days=1)).isoformat()
        r_bd = self.client.post(
            f"/api/v1/customers/{cust.id}/credits",
            {"amount": "100.00", "txn_at": past_dt},
            format="json",
            HTTP_Idempotency_Key="bd-1",
            **self.auth,
        )
        self.assertEqual(r_bd.status_code, 422)
        self.assertEqual(r_bd.data["error"]["code"], "BACKDATE_NOT_ALLOWED")

        r1 = self.client.post(
            f"/api/v1/customers/{cust.id}/credits",
            {"amount": "500.00", "description": "Rice"},
            format="json",
            HTTP_Idempotency_Key="idem-1",
            **self.auth,
        )
        self.assertEqual(r1.status_code, 201)
        r_replay = self.client.post(
            f"/api/v1/customers/{cust.id}/credits",
            {"amount": "500.00", "description": "Rice"},
            format="json",
            HTTP_Idempotency_Key="idem-1",
            **self.auth,
        )
        self.assertEqual(r_replay.status_code, 200)
        self.assertTrue(r_replay.data["idempotent_replay"])

        r_conflict = self.client.post(
            f"/api/v1/customers/{cust.id}/credits",
            {"amount": "600.00", "description": "Rice"},
            format="json",
            HTTP_Idempotency_Key="idem-1",
            **self.auth,
        )
        self.assertEqual(r_conflict.status_code, 409)

        txn_id = r1.data["transaction"]["id"]
        rev1 = self.client.post(
            f"/api/v1/transactions/{txn_id}/reverse",
            {"reason": "Wrong customer"},
            format="json",
            HTTP_Idempotency_Key="rev-1",
            **self.auth,
        )
        self.assertEqual(rev1.status_code, 201)
        self.assertEqual(rev1.data["balance_after"], "0.00")

        rev2 = self.client.post(
            f"/api/v1/transactions/{txn_id}/reverse",
            {"reason": "Second try"},
            format="json",
            HTTP_Idempotency_Key="rev-2",
            **self.auth,
        )
        self.assertEqual(rev2.status_code, 409)

        txn_obj = Transaction.all_tenants.get(id=txn_id)
        with self.assertRaises(PermissionError):
            txn_obj.amount = Decimal("999.00")
            txn_obj.save()
        with self.assertRaises(PermissionError):
            txn_obj.delete()

        with self.assertRaises(Exception):
            with connection.cursor() as cur:
                cur.execute(
                    "UPDATE transactions SET amount = 999 WHERE id = %s",
                    [str(txn_id) if connection.vendor == "postgresql" else str(txn_id).replace("-", "")],
                )

    def test_window_math_month_end_clipping_and_reverse_older_entry(self):
        self.assertEqual(subtract_calendar_months(date(2026, 12, 11), 3), date(2026, 9, 11))
        self.assertEqual(subtract_calendar_months(date(2026, 12, 31), 3), date(2026, 9, 30))
        self.assertEqual(subtract_calendar_months(date(2026, 5, 31), 3), date(2026, 2, 28))

        cust = self._create_cust("Window Example Cust")
        tz = ZoneInfo("Asia/Kolkata")

        def add_at(dt_local, ttype, eff, amt):
            before = cust.current_balance
            after = (before + Decimal(eff) * Decimal(amt)).quantize(Decimal("0.01"))
            eno = cust.entry_count + 1
            t = Transaction.all_tenants.create(
                shop=self.shop,
                customer=cust,
                entry_no=eno,
                txn_type=ttype,
                effect=eff,
                amount=Decimal(amt),
                balance_before=before,
                balance_after=after,
                payment_mode="UPI" if ttype == "PAYMENT" else None,
                txn_at=dt_local.astimezone(dt_tz.utc),
                created_by=self.owner,
                idempotency_key=f"win-{eno}",
                request_hash="h",
            )
            cust.current_balance = after
            cust.entry_count = eno
            if ttype == "PAYMENT":
                cust.last_payment_at = dt_local.astimezone(dt_tz.utc)
            cust.save()
            return t

        add_at(datetime(2026, 6, 5, 11, 0, tzinfo=tz), "CREDIT", 1, "4000.00")
        add_at(datetime(2026, 6, 20, 17, 30, tzinfo=tz), "PAYMENT", -1, "1500.00")
        add_at(datetime(2026, 7, 10, 10, 15, tzinfo=tz), "CREDIT", 1, "2500.00")
        add_at(datetime(2026, 8, 2, 19, 5, tzinfo=tz), "CREDIT", 1, "1800.00")
        add_at(datetime(2026, 8, 25, 12, 0, tzinfo=tz), "PAYMENT", -1, "500.00")
        old_700 = add_at(datetime(2026, 9, 10, 23, 59, 59, tzinfo=tz), "CREDIT", 1, "700.00")
        add_at(datetime(2026, 9, 11, 0, 0, 0, tzinfo=tz), "CREDIT", 1, "1200.00")
        add_at(datetime(2026, 10, 12, 18, 0, tzinfo=tz), "CREDIT", 1, "900.00")
        add_at(datetime(2026, 11, 3, 12, 30, tzinfo=tz), "PAYMENT", -1, "1000.00")
        add_at(datetime(2026, 11, 28, 15, 40, tzinfo=tz), "CREDIT", 1, "650.00")
        add_at(datetime(2026, 12, 10, 17, 20, tzinfo=tz), "CREDIT", 1, "400.00")

        with shop_tenant_context(self.shop.id):
            view = get_customer_ledger_view(self.shop, str(cust.id), as_of_date=date(2026, 12, 11))

        self.assertEqual(view["window"]["from_date"], "2026-09-11")
        self.assertEqual(view["carried_forward"]["amount"], "7000.00")
        self.assertEqual(view["closing_balance"], "9150.00")
        self.assertEqual(view["entries"][-1]["running_balance"], "8200.00")
        self.assertEqual(view["entries"][0]["running_balance"], "9150.00")

        # Reverse an entry older than the window (Test #22)
        rev = self.client.post(
            f"/api/v1/transactions/{old_700.id}/reverse",
            {"reason": "Reverse older bill"},
            format="json",
            HTTP_Idempotency_Key="rev-old-700",
            **self.auth,
        )
        self.assertEqual(rev.status_code, 201)
        self.assertEqual(rev.data["balance_after"], "8450.00")

    def test_unpaid_in_window_exports_collections_reminders_and_dpdp(self):
        overdue_cust = self._create_cust("Overdue Customer", phone="+919888000111")
        Transaction.all_tenants.create(
            shop=self.shop,
            customer=overdue_cust,
            entry_no=1,
            txn_type="CREDIT",
            effect=1,
            amount=Decimal("2500.00"),
            balance_before=Decimal("0.00"),
            balance_after=Decimal("2500.00"),
            txn_at=timezone.now() - timedelta(days=120),
            created_by=self.owner,
            idempotency_key="ov-1",
            request_hash="h",
        )
        overdue_cust.current_balance = Decimal("2500.00")
        overdue_cust.entry_count = 1
        overdue_cust.save()

        # Bulk reminder targets overdue_cust
        bulk = self.client.post(
            "/api/v1/reminders/bulk",
            {"channel": "WHATSAPP", "unpaid_in_window": True},
            format="json",
            **self.auth,
        )
        self.assertEqual(bulk.status_code, 202)
        self.assertEqual(bulk.data["recipients_count"], 1)

        rem_hist = self.client.get("/api/v1/reminders", **self.auth)
        self.assertEqual(rem_hist.status_code, 200)
        self.assertEqual(rem_hist.data["count"], 1)

        # Collections report & XLSX export + signed download
        coll = self.client.get("/api/v1/reports/collections?group_by=day", **self.auth)
        self.assertEqual(coll.status_code, 200)

        exp = self.client.post(
            "/api/v1/reports/exports",
            {"report": "outstanding", "format": "xlsx"},
            format="json",
            **self.auth,
        )
        self.assertEqual(exp.status_code, 202)
        dl = self.client.get(exp.data["url"])
        self.assertEqual(dl.status_code, 200)

        # Pay off and test DPDP export + anonymize
        self.client.post(
            f"/api/v1/customers/{overdue_cust.id}/payments",
            {"amount": "2500.00", "payment_mode": "CASH"},
            format="json",
            HTTP_Idempotency_Key="ov-settle",
            **self.auth,
        )
        dpdp_exp = self.client.get(f"/api/v1/customers/{overdue_cust.id}/export", **self.auth)
        self.assertEqual(dpdp_exp.status_code, 200)
        self.assertEqual(len(dpdp_exp.data["transactions"]), 2)

        anon = self.client.post(f"/api/v1/customers/{overdue_cust.id}/anonymize", **self.auth)
        self.assertEqual(anon.status_code, 200)
        overdue_cust.refresh_from_db()
        self.assertIsNone(overdue_cust.phone)
        self.assertIsNotNone(overdue_cust.deleted_at)

    def test_sync_when_mongo_down_marks_partial_and_audit_outbox_persists(self):
        cust = self._create_cust("Sync Fallback Cust")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                f"/api/v1/customers/{cust.id}/credits",
                {"amount": "300.00"},
                format="json",
                HTTP_Idempotency_Key="sync-down-1",
                **self.auth,
            )
        # AuditOutbox captured the event while MongoDB is unavailable
        self.assertTrue(AuditOutbox.objects.filter(shop_id=self.shop.id).exists())

        with patch("apps.ledger.services.sync_service.get_mongo_db", return_value=None):
            run = run_nightly_sync(trigger=LedgerSyncRun.Trigger.MANUAL, target_shop_id=self.shop.id)
        self.assertEqual(run.status, LedgerSyncRun.Status.PARTIAL)
        # Queue row remains pending when MongoDB is down!
        self.assertTrue(
            LedgerSyncQueue.all_tenants.filter(shop=self.shop, customer=cust, processed_at__isnull=True).exists()
        )

        # Reconciliation detects a SQL vs balance mismatch if ever corrupted
        rec = run_reconciliation(full=True)
        self.assertEqual(len(rec["mismatches"]), 0)

    def test_random_property_balance_identity(self):
        cust = self._create_cust("Property Test")
        rng = random.Random(42)
        for i in range(40):
            if cust.current_balance > Decimal("50.00") and rng.random() < 0.45:
                max_pay = float(cust.current_balance)
                amt = f"{rng.uniform(1, max_pay):.2f}"
                self.client.post(
                    f"/api/v1/customers/{cust.id}/payments",
                    {"amount": amt, "payment_mode": "UPI"},
                    format="json",
                    HTTP_Idempotency_Key=f"prop-{i}",
                    **self.auth,
                )
            else:
                amt = f"{rng.uniform(10, 500):.2f}"
                self.client.post(
                    f"/api/v1/customers/{cust.id}/credits",
                    {"amount": amt},
                    format="json",
                    HTTP_Idempotency_Key=f"prop-{i}",
                    **self.auth,
                )
            cust.refresh_from_db()

        txns = list(Transaction.all_tenants.filter(customer=cust).order_by("entry_no"))
        self.assertEqual([t.entry_no for t in txns], list(range(1, cust.entry_count + 1)))
        sql_sum = sum(Decimal(t.effect) * t.amount for t in txns)
        self.assertEqual(sql_sum, cust.current_balance)

    def test_voice_command_parsing_and_shop_isolation(self):
        ramesh = self._create_cust("Ramesh Kumar")
        suresh = self._create_cust("Suresh Gowda")

        other_owner = User(full_name="Other", phone="+919444333222", role="OWNER")
        other_owner.set_password("StrongPass@2026")
        other_owner.save()
        other_shop = Shop.objects.create(
            name="Other Shop", owner_name="Other", phone="+919444333222", plan=self.plan, status="ACTIVE"
        )
        Customer.all_tenants.create(
            shop=other_shop, name="Secret Shop2 Person", created_by=other_owner
        )

        v1 = self.client.post(
            "/api/v1/voice/parse",
            {"transcript": "Add 500 for Ramesh for rice and oil"},
            format="json",
            **self.auth,
        )
        self.assertEqual(v1.status_code, 200)
        self.assertEqual(v1.data["intent"], "CREDIT")
        self.assertEqual(v1.data["amount"], "500.00")
        self.assertEqual(v1.data["matched_customer"]["id"], str(ramesh.id))
        self.assertIn("rice", v1.data["description"].lower())

        v2 = self.client.post(
            "/api/v1/voice/parse",
            {"transcript": "Suresh paid two thousand five hundred by UPI"},
            format="json",
            **self.auth,
        )
        self.assertEqual(v2.status_code, 200)
        self.assertEqual(v2.data["intent"], "PAYMENT")
        self.assertEqual(v2.data["amount"], "2500.00")
        self.assertEqual(v2.data["payment_mode"], "UPI")
        self.assertEqual(v2.data["matched_customer"]["id"], str(suresh.id))

        v_iso = self.client.post(
            "/api/v1/voice/parse",
            {"transcript": "Add 100 for Secret Shop2 Person"},
            format="json",
            **self.auth,
        )
        self.assertEqual(v_iso.status_code, 200)
        self.assertIsNone(v_iso.data["matched_customer"])

    def test_mongo_snapshot_sql_delta_and_corrupt_fallback(self):
        from apps.ledger.window import compute_ledger_window

        cust = self._create_cust("Mongo Hybrid Cust")
        self.client.post(
            f"/api/v1/customers/{cust.id}/credits",
            {"amount": "500.00", "description": "Old snapshot entry"},
            format="json",
            HTTP_Idempotency_Key="mh-1",
            **self.auth,
        )
        cust.refresh_from_db()
        txn1 = Transaction.all_tenants.get(customer=cust, entry_no=1)
        _, today_local, from_date, _ = compute_ledger_window(self.shop)

        self.client.post(
            f"/api/v1/customers/{cust.id}/credits",
            {"amount": "250.00", "description": "Today SQL delta"},
            format="json",
            HTTP_Idempotency_Key="mh-2",
            **self.auth,
        )
        cust.refresh_from_db()

        valid_doc = {
            "shop_id": str(self.shop.id),
            "customer_id": str(cust.id),
            "schema_version": 1,
            "window": {"months": 3, "from_date": from_date.isoformat(), "built_for_date": today_local.isoformat()},
            "carried_forward": {"amount": "0.00", "credit_total": "0.00", "payment_total": "0.00", "entries_count": 0},
            "entries": [
                {
                    "entry_no": 1,
                    "txn_id": str(txn1.id),
                    "type": "CREDIT",
                    "effect": 1,
                    "amount": "500.00",
                    "running_balance": "500.00",
                    "txn_at": txn1.txn_at.isoformat(),
                    "recorded_at": txn1.created_at.isoformat(),
                    "description": "Old snapshot entry",
                }
            ],
            "closing_balance": "500.00",
            "sync": {"last_entry_no": 1, "checksum": compute_doc_checksum(str(cust.id), 1, Decimal("500.00"))},
        }

        class FakeCol:
            def __init__(self, doc):
                self._doc = doc
            def find_one(self, *args, **kwargs):
                return self._doc

        class FakeMongo:
            def __init__(self, doc):
                self.customer_ledger_view = FakeCol(doc)

        with patch("apps.ledger.services.read_service.get_mongo_db", return_value=FakeMongo(valid_doc)):
            res = self.client.get(f"/api/v1/customers/{cust.id}/ledger", **self.auth)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.data["source"], "mongo+sql_delta")
            self.assertEqual(res.data["closing_balance"], "750.00")

        corrupt_doc = {**valid_doc, "closing_balance": "9999.00"}
        with patch("apps.ledger.services.read_service.get_mongo_db", return_value=FakeMongo(corrupt_doc)):
            res_fb = self.client.get(f"/api/v1/customers/{cust.id}/ledger", **self.auth)
            self.assertEqual(res_fb.status_code, 200)
            self.assertEqual(res_fb.data["source"], "sql")
            self.assertEqual(res_fb.data["closing_balance"], "750.00")

    def test_postgresql_raw_sql_rls_isolation_when_on_postgres(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL RLS raw-SQL test runs in PostgreSQL CI environment.")
        self._create_cust("PG RLS Customer")
        with connection.cursor() as cur:
            cur.execute("RESET app.current_shop;")
            cur.execute("SET LOCAL ROLE angadi_runtime;")
            cur.execute("SELECT COUNT(*) FROM customers;")
            count = cur.fetchone()[0]
            self.assertEqual(count, 0)


class ConcurrencyTests(APITransactionTestCase):
    def _post_teardown(self):
        if connection.vendor == "sqlite":
            with connection.cursor() as cur:
                cur.execute("DROP TRIGGER IF EXISTS trg_transactions_no_delete;")
        else:
            with connection.cursor() as cur:
                cur.execute("ALTER TABLE transactions DISABLE TRIGGER trg_transactions_no_delete;")
        super()._post_teardown()
        if connection.vendor == "sqlite":
            with connection.cursor() as cur:
                cur.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS trg_transactions_no_delete
                    BEFORE DELETE ON transactions
                    BEGIN
                        SELECT RAISE(ABORT, 'transactions table is append-only: DELETE forbidden');
                    END;
                    """
                )
        else:
            with connection.cursor() as cur:
                cur.execute("ALTER TABLE transactions ENABLE TRIGGER trg_transactions_no_delete;")

    def test_20_concurrent_payments_on_1000_balance(self):
        plan = ensure_default_plans()
        owner = User(full_name="Conc Owner", phone="+919777000888", role="OWNER", phone_verified_at=timezone.now())
        owner.set_password("ConcPass@2026")
        owner.save()
        shop = Shop.objects.create(
            name="Concurrent Shop", owner_name="Conc Owner", phone="+919777000888", plan=plan, status="ACTIVE"
        )
        owner.shop = shop
        owner.save()
        ShopMembership.objects.create(user=owner, shop=shop, role="OWNER", is_default=True)
        cust = Customer.all_tenants.create(
            shop=shop, name="Conc Cust", current_balance=Decimal("1000.00"), entry_count=1, created_by=owner
        )
        Transaction.all_tenants.create(
            shop=shop,
            customer=cust,
            entry_no=1,
            txn_type="CREDIT",
            effect=1,
            amount=Decimal("1000.00"),
            balance_before=Decimal("0.00"),
            balance_after=Decimal("1000.00"),
            created_by=owner,
            idempotency_key="init-conc",
            request_hash="h",
        )
        token, _, _ = issue_access_token(owner, shop, "OWNER")

        results = []
        lock = threading.Lock()

        def do_pay(idx):
            from rest_framework.test import APIClient

            c = APIClient()
            r = c.post(
                f"/api/v1/customers/{cust.id}/payments",
                {"amount": "100.00", "payment_mode": "CASH"},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {token}",
                HTTP_Idempotency_Key=f"conc-pay-{idx}",
            )
            with lock:
                results.append(r.status_code)

        # 20 simultaneous payments of 100 on a 1,000 balance -> 10 succeed (201), 10 rejected (422 OVERPAYMENT)
        threads = [threading.Thread(target=do_pay, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(results.count(201), 10)
        self.assertEqual(results.count(422), 10)
        cust.refresh_from_db()
        self.assertEqual(cust.current_balance, Decimal("0.00"))
        self.assertEqual(cust.entry_count, 11)
        entry_nos = list(
            Transaction.all_tenants.filter(customer=cust).order_by("entry_no").values_list("entry_no", flat=True)
        )
        self.assertEqual(entry_nos, list(range(1, 12)))

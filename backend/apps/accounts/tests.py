import json
from datetime import timedelta

import jwt
import pyotp
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.accounts.models import Plan, RefreshToken, Shop, ShopMembership, User
from apps.accounts.services import ensure_default_plans
from apps.core.clients import reset_client_caches
from apps.ledger.models import Customer, Transaction


class AccountsSecurityAndMultiShopTests(APITestCase):
    def setUp(self):
        reset_client_caches()
        self.plan = ensure_default_plans()

        self.owner_a = User(
            full_name="Owner A",
            phone="+919000000001",
            role=User.Role.OWNER,
            phone_verified_at=timezone.now(),
        )
        self.owner_a.set_password("StrongPass@2026")
        self.owner_a.save()

        self.shop_a = Shop.objects.create(
            name="Shop A Kirana",
            owner_name="Owner A",
            phone="+919000000001",
            plan=self.plan,
            status=Shop.Status.ACTIVE,
        )
        self.owner_a.shop = self.shop_a
        self.owner_a.save(update_fields=["shop"])
        ShopMembership.objects.create(
            user=self.owner_a, shop=self.shop_a, role="OWNER", is_default=True
        )

        self.staff_a = User(
            shop=self.shop_a,
            full_name="Staff A",
            phone="+919000000002",
            role=User.Role.STAFF,
            phone_verified_at=timezone.now(),
        )
        self.staff_a.set_password("StrongPass@2026")
        self.staff_a.save()
        ShopMembership.objects.create(
            user=self.staff_a, shop=self.shop_a, role="STAFF", is_default=True
        )

        self.owner_b = User(
            full_name="Owner B",
            phone="+919000000003",
            role=User.Role.OWNER,
            phone_verified_at=timezone.now(),
        )
        self.owner_b.set_password("StrongPass@2026")
        self.owner_b.save()
        self.shop_b = Shop.objects.create(
            name="Shop B Electronics",
            owner_name="Owner B",
            phone="+919000000003",
            plan=self.plan,
            status=Shop.Status.ACTIVE,
        )
        self.owner_b.shop = self.shop_b
        self.owner_b.save(update_fields=["shop"])
        ShopMembership.objects.create(
            user=self.owner_b, shop=self.shop_b, role="OWNER", is_default=True
        )
        self.cust_b = Customer.all_tenants.create(
            shop=self.shop_b, name="Shop B Secret Customer", created_by=self.owner_b
        )
        self.txn_b = Transaction.all_tenants.create(
            shop=self.shop_b,
            customer=self.cust_b,
            entry_no=1,
            txn_type="CREDIT",
            effect=1,
            amount="100.00",
            balance_before="0.00",
            balance_after="100.00",
            created_by=self.owner_b,
            idempotency_key="shopb-init",
            request_hash="h",
        )
        self.cust_b.current_balance = "100.00"
        self.cust_b.entry_count = 1
        self.cust_b.save()

    def _login(self, phone, password, totp_code=None):
        body = {"phone": phone, "password": password}
        if totp_code:
            body["totp_code"] = totp_code
        return self.client.post("/api/v1/auth/login", body, format="json")

    def test_public_registration_blocked_unless_explicitly_enabled(self):
        # Default: only Platform Admin can create new owners
        blocked = self.client.post(
            "/api/v1/auth/register-shop",
            {
                "shop_name": "Unauthorized Shop",
                "owner_name": "Random",
                "phone": "9888877777",
                "password": "StrongNewPass@2026",
                "accept_terms": True,
            },
            format="json",
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.data["error"]["code"], "REGISTRATION_DISABLED")

    @override_settings(ALLOW_PUBLIC_REGISTRATION=True, OTP_DEV_ECHO=True)
    def test_register_shop_verify_otp_and_unverified_reclaim_anti_enumeration(self):
        res = self.client.post(
            "/api/v1/auth/register-shop",
            {
                "shop_name": "New Corner Shop",
                "owner_name": "Raju",
                "phone": "9888877777",
                "password": "StrongNewPass@2026",
                "accept_terms": True,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)

        # Unverified phone is NOT held forever; another attempt replaces pending registration cleanly
        res_retry = self.client.post(
            "/api/v1/auth/register-shop",
            {
                "shop_name": "Updated Corner Shop",
                "owner_name": "Raju",
                "phone": "9888877777",
                "password": "StrongNewPass@2026",
                "accept_terms": True,
            },
            format="json",
        )
        self.assertEqual(res_retry.status_code, 201)
        dev_otp = res_retry.data["dev_otp"]

        verify = self.client.post(
            "/api/v1/auth/verify-otp",
            {"phone": "9888877777", "otp": dev_otp},
            format="json",
        )
        self.assertEqual(verify.status_code, 200)
        self.assertEqual(verify.data["shop"]["status"], "ACTIVE")

        # Re-registering an already verified phone returns generic 202 (anti-enumeration)
        enum_res = self.client.post(
            "/api/v1/auth/register-shop",
            {
                "shop_name": "Probe Shop",
                "owner_name": "Attacker",
                "phone": "9888877777",
                "password": "StrongNewPass@2026",
                "accept_terms": True,
            },
            format="json",
        )
        self.assertEqual(enum_res.status_code, 202)

    def test_login_lockout_and_rate_limit(self):
        unknown_res = self._login("9111111111", "WrongPass123!")
        self.assertEqual(unknown_res.status_code, 401)

        for _ in range(4):
            r = self._login("+919000000001", "WrongPass123!")
            self.assertEqual(r.status_code, 401)
            self.assertEqual(r.data["error"]["message"], unknown_res.data["error"]["message"])

        locked = self._login("+919000000001", "WrongPass123!")
        self.assertEqual(locked.status_code, 423)

        # Hammering login hits IP rate limit (20/min) -> 429
        hit_429 = False
        for idx in range(22):
            res = self._login(f"91111111{idx:02d}", "WrongPass123!")
            if res.status_code == 429:
                hit_429 = True
                break
        self.assertTrue(hit_429)

    def test_jwt_tamper_alg_none_and_logout_denylist(self):
        login = self._login("+919000000001", "StrongPass@2026")
        token = login.data["access_token"]

        alg_none_tok = jwt.encode(
            {"sub": str(self.owner_a.id), "role": "OWNER", "jti": "x", "iat": 1, "exp": 9999999999},
            key="",
            algorithm="none",
        )
        r_none = self.client.get("/api/v1/customers", HTTP_AUTHORIZATION=f"Bearer {alg_none_tok}")
        self.assertEqual(r_none.status_code, 401)

        r_ok = self.client.get("/api/v1/customers", HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(r_ok.status_code, 200)

        r_out = self.client.post("/api/v1/auth/logout", HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(r_out.status_code, 204)

        r_after = self.client.get("/api/v1/customers", HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(r_after.status_code, 401)

    def test_refresh_rotation_grace_window_and_reuse_revocation(self):
        login = self._login("+919000000001", "StrongPass@2026")
        old_cookie = login.cookies["angadi_refresh"].value

        self.client.cookies["angadi_refresh"] = old_cookie
        r1 = self.client.post("/api/v1/auth/refresh", HTTP_X_REQUESTED_WITH="AngadiSPA")
        self.assertEqual(r1.status_code, 200)
        new_cookie = r1.cookies["angadi_refresh"].value
        self.assertNotEqual(old_cookie, new_cookie)

        # Parallel refresh within 10s grace window succeeds
        self.client.cookies["angadi_refresh"] = old_cookie
        r_grace = self.client.post("/api/v1/auth/refresh", HTTP_X_REQUESTED_WITH="AngadiSPA")
        self.assertEqual(r_grace.status_code, 200)

        RefreshToken.objects.filter(user=self.owner_a).update(
            replaced_at=timezone.now() - timedelta(seconds=20)
        )
        self.client.cookies["angadi_refresh"] = old_cookie
        r_theft = self.client.post("/api/v1/auth/refresh", HTTP_X_REQUESTED_WITH="AngadiSPA")
        self.assertEqual(r_theft.status_code, 401)

        self.client.cookies["angadi_refresh"] = new_cookie
        r_revoked = self.client.post("/api/v1/auth/refresh", HTTP_X_REQUESTED_WITH="AngadiSPA")
        self.assertEqual(r_revoked.status_code, 401)

    def test_staff_role_restrictions_plan_limit_and_forced_password_change(self):
        owner_login = self._login("+919000000001", "StrongPass@2026")
        owner_tok = owner_login.data["access_token"]
        staff_login = self._login("+919000000002", "StrongPass@2026")
        staff_tok = staff_login.data["access_token"]

        for method, path in [
            ("GET", "/api/v1/staff"),
            ("PATCH", "/api/v1/shop"),
            ("GET", "/api/v1/reports/long-overdue"),
            ("GET", "/api/v1/reports/ageing"),
            ("GET", "/api/v1/reports/collections"),
            ("POST", "/api/v1/reminders/bulk"),
        ]:
            res = self.client.generic(
                method,
                path,
                data=json.dumps({}) if method in ("PATCH", "POST") else "",
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {staff_tok}",
            )
            self.assertEqual(res.status_code, 403)

        # Free plan allows max 3 staff (1 already exists, add 2 more, 4th blocked with 422)
        for i in range(2):
            cr = self.client.post(
                "/api/v1/staff",
                {"full_name": f"Extra {i}", "phone": f"90000001{i}0", "password": "StrongPass@2026"},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {owner_tok}",
            )
            self.assertEqual(cr.status_code, 201)
        over_staff = self.client.post(
            "/api/v1/staff",
            {"full_name": "Extra 3", "phone": "9000000199", "password": "StrongPass@2026"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {owner_tok}",
        )
        self.assertEqual(over_staff.status_code, 422)
        self.assertEqual(over_staff.data["error"]["code"], "PLAN_LIMIT_REACHED")

        # Owner resets Staff A's password -> must_change_password enforced
        rst = self.client.post(
            f"/api/v1/staff/{self.staff_a.id}/reset-password",
            {"new_password": "TempPass@2026"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {owner_tok}",
        )
        self.assertEqual(rst.status_code, 204)

        s_login2 = self._login("+919000000002", "TempPass@2026")
        self.assertTrue(s_login2.data["user"]["must_change_password"])
        temp_tok = s_login2.data["access_token"]

        blocked = self.client.get("/api/v1/customers", HTTP_AUTHORIZATION=f"Bearer {temp_tok}")
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.data["error"]["code"], "PASSWORD_CHANGE_REQUIRED")

        chg = self.client.post(
            "/api/v1/auth/change-password",
            {"old_password": "TempPass@2026", "new_password": "FinalStaffPass@2026"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {temp_tok}",
        )
        self.assertEqual(chg.status_code, 204)

        s_login3 = self._login("+919000000002", "FinalStaffPass@2026")
        self.assertFalse(s_login3.data["user"]["must_change_password"])
        ok_after = self.client.get(
            "/api/v1/customers", HTTP_AUTHORIZATION=f"Bearer {s_login3.data['access_token']}"
        )
        self.assertEqual(ok_after.status_code, 200)

    def test_owner_totp_2fa_and_platform_admin_console(self):
        # Owner enables 2FA
        tok = self._login("+919000000001", "StrongPass@2026").data["access_token"]
        setup = self.client.post("/api/v1/auth/2fa/setup", HTTP_AUTHORIZATION=f"Bearer {tok}")
        self.assertEqual(setup.status_code, 200)
        secret = setup.data["secret"]
        code = pyotp.TOTP(secret).now()
        ver = self.client.post(
            "/api/v1/auth/2fa/verify", {"totp_code": code}, format="json", HTTP_AUTHORIZATION=f"Bearer {tok}"
        )
        self.assertEqual(ver.status_code, 200)

        # Login without TOTP fails with TOTP_REQUIRED; with code succeeds
        no_totp = self._login("+919000000001", "StrongPass@2026")
        self.assertEqual(no_totp.status_code, 401)
        self.assertEqual(no_totp.data["error"]["code"], "TOTP_REQUIRED")

        with_totp = self._login("+919000000001", "StrongPass@2026", totp_code=pyotp.TOTP(secret).now())
        self.assertEqual(with_totp.status_code, 200)

        # Platform Admin setup & console endpoints
        admin_secret = pyotp.random_base32()
        admin = User(
            full_name="Plat Admin",
            phone="+919999999999",
            role=User.Role.PLATFORM_ADMIN,
            totp_secret=admin_secret,
            is_2fa_enabled=True,
            phone_verified_at=timezone.now(),
        )
        admin.set_password("AdminPass@2026")
        admin.save()

        adm_login = self._login("+919999999999", "AdminPass@2026", totp_code=pyotp.TOTP(admin_secret).now())
        self.assertEqual(adm_login.status_code, 200)
        adm_tok = adm_login.data["access_token"]

        shops_res = self.client.get("/api/v1/platform/shops", HTTP_AUTHORIZATION=f"Bearer {adm_tok}")
        self.assertEqual(shops_res.status_code, 200)
        self.assertGreaterEqual(shops_res.data["count"], 2)

        metrics = self.client.get("/api/v1/platform/metrics", HTTP_AUTHORIZATION=f"Bearer {adm_tok}")
        self.assertEqual(metrics.status_code, 200)
        self.assertIn("shops", metrics.data)

        # Suspend & activate Shop B
        susp = self.client.post(
            f"/api/v1/platform/shops/{self.shop_b.id}/suspend",
            {"reason": "Verification check"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {adm_tok}",
        )
        self.assertEqual(susp.status_code, 200)
        self.assertEqual(susp.data["status"], "SUSPENDED")

        act = self.client.post(
            f"/api/v1/platform/shops/{self.shop_b.id}/activate",
            HTTP_AUTHORIZATION=f"Bearer {adm_tok}",
        )
        self.assertEqual(act.status_code, 200)
        self.assertEqual(act.data["status"], "ACTIVE")

        reb = self.client.post(
            f"/api/v1/platform/shops/{self.shop_b.id}/ledger-rebuild",
            HTTP_AUTHORIZATION=f"Bearer {adm_tok}",
        )
        self.assertEqual(reb.status_code, 202)

        # Platform Admin lists all owners and creates a new owner + shop
        owners_list = self.client.get("/api/v1/platform/owners", HTTP_AUTHORIZATION=f"Bearer {adm_tok}")
        self.assertEqual(owners_list.status_code, 200)
        self.assertGreaterEqual(owners_list.data["count"], 2)

        new_owner_res = self.client.post(
            "/api/v1/platform/owners",
            {
                "owner_name": "Admin Created Owner",
                "phone": "9811122233",
                "password": "NewOwnerPass@2026",
                "shop_name": "Admin Created Store",
                "city": "Bengaluru",
            },
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {adm_tok}",
        )
        self.assertEqual(new_owner_res.status_code, 201)
        new_owner_id = new_owner_res.data["id"]
        self.assertEqual(len(new_owner_res.data["shops"]), 1)

        # Shop owner cannot access platform/owners
        owner_forbidden = self.client.get("/api/v1/platform/owners", HTTP_AUTHORIZATION=f"Bearer {tok}")
        self.assertEqual(owner_forbidden.status_code, 403)

        # Admin can disable & re-enable owner
        deact = self.client.post(
            f"/api/v1/platform/owners/{new_owner_id}/deactivate",
            HTTP_AUTHORIZATION=f"Bearer {adm_tok}",
        )
        self.assertEqual(deact.status_code, 200)
        self.assertFalse(deact.data["is_active"])

        react = self.client.post(
            f"/api/v1/platform/owners/{new_owner_id}/activate",
            HTTP_AUTHORIZATION=f"Bearer {adm_tok}",
        )
        self.assertEqual(react.status_code, 200)
        self.assertTrue(react.data["is_active"])

        # Newly created owner can log in cleanly
        new_login = self._login("+919811122233", "NewOwnerPass@2026")
        self.assertEqual(new_login.status_code, 200)
        self.assertEqual(new_login.data["shop"]["name"], "Admin Created Store")

        # bootstrap_admin creates PLATFORM_ADMIN idempotently from env vars
        from io import StringIO
        import os
        from unittest.mock import patch
        from django.core.management import call_command

        with patch.dict(
            os.environ,
            {
                "BOOTSTRAP_ADMIN_PHONE": "9700011122",
                "BOOTSTRAP_ADMIN_PASSWORD": "BootAdminPass@2026",
                "BOOTSTRAP_ADMIN_NAME": "Super Admin",
            },
        ):
            call_command("bootstrap_admin", stdout=StringIO())
            call_command("bootstrap_admin", stdout=StringIO())
        booted = User.objects.get(phone="+919700011122")
        self.assertEqual(booted.role, User.Role.PLATFORM_ADMIN)

        # IP allow-list blocks unauthorized admin IP
        with override_settings(PLATFORM_ADMIN_ALLOWED_IPS=["10.99.99.99"]):
            blocked_ip = self.client.get("/api/v1/platform/shops", HTTP_AUTHORIZATION=f"Bearer {adm_tok}")
            self.assertEqual(blocked_ip.status_code, 403)
            self.assertEqual(blocked_ip.data["error"]["code"], "IP_NOT_ALLOWED")

    def test_one_time_admin_setup_endpoint_locks_after_first_admin(self):
        # Initially 0 platform admins -> needs_setup is True
        st1 = self.client.get("/api/v1/auth/admin-setup")
        self.assertEqual(st1.status_code, 200)
        self.assertTrue(st1.data["needs_setup"])

        cr = self.client.post(
            "/api/v1/auth/admin-setup/create",
            {"full_name": "First Admin", "phone": "9600011122", "password": "FirstAdminPass@2026"},
            format="json",
        )
        self.assertEqual(cr.status_code, 201)
        self.assertIn("totp_setup", cr.data)

        # Newly created admin can access the Platform Console right away without mandatory 2FA
        owners_ok = self.client.get(
            "/api/v1/platform/owners",
            HTTP_AUTHORIZATION=f"Bearer {cr.data['access_token']}",
        )
        self.assertEqual(owners_ok.status_code, 200)

        # Now needs_setup is False and 2nd setup attempt is blocked (403)
        st2 = self.client.get("/api/v1/auth/admin-setup")
        self.assertFalse(st2.data["needs_setup"])
        cr2 = self.client.post(
            "/api/v1/auth/admin-setup/create",
            {"full_name": "Hijack Admin", "phone": "9600099999", "password": "FirstAdminPass@2026"},
            format="json",
        )
        self.assertEqual(cr2.status_code, 403)
        self.assertEqual(cr2.data["error"]["code"], "ADMIN_ALREADY_EXISTS")

    def test_full_tenant_isolation_sweep_and_multi_shop_switching(self):
        tok_a = self._login("+919000000001", "StrongPass@2026").data["access_token"]
        auth = {"HTTP_AUTHORIZATION": f"Bearer {tok_a}"}

        # Every Shop B resource accessed with Shop A token must return 404
        sweep = [
            ("GET", f"/api/v1/customers/{self.cust_b.id}", None),
            ("PATCH", f"/api/v1/customers/{self.cust_b.id}", {"name": "Hacked"}),
            ("GET", f"/api/v1/customers/{self.cust_b.id}/balance", None),
            ("GET", f"/api/v1/customers/{self.cust_b.id}/ledger", None),
            ("GET", f"/api/v1/customers/{self.cust_b.id}/ledger/older", None),
            ("GET", f"/api/v1/customers/{self.cust_b.id}/statement", None),
            ("GET", f"/api/v1/customers/{self.cust_b.id}/export", None),
            ("POST", f"/api/v1/customers/{self.cust_b.id}/credits", {"amount": "10.00"}),
            ("POST", f"/api/v1/customers/{self.cust_b.id}/payments", {"amount": "10.00", "payment_mode": "CASH"}),
            ("POST", f"/api/v1/customers/{self.cust_b.id}/adjustments", {"direction": "DECREASE", "amount": "10.00", "reason": "x"}),
            ("POST", f"/api/v1/customers/{self.cust_b.id}/reminders", {"channel": "WHATSAPP"}),
            ("GET", f"/api/v1/transactions/{self.txn_b.id}", None),
            ("GET", f"/api/v1/transactions/{self.txn_b.id}/receipt", None),
            ("POST", f"/api/v1/transactions/{self.txn_b.id}/reverse", {"reason": "x"}),
        ]
        for idx, (method, path, body) in enumerate(sweep):
            res = self.client.generic(
                method,
                path,
                data=json.dumps(body) if body is not None else "",
                content_type="application/json",
                HTTP_Idempotency_Key=f"sweep-{idx}",
                **auth,
            )
            self.assertEqual(res.status_code, 404, f"Expected 404 for {method} {path}, got {res.status_code}")

        # Owner A creates a 2nd shop and switches into it
        shop2_res = self.client.post(
            "/api/v1/shops/mine",
            {"name": "Owner A Branch 2", "city": "Mysuru"},
            format="json",
            **auth,
        )
        self.assertEqual(shop2_res.status_code, 201)
        shop2_id = shop2_res.data["shop"]["id"]

        switch_res = self.client.post(
            "/api/v1/auth/switch-shop",
            {"shop_id": shop2_id},
            format="json",
            **auth,
        )
        self.assertEqual(switch_res.status_code, 200)
        tok_a2 = switch_res.data["access_token"]
        self.assertEqual(switch_res.data["shop"]["id"], shop2_id)
        branch2_custs = self.client.get("/api/v1/customers", HTTP_AUTHORIZATION=f"Bearer {tok_a2}")
        self.assertEqual(branch2_custs.data["count"], 0)

import os

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.serializers import normalize_phone
from apps.accounts.services import ensure_default_plans


class Command(BaseCommand):
    help = "Ensure default plans exist and optionally bootstrap initial PLATFORM_ADMIN from env vars."

    def handle(self, *args, **options):
        ensure_default_plans()
        raw_phone = os.environ.get("BOOTSTRAP_ADMIN_PHONE", "").strip()
        raw_pass = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "").strip()
        if not raw_phone or not raw_pass:
            return

        phone = normalize_phone(raw_phone)
        name = os.environ.get("BOOTSTRAP_ADMIN_NAME", "Platform Admin").strip() or "Platform Admin"
        totp_secret = os.environ.get("BOOTSTRAP_ADMIN_TOTP_SECRET", "").strip()

        existing = User.objects.filter(phone=phone).first()
        if existing:
            return

        admin = User(
            shop=None,
            full_name=name[:120],
            phone=phone,
            role=User.Role.PLATFORM_ADMIN,
            phone_verified_at=timezone.now(),
            totp_secret=totp_secret,
            is_2fa_enabled=bool(totp_secret),
        )
        admin.set_password(raw_pass)
        admin.save()
        self.stdout.write(self.style.SUCCESS(f"Bootstrapped PLATFORM_ADMIN {phone}"))

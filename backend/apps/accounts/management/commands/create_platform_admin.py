import pyotp
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.serializers import normalize_phone, validate_strong_password


class Command(BaseCommand):
    help = "Create a PLATFORM_ADMIN user with mandatory TOTP 2FA enabled."

    def add_arguments(self, parser):
        parser.add_argument("--phone", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--password", required=True)

    def handle(self, *args, **options):
        phone = normalize_phone(options["phone"])
        password = options["password"]
        validate_strong_password(password)
        if User.objects.filter(phone=phone).exists():
            raise CommandError(f"User with phone {phone} already exists.")

        secret = pyotp.random_base32()
        user = User(
            shop=None,
            full_name=options["name"].strip(),
            phone=phone,
            role=User.Role.PLATFORM_ADMIN,
            phone_verified_at=timezone.now(),
            totp_secret=secret,
            is_2fa_enabled=True,
        )
        user.set_password(password)
        user.save()
        uri = pyotp.TOTP(secret).provisioning_uri(name=phone, issuer_name="Angadi Platform Admin")
        self.stdout.write(self.style.SUCCESS(f"Created PLATFORM_ADMIN {phone}"))
        self.stdout.write(f"TOTP Secret: {secret}")
        self.stdout.write(f"Provisioning URI: {uri}")

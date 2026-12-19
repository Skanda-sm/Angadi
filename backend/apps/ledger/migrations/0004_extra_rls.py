from django.db import migrations


def apply_extra_rls(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for table in ("reminder_logs", "export_jobs"):
        schema_editor.execute(
            f"""
            ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
            ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS {table}_tenant_isolation ON {table};
            CREATE POLICY {table}_tenant_isolation ON {table}
                USING (shop_id = NULLIF(current_setting('app.current_shop', true), '')::uuid)
                WITH CHECK (shop_id = NULLIF(current_setting('app.current_shop', true), '')::uuid);
            """
        )


def revert_extra_rls(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for table in ("reminder_logs", "export_jobs"):
        schema_editor.execute(
            f"""
            DROP POLICY IF EXISTS {table}_tenant_isolation ON {table};
            ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;
            ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;
            """
        )


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0003_auditoutbox_exportjob_reminderlog"),
    ]

    operations = [
        migrations.RunPython(apply_extra_rls, revert_extra_rls),
    ]

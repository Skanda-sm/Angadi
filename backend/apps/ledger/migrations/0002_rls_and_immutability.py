from django.db import migrations


def apply_db_protections(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        schema_editor.execute(
            """
            ALTER TABLE transactions
            ADD CONSTRAINT fk_txn_shop_customer
            FOREIGN KEY (shop_id, customer_id) REFERENCES customers(shop_id, id);

            ALTER TABLE transactions
            ADD CONSTRAINT chk_txn_balance_chain
            CHECK (balance_after = balance_before + effect * amount);

            CREATE OR REPLACE FUNCTION forbid_transaction_mutation() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'transactions table is append-only: mutation forbidden';
            END;
            $$ LANGUAGE plpgsql;

            DROP TRIGGER IF EXISTS trg_transactions_no_update ON transactions;
            CREATE TRIGGER trg_transactions_no_update
            BEFORE UPDATE ON transactions
            FOR EACH ROW EXECUTE FUNCTION forbid_transaction_mutation();

            DROP TRIGGER IF EXISTS trg_transactions_no_delete ON transactions;
            CREATE TRIGGER trg_transactions_no_delete
            BEFORE DELETE ON transactions
            FOR EACH ROW EXECUTE FUNCTION forbid_transaction_mutation();
            """
        )
        for table in (
            "customers",
            "transactions",
            "transaction_items",
            "ledger_sync_queue",
            "daily_shop_summary",
        ):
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
        # Ensure restricted runtime role cannot mutate append-only transactions table if it exists
        schema_editor.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'angadi_runtime') THEN
                    REVOKE UPDATE, DELETE ON transactions FROM angadi_runtime;
                END IF;
            END
            $$;
            """
        )
    elif vendor == "sqlite":
        schema_editor.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_transactions_no_update
            BEFORE UPDATE ON transactions
            BEGIN
                SELECT RAISE(ABORT, 'transactions table is append-only: UPDATE forbidden');
            END;
            """
        )
        schema_editor.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_transactions_no_delete
            BEFORE DELETE ON transactions
            BEGIN
                SELECT RAISE(ABORT, 'transactions table is append-only: DELETE forbidden');
            END;
            """
        )


def revert_db_protections(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        for table in (
            "customers",
            "transactions",
            "transaction_items",
            "ledger_sync_queue",
            "daily_shop_summary",
        ):
            schema_editor.execute(
                f"""
                DROP POLICY IF EXISTS {table}_tenant_isolation ON {table};
                ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;
                ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;
                """
            )
        schema_editor.execute(
            """
            DROP TRIGGER IF EXISTS trg_transactions_no_update ON transactions;
            DROP TRIGGER IF EXISTS trg_transactions_no_delete ON transactions;
            DROP FUNCTION IF EXISTS forbid_transaction_mutation();
            ALTER TABLE transactions DROP CONSTRAINT IF EXISTS chk_txn_balance_chain;
            ALTER TABLE transactions DROP CONSTRAINT IF EXISTS fk_txn_shop_customer;
            """
        )
    elif vendor == "sqlite":
        schema_editor.execute("DROP TRIGGER IF EXISTS trg_transactions_no_update;")
        schema_editor.execute("DROP TRIGGER IF EXISTS trg_transactions_no_delete;")


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(apply_db_protections, revert_db_protections),
    ]

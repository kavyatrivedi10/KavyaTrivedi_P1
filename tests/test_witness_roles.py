def test_witness_roles_have_one_way_privileges(db_connection) -> None:
    import os
    import psycopg

    app = db_connection.execute(
        "SELECT has_table_privilege('app_rw','public.stock','SELECT')"
    ).fetchone()
    with psycopg.connect(os.environ["PAYMENT_DATABASE_URL"]) as payment:
        provider = payment.execute(
            "SELECT has_table_privilege('app_rw','public.payment_charges','SELECT'), "
            "has_table_privilege('provider_rw','public.payment_charges','SELECT'), "
            "has_table_privilege('provider_rw','public.payment_charges','UPDATE'), "
            "has_table_privilege('provider_rw','public.payment_charges','DELETE')"
        ).fetchone()
    assert app == (True,)
    assert provider == (False, True, False, False)

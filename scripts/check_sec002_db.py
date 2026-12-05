"""Real PostgreSQL role checks for explicitly synthetic SEC-002 databases.

Run inside the db-policy test container with the script on stdin. No credentials
or row values are printed. SQL errors in negative cases must be privilege errors.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path

import psycopg
from psycopg import errors, sql


PROBES = {
    "api": (
        "UPDATE vidharbor_video SET title=title WHERE false",
        ("INSERT INTO vidharbor_job SELECT * FROM vidharbor_job WHERE false",
         "UPDATE vidharbor_delivery SET total_attempts=0 WHERE false"),
    ),
    "upload": (
        "UPDATE vidharbor_upload SET sha256='' WHERE false",
        ("UPDATE auth_user SET last_login=NULL WHERE false",
         "UPDATE vidharbor_job SET state='QUEUED' WHERE false",
         "UPDATE vidharbor_outbox SET sent_at=NULL WHERE false",
         "SELECT vh_internal.lock_video('00000000-0000-0000-0000-000000000000'::uuid)"),
    ),
    "worker": (
        "INSERT INTO vidharbor_outbox(message_id,job_id,kind,attempt_no,payload,due_at)"
        " SELECT gen_random_uuid(),gen_random_uuid(),'video.ready',0,'{}'::jsonb,now() WHERE false",
        ("SELECT * FROM vidharbor_outbox", "SELECT * FROM auth_user",
         "UPDATE vidharbor_delivery SET state='PENDING' WHERE false"),
    ),
    "relay": (
        "UPDATE vidharbor_outbox SET sent_at=NULL WHERE false",
        ("UPDATE vidharbor_outbox SET payload='{}' WHERE false",
         "UPDATE vidharbor_job SET state='QUEUED' WHERE false"),
    ),
    "notifier": (
        "UPDATE vidharbor_delivery SET lease_until=NULL WHERE false",
        ("UPDATE vidharbor_video SET state='QUEUED' WHERE false",
         "UPDATE vidharbor_readyevent SET payload='{}' WHERE false",
         "SELECT vh_internal.lock_job('00000000-0000-0000-0000-000000000000'::uuid)", "SELECT * FROM vidharbor_receiverrow"),
    ),
    "cleanup": (
        "UPDATE vidharbor_upload SET state='EXPIRED' WHERE false",
        ("DELETE FROM vidharbor_video WHERE false", "UPDATE vidharbor_video SET title='' WHERE false",
         "UPDATE vidharbor_outbox SET sent_at=NULL WHERE false"),
    ),
    "metrics": (
        "SELECT state, COUNT(id) FROM vidharbor_job GROUP BY state",
        ("SELECT payload FROM vidharbor_outbox", "SELECT token FROM vidharbor_delivery",
         "SELECT * FROM auth_user", "UPDATE vidharbor_job SET state='QUEUED' WHERE false",
         "SELECT id FROM vidharbor_job WHERE false FOR UPDATE"),
    ),
    "backup": (
        "SELECT count(*) FROM auth_user",
        ("UPDATE auth_user SET password='' WHERE false", "DELETE FROM vidharbor_job WHERE false"),
    ),
    "recovery": (
        "UPDATE vidharbor_outbox SET sent_at=NULL WHERE false",
        ("UPDATE auth_user SET password='' WHERE false", "UPDATE vidharbor_job SET generation=0 WHERE false"),
    ),
}


def connect(role):
    user = os.environ["DB_ADMIN_USER"] if role == "admin" else "vh_" + role
    path = Path("/run/secrets") / ("postgres_" + role)
    return psycopg.connect(host="db", dbname=os.environ["DB_NAME"], user=user,
                           password=path.read_text().strip(), connect_timeout=5, autocommit=True)


def denied(conn, statement):
    try:
        with conn.transaction(force_rollback=True):
            conn.execute("SET TRANSACTION READ WRITE")
            conn.execute(statement)
    except errors.InsufficientPrivilege as exc:
        assert exc.sqlstate == "42501"
    else:
        raise AssertionError("Expected SQLSTATE 42501 for " + statement)


def fixtures(conn):
    author = conn.execute(
        """INSERT INTO auth_user
           (password,is_superuser,username,first_name,last_name,email,is_staff,is_active,date_joined)
           VALUES ('!',false,'sec002-fixture','','','',false,true,now()) RETURNING id"""
    ).fetchone()[0]
    upload = conn.execute(
        """INSERT INTO vidharbor_upload (id,owner_id,title,expected_size,sha256,state,updated_at)
           VALUES (gen_random_uuid(),%s,'sec002',1,'','COMPLETE',now()) RETURNING id""", (author,),
    ).fetchone()[0]
    video = conn.execute(
        """INSERT INTO vidharbor_video (id,upload_id,owner_id,title,generation,state,created_at)
           VALUES (gen_random_uuid(),%s,%s,'sec002',1,'QUEUED',now()) RETURNING id""", (upload, author),
    ).fetchone()[0]
    job = conn.execute(
        """INSERT INTO vidharbor_job (id,video_id,generation,state)
           VALUES (gen_random_uuid(),%s,1,'QUEUED') RETURNING id""", (video,),
    ).fetchone()[0]
    return author, upload, video, job


def row_locks(video, job):
    for owner, other, name, table, row in (
        ("upload", "worker", "lock_job", "vidharbor_job", job),
        ("notifier", "api", "lock_video", "vidharbor_video", video),
    ):
        with connect(owner) as client, connect(other) as writer:
            function = sql.Identifier("vh_internal", name)
            query = sql.SQL("SELECT {}(%s)").format(function)
            lock = sql.SQL("SELECT id FROM public.{} WHERE id=%s FOR UPDATE").format(sql.Identifier(table))
            with client.transaction(force_rollback=True):
                client.execute("SET LOCAL search_path TO pg_temp")
                assert client.execute(query, (row,)).fetchone() == (True,)
                assert client.execute(query, ("00000000-0000-0000-0000-000000000000",)).fetchone() == (False,)
                try:
                    with writer.transaction():
                        writer.execute("SET LOCAL lock_timeout = '200ms'")
                        writer.execute(lock, (row,))
                except errors.LockNotAvailable as exc:
                    assert exc.sqlstate == "55P03"
                else:
                    raise AssertionError(f"{name} did not lock the row")
            assert writer.execute(lock, (row,)).fetchone() == (row,)


def audit():
    for role, (allowed, prohibited) in PROBES.items():
        with connect(role) as conn:
            assert conn.execute("SELECT 1, current_user, session_user").fetchone() == (1, "vh_" + role, "vh_" + role)
            assert conn.execute(
                """SELECT NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
                   FROM pg_roles WHERE rolname=current_user"""
            ).fetchone() == (True,)
            with conn.transaction(force_rollback=True):
                conn.execute(allowed)
            for statement in (*prohibited, "CREATE TABLE public.sec002_forbidden(id int)", "SET ROLE vh_migrate"):
                denied(conn, statement)
    with connect("migrate") as conn:
        with conn.transaction(force_rollback=True):
            conn.execute("CREATE TABLE public.sec002_owner_probe(id int)")
        denied(conn, "CREATE ROLE sec002_forbidden")
        denied(conn, "CREATE TABLE vh_internal.sec002_forbidden(id int)")
    with connect("admin") as admin:
        author, upload, video, job = fixtures(admin)
        try:
            row_locks(video, job)
            with connect("worker") as worker, worker.transaction(force_rollback=True):
                row = worker.execute(
                    "INSERT INTO vidharbor_attempt(job_id,number,state,started_at,reason)"
                    " VALUES (%s,1,'RUNNING',now(),'') RETURNING id", (job,),
                ).fetchone()
                assert row and row[0] > 0
                worker.execute(
                    "INSERT INTO vidharbor_outbox(message_id,job_id,kind,attempt_no,payload,due_at)"
                    " VALUES (gen_random_uuid(),%s,'video.ready',0,'{}'::jsonb,now())", (job,),
                )
            assert admin.execute(
                """SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace,
                   LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
                   WHERE n.nspname='vh_internal' AND a.grantee=0 AND a.privilege_type='EXECUTE'"""
            ).fetchone() == (0,)
        finally:
            for name, value in (("vidharbor_job", job), ("vidharbor_video", video),
                                ("vidharbor_upload", upload), ("auth_user", author)):
                admin.execute(sql.SQL("DELETE FROM public.{} WHERE id=%s").format(sql.Identifier(name)), (value,))
    print(json.dumps({"status": "PASS", "runtime_and_service_roles": list(PROBES), "row_lock_functions": 2,
                      "runtime_insert_returning": True, "insert_without_outbox_select": True}))


def fingerprint():
    result = {}
    with connect("admin") as conn:
        tables = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename"
        ).fetchall()
        for (name,) in tables:
            rows = conn.execute(sql.SQL(
                "SELECT to_jsonb(t)::text FROM public.{} t ORDER BY to_jsonb(t)::text"
            ).format(sql.Identifier(name))).fetchall()
            digest = hashlib.sha256()
            for row, in rows:
                digest.update(row.encode() + b"\n")
            result[name] = {"rows": len(rows), "sha256": digest.hexdigest()}
    print(json.dumps(result, sort_keys=True))


def django_fixture():
    # The test runner owns only this disposable database. The runtime policy was
    # tested separately; the fixture grant lets TestCase exercise both HTTP roles.
    with connect("admin") as conn:
        conn.execute("GRANT USAGE ON SCHEMA vh_internal TO vh_migrate")
        conn.execute("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA vh_internal TO vh_migrate")
        conn.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO vh_migrate")


def compat_revoked():
    with connect("admin") as admin:
        assert admin.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname='vh_compat'").fetchone() == (False,)
        assert admin.execute(
            "SELECT count(*) FROM pg_auth_members WHERE member='vh_compat'::regrole"
        ).fetchone() == (0,)
        assert admin.execute("SELECT count(*) FROM pg_stat_activity WHERE usename='vh_compat'").fetchone() == (0,)
        assert admin.execute(
            "SELECT has_table_privilege('vh_compat','public.vidharbor_job','SELECT')"
        ).fetchone() == (False,)
    print("Compatibility membership, login and sessions revoked: PASS")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["acl", "fingerprint", "django-fixture", "compat-revoked"])
    action = parser.parse_args().action
    if not os.environ["DB_NAME"].startswith("vidharbor_sec002_"):
        parser.error("Refusing a database outside the SEC-002 test namespace")
    actions = {"acl": audit, "fingerprint": fingerprint, "django-fixture": django_fixture,
               "compat-revoked": compat_revoked}
    actions[action]()


if __name__ == "__main__":
    main()

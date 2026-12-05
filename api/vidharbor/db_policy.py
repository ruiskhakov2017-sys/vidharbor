"""Operator-only PostgreSQL provisioning. No Django settings or working secrets."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path

import psycopg
from psycopg import sql


POLICY_PATH = Path("/policy/acl.json")
SECRETS = Path("/run/secrets")
OPERATIONS = {"S": "SELECT", "I": "INSERT", "U": "UPDATE", "D": "DELETE"}
LOCKS = {"upload": ("lock_job", "vidharbor_job"), "notifier": ("lock_video", "vidharbor_video")}


def identifier(name):
    return sql.Identifier(name)


def table(name):
    if not name.startswith(("auth_", "django_", "vidharbor_")):
        name = "vidharbor_" + name
    return sql.Identifier("public", name)


def secret(name):
    value = (SECRETS / name).read_text(encoding="utf-8").strip()
    if not value:
        raise ValueError(f"Empty secret file: {name}")
    return value


def password(conn, role, value):
    # Use a SCRAM verifier in role DDL. Plaintext is never included in SQL.
    verifier = conn.pgconn.encrypt_password(value.encode(), role.encode(), b"scram-sha-256")
    return sql.Literal(verifier.decode())


def prepare(conn, roles):
    for role in (*roles, "migrate", "backup", "recovery", "lock", "compat"):
        name = "vh_" + role
        row = conn.execute(
            """SELECT rolcanlogin, rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls
               FROM pg_roles WHERE rolname = %s""", (name,)
        ).fetchone()
        login = role not in {"lock", "compat"}
        if row is None:
            conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(identifier(name)))
            if login:
                conn.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                    identifier(name), password(conn, name, secret("postgres_" + role)),
                ))
        elif row != (login, False):
            raise ValueError(f"Unexpected existing attributes for {name}")
    for role in (*roles, "migrate", "backup", "recovery"):
        conn.execute(sql.SQL("ALTER ROLE {} IN DATABASE {} SET search_path TO public").format(
            identifier("vh_" + role), identifier(os.environ["DB_NAME"]),
        ))
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            identifier(os.environ["DB_NAME"]), identifier("vh_" + role),
        ))
    conn.execute("GRANT USAGE, CREATE ON SCHEMA public TO vh_migrate")


def grant_tables(conn, role, grants):
    for name, privileges in grants.items():
        for key, columns in privileges.items():
            privilege = sql.SQL(OPERATIONS[key])
            if columns is not True:
                privilege += sql.SQL(" ({})").format(sql.SQL(", ").join(map(identifier, columns)))
            conn.execute(sql.SQL("GRANT {} ON TABLE {} TO {}").format(privilege, table(name), identifier(role)))


def apply(conn, policy, previous_owner):
    roles = policy["roles"]
    tables = policy["tables"]
    managed = ["vh_" + name for name in (*roles, "backup", "recovery", "lock", "compat")]
    principals = sql.SQL(", ").join([sql.SQL("PUBLIC"), *map(identifier, managed)])
    conn.execute("SET LOCAL lock_timeout = '5s'")
    memberships = conn.execute(
        """SELECT member.rolname FROM pg_auth_members m JOIN pg_roles member ON member.oid=m.member
           WHERE member.rolname = ANY(%s)""", ([*managed, "vh_migrate"],),
    ).fetchall()
    if memberships:
        raise ValueError("Managed roles have unexpected memberships; revoke compatibility before applying ACL")
    owners = dict(conn.execute(
        """SELECT c.relname, pg_get_userbyid(c.relowner) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
           WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f')"""
    ).fetchall())
    if set(owners) != set(tables):
        raise ValueError(f"Unexpected public relations. Missing={sorted(set(tables)-owners.keys())}; extra={sorted(owners.keys()-set(tables))}")
    for name, owner in owners.items():
        if owner == "vh_migrate":
            continue
        if previous_owner is None or owner != previous_owner:
            raise ValueError(f"Unexpected owner of {name}: {owner}")
        conn.execute(sql.SQL("ALTER TABLE {} OWNER TO vh_migrate").format(table(name)))
    conn.execute(sql.SQL("REVOKE CONNECT, TEMPORARY ON DATABASE {} FROM {}").format(
        identifier(os.environ["DB_NAME"]), principals,
    ))
    conn.execute("REVOKE CREATE, USAGE ON SCHEMA public FROM PUBLIC")
    conn.execute(sql.SQL("REVOKE ALL ON SCHEMA public FROM {}").format(sql.SQL(", ").join(map(identifier, managed))))
    for role in (*roles, "backup", "recovery"):
        who = identifier("vh_" + role)
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(identifier(os.environ["DB_NAME"]), who))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(who))
    for name in tables:
        relation = table(name)
        columns = conn.execute(
            "SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped",
            ("public." + name,),
        ).fetchall()
        conn.execute(sql.SQL("REVOKE ALL ON TABLE {} FROM {}").format(relation, principals))
        conn.execute(sql.SQL("REVOKE ALL ({}) ON TABLE {} FROM {}").format(
            sql.SQL(", ").join(identifier(column) for (column,) in columns), relation, principals,
        ))
    for role, grants in roles.items():
        grant_tables(conn, "vh_" + role, grants)
    grant_tables(conn, "vh_backup", {name: {"S": True} for name in tables})
    recovery = {**{name: grants for name, grants in roles["cleanup"].items() if name != "upload"}, "outbox": {"S": True, "U": ["sent_at"]},
                "sheetallocator": {"S": True, "I": True, "U": ["next_row"]}, "readyevent": {"S": True}}
    for name in ("job", "attempt", "video"):
        recovery[name] = {**recovery[name], "S": True}
    grant_tables(conn, "vh_recovery", recovery)
    for name, in conn.execute("SELECT sequencename FROM pg_sequences WHERE schemaname='public'"):
        sequence = sql.Identifier("public", name)
        conn.execute(sql.SQL("REVOKE ALL ON SEQUENCE {} FROM {}").format(sequence, principals))
        conn.execute(sql.SQL("GRANT SELECT ON SEQUENCE {} TO vh_backup").format(sequence))
    for name, role in (("auth_user", "api"), ("vidharbor_attempt", "worker")):
        row = conn.execute(
            """SELECT a.attidentity, s.relname FROM pg_attribute a JOIN pg_class s
               ON s.oid=pg_get_serial_sequence(%s,'id')::regclass
               WHERE a.attrelid=%s::regclass AND a.attname='id'""", ("public." + name,) * 2,
        ).fetchone()
        if row and not row[0]:
            conn.execute(sql.SQL("GRANT USAGE ON SEQUENCE {} TO {}").format(
                sql.Identifier("public", row[1]), identifier("vh_" + role),
            ))
    install_locks(conn)


def install_locks(conn):
    conn.execute("CREATE SCHEMA IF NOT EXISTS vh_internal")
    conn.execute("REVOKE ALL ON SCHEMA vh_internal FROM PUBLIC")
    conn.execute("GRANT USAGE ON SCHEMA vh_internal TO vh_upload, vh_notifier, vh_lock")
    conn.execute("GRANT USAGE ON SCHEMA public TO vh_lock")
    for caller, (name, relation_name) in LOCKS.items():
        function = sql.Identifier("vh_internal", name)
        relation = table(relation_name)
        conn.execute(sql.SQL("GRANT SELECT (id), UPDATE (state) ON {} TO vh_lock").format(relation))
        conn.execute(sql.SQL(
            """CREATE OR REPLACE FUNCTION {}(target_id uuid) RETURNS boolean
               LANGUAGE sql VOLATILE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
               AS $$ SELECT COALESCE((SELECT true FROM {} WHERE id = target_id FOR UPDATE), false) $$"""
        ).format(function, relation))
        conn.execute(sql.SQL("ALTER FUNCTION {}(uuid) OWNER TO vh_lock").format(function))
        conn.execute(sql.SQL("REVOKE ALL ON FUNCTION {}(uuid) FROM PUBLIC, vh_upload, vh_notifier").format(function))
        conn.execute(sql.SQL("GRANT EXECUTE ON FUNCTION {}(uuid) TO {}").format(function, identifier("vh_" + caller)))


def inventory(conn):
    relations = conn.execute(
        """SELECT n.nspname, c.relname, c.relkind, pg_get_userbyid(c.relowner), c.relacl::text
           FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
           WHERE n.nspname IN ('public','vh_internal') ORDER BY 1,2"""
    ).fetchall()
    roles = conn.execute(
        """SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
           FROM pg_roles WHERE left(rolname,3)='vh_' OR rolname=current_user ORDER BY 1"""
    ).fetchall()
    memberships = conn.execute(
        """SELECT m.roleid::regrole::text,m.member::regrole::text,m.inherit_option,m.set_option,m.admin_option
           FROM pg_auth_members m WHERE left(m.roleid::regrole::text,3)='vh_'
           OR left(m.member::regrole::text,3)='vh_' ORDER BY 1,2"""
    ).fetchall()
    sequences = conn.execute(
        "SELECT sequencename, last_value FROM pg_sequences WHERE schemaname='public' ORDER BY 1"
    ).fetchall()
    schema_acl = conn.execute(
        "SELECT nspname, nspowner::regrole::text, nspacl::text FROM pg_namespace"
        " WHERE nspname IN ('public','vh_internal') ORDER BY 1"
    ).fetchall()
    database_acl = conn.execute(
        "SELECT datname, datdba::regrole::text, datacl::text FROM pg_database WHERE datname=current_database()"
    ).fetchone()
    column_acl = conn.execute(
        """SELECT c.relname, a.attname, a.attacl::text FROM pg_attribute a
           JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace
           WHERE n.nspname='public' AND a.attacl IS NOT NULL ORDER BY 1,2"""
    ).fetchall()
    default_acl = conn.execute(
        """SELECT d.defaclrole::regrole::text, n.nspname, d.defaclobjtype, d.defaclacl::text
           FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace
           WHERE n.nspname IN ('public','vh_internal') OR n.nspname IS NULL ORDER BY 1,2,3"""
    ).fetchall()
    functions = conn.execute(
        """SELECT p.proname, p.proowner::regrole::text, p.prosecdef, p.proacl::text, p.proconfig
           FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
           WHERE n.nspname='vh_internal' ORDER BY 1"""
    ).fetchall()
    return {"roles": roles, "memberships": memberships, "relations": relations, "sequences": sequences,
            "schema_acl": schema_acl, "database_acl": database_acl, "column_acl": column_acl,
            "default_acl": default_acl, "functions": functions,
            "policy_sha256": hashlib.sha256(POLICY_PATH.read_bytes() + Path(__file__).read_bytes()).hexdigest()}


def activate(conn, roles, minutes):
    if conn.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname='vh_compat'").fetchone() != (False,):
        raise ValueError("Compatibility role must exist and be inactive")
    for role in roles:
        conn.execute(sql.SQL(
            "GRANT {} TO vh_compat WITH INHERIT TRUE, SET FALSE, ADMIN FALSE"
        ).format(identifier("vh_" + role)))
    until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    conn.execute(sql.SQL("ALTER ROLE vh_compat LOGIN PASSWORD {} VALID UNTIL {}").format(
        password(conn, "vh_compat", secret("postgres_compat")), sql.Literal(until.isoformat()),
    ))


def deactivate(conn):
    conn.execute("ALTER ROLE vh_compat NOLOGIN PASSWORD NULL")
    members = conn.execute("SELECT roleid::regrole::text FROM pg_auth_members WHERE member='vh_compat'::regrole").fetchall()
    for name, in members:
        conn.execute(sql.SQL("REVOKE {} FROM vh_compat").format(identifier(name)))
    conn.commit()
    terminated = conn.execute(
        "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename='vh_compat'"
    ).fetchall()
    if any(not success for (success,) in terminated):
        raise ValueError("Compatibility login is closed, but an existing session could not be terminated")


def main():
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["inventory", "prepare", "apply", "compat-on", "compat-off"])
    parser.add_argument("--previous-owner")
    parser.add_argument("--component", action="append", choices=policy["roles"])
    parser.add_argument("--minutes", type=int, default=30)
    args = parser.parse_args()
    if args.action == "compat-on" and (not args.component or not 1 <= args.minutes <= 120):
        parser.error("Activation requires explicit components and a 1–120 minute expiry")
    try:
        inventory_as_backup = args.action == "inventory" and os.getenv("DB_USER") == "vh_backup"
        user = "vh_backup" if inventory_as_backup else os.environ["DB_ADMIN_USER"]
        secret_name = "postgres_password" if inventory_as_backup else "postgres_admin"
        with psycopg.connect(host="db", dbname=os.environ["DB_NAME"], user=user,
                             password=secret(secret_name), connect_timeout=5) as conn:
            if args.action == "inventory":
                print(json.dumps(inventory(conn)))
            elif args.action == "prepare":
                prepare(conn, policy["roles"])
            elif args.action == "apply":
                apply(conn, policy, args.previous_owner)
            elif args.action == "compat-on":
                activate(conn, args.component, args.minutes)
            else:
                deactivate(conn)
    except psycopg.Error as exc:
        # Database error details can contain the submitted DDL or password verifier.
        parser.exit(1, f"Database policy operation failed (SQLSTATE {exc.sqlstate or 'connection'}).\n")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Database policy operation refused: {exc}\n")


if __name__ == "__main__":
    main()

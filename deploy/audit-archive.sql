-- The audit archive. Run it as the administrator of ANOTHER PostgreSQL server, whom the site's administrators cannot become:
--   createdb spimas_audit && psql spimas_audit -v ON_ERROR_STOP=1 -v password="'A-LONG-RANDOM-PASSWORD'" -f audit-archive.sql
-- The site then gets AUDIT_ARCHIVE_URL=postgres://spimas_audit_writer:...@audit-server:5432/spimas_audit?sslmode=verify-full
begin;
create role spimas_audit_writer login password :password;
revoke all on schema public from public;
select format('revoke all on database %I from public', current_database()) \gexec
select format('grant connect on database %I to spimas_audit_writer', current_database()) \gexec
grant usage on schema public to spimas_audit_writer;
create table spimas_audit_archive (
    position bigint primary key,
    source_id bigint not null unique,
    record text not null,
    hash char(64) not null,
    archived_at timestamptz not null default now()
);
-- The writer adds and reads. It is not the owner, so it cannot give itself more rights.
grant select, insert (position, source_id, record, hash) on spimas_audit_archive to spimas_audit_writer;
-- Also stops a mistake by the owner.
create function refuse_change() returns trigger language plpgsql as $$ begin raise exception 'The audit archive is append-only.'; end $$;
create trigger append_only before update or delete or truncate on spimas_audit_archive for each statement execute function refuse_change();
commit;

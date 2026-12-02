do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'kaido_ask') then create role kaido_ask nologin; end if;
end $$;
grant kaido_ask to fleet;
grant usage on schema public to kaido_ask;
revoke all on all tables in schema public from kaido_ask;
do $$ declare t text; begin
  for t in select table_name from information_schema.tables where table_schema = 'public' and table_type = 'BASE TABLE'
    and table_name not in ('users', 'captchas', 'devices', 'integrations', 'invites', 'login_challenges', 'sessions',
                           'telegram_links', 'throttle', 'driver_links', 'pti_links', 'admin_chat')
  loop execute format('grant select on %I to kaido_ask', t); end loop;
end $$;
grant select (id, name, email, platform_role, status, last_login_at, created_at) on users to kaido_ask;

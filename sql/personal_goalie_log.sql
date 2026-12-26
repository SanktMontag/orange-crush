-- Personal goalie log, kept apart from the league data in the public schema.
--
-- Run once in the Supabase SQL editor. Replace <GOALIE_WRITER_PASSWORD> with
-- the password in GOALIE_DB_URL (.streamlit/secrets.toml) first; never commit
-- the real password. The personal schema isn't exposed through the Supabase
-- API, and only the goalie_writer login can read or change the table.

create schema if not exists personal;
comment on schema personal is 'Personal stats kept apart from the league data in public.';

create table personal.goalie_game (
  goalie_game_id bigint generated always as identity primary key,
  season      text not null,
  game_date   date not null,
  game_type   text not null default 'regular' check (game_type in ('regular', 'playoff')),
  team        text not null,
  is_sub      boolean not null default false,
  opponent    text not null,
  result      text check (result in ('W', 'L', 'T', 'SOL')),
  gf          smallint check (gf >= 0),
  ga          smallint check (ga >= 0),
  sa          smallint check (sa >= 0),
  sv          smallint check (sv >= 0),
  opp_sa      smallint check (opp_sa >= 0),
  notes       text,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  constraint goalie_game_saves_le_shots check (sv <= sa),
  constraint goalie_game_played_has_stats check (
    result is null or (gf is not null and ga is not null and sa is not null and sv is not null)
  )
);
comment on table personal.goalie_game is
  'Personal goalie game log. result is null for a scheduled game. gf/ga are the final score; sa/sv are this goalie''s shots and saves.';
comment on column personal.goalie_game.opp_sa is
  'Shots my team put on the other goalie. Null when not recorded.';
create index goalie_game_date_idx on personal.goalie_game (game_date);

alter table personal.goalie_game enable row level security;

create role goalie_writer login password '<GOALIE_WRITER_PASSWORD>'
  noinherit nocreatedb nocreaterole connection limit 5;
alter role goalie_writer set statement_timeout = '15s';
grant usage on schema personal to goalie_writer;
grant select, insert, update, delete on personal.goalie_game to goalie_writer;
create policy goalie_writer_all on personal.goalie_game
  for all to goalie_writer using (true) with check (true);

revoke all on schema personal from public, anon, authenticated;
revoke all on personal.goalie_game from public, anon, authenticated;

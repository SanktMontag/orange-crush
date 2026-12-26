-- Adds the opponent's shots to a goalie log created before this column existed.
-- Already applied to the live database on Dec 26, 2026.

alter table personal.goalie_game
  add column if not exists opp_sa smallint check (opp_sa >= 0);
comment on column personal.goalie_game.opp_sa is
  'Shots my team put on the other goalie. Null when not recorded.';

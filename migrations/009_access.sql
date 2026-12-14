-- Access ends at the later of paid_until / trial_until; 3 days of grace, then the engine suspends delivery.
alter table signups add column if not exists suspended boolean not null default false;
alter table signups add column if not exists access_note text;
grant update (suspended) on signups to authenticated;
select id, paid_until, trial_until, suspended from signups order by id;

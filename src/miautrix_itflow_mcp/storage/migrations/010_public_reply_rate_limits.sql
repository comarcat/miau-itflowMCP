CREATE TABLE public_reply_identity_permissions (
 identity_name TEXT PRIMARY KEY REFERENCES identities(name) ON DELETE CASCADE,
 enabled INTEGER NOT NULL CHECK (enabled IN (0,1))
)
;
CREATE TABLE public_reply_rate_events (
 id INTEGER PRIMARY KEY,
 identity_name TEXT NOT NULL,
 client_id INTEGER NOT NULL CHECK (client_id > 0),
 ticket_id INTEGER NOT NULL CHECK (ticket_id > 0),
 occurred_at_utc TEXT NOT NULL,
 decision TEXT NOT NULL CHECK (decision IN ('accepted','rejected')),
 reason_code TEXT CHECK (reason_code IN (
  'global_disabled',
  'identity_not_permitted',
  'scope_not_permitted',
  'client_not_allowed',
  'missing_company_name',
  'ticket_cooldown',
  'client_daily_limit'
 )),
 CHECK ((decision = 'accepted' AND reason_code IS NULL) OR
        (decision = 'rejected' AND reason_code IS NOT NULL))
)
;
CREATE INDEX public_reply_rate_ticket_window
 ON public_reply_rate_events(ticket_id, occurred_at_utc)
 WHERE decision='accepted'
;
CREATE INDEX public_reply_rate_client_window
 ON public_reply_rate_events(client_id, occurred_at_utc)
 WHERE decision='accepted'
;
CREATE INDEX public_reply_rate_decisions
 ON public_reply_rate_events(occurred_at_utc, decision, reason_code)
;

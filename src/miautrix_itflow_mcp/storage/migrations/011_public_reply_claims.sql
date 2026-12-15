ALTER TABLE operations ADD COLUMN global_scope INTEGER NOT NULL DEFAULT 0
 CHECK (global_scope IN (0,1))
;

ALTER TABLE public_reply_rate_events RENAME TO public_reply_rate_events_010
;
CREATE TABLE public_reply_rate_events (
 id INTEGER PRIMARY KEY,
 identity_name TEXT NOT NULL,
 operation_id TEXT,
 client_id INTEGER NOT NULL CHECK (client_id >= 0),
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
  'client_daily_limit',
  'source_already_claimed',
  'operation_in_progress'
 )),
 CHECK ((decision = 'accepted' AND reason_code IS NULL) OR
        (decision = 'rejected' AND reason_code IS NOT NULL))
)
;
INSERT INTO public_reply_rate_events(
 id,identity_name,client_id,ticket_id,occurred_at_utc,decision,reason_code
)
SELECT id,identity_name,client_id,ticket_id,occurred_at_utc,decision,reason_code
FROM public_reply_rate_events_010
;
DROP TABLE public_reply_rate_events_010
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
CREATE UNIQUE INDEX public_reply_rate_operation_accept
 ON public_reply_rate_events(identity_name, operation_id)
 WHERE decision='accepted' AND operation_id IS NOT NULL
;
CREATE TABLE public_reply_claims (
 identity_name TEXT NOT NULL,
 operation_id TEXT NOT NULL,
 payload_hash TEXT NOT NULL CHECK (length(payload_hash)=64),
 client_id INTEGER NOT NULL CHECK (client_id >= 0),
 ticket_id INTEGER NOT NULL CHECK (ticket_id > 0),
 trigger_reply_id INTEGER NOT NULL CHECK (trigger_reply_id >= 0),
 company_signature TEXT NOT NULL CHECK (length(company_signature) > 0),
 status TEXT NOT NULL CHECK (status IN ('pending','succeeded')),
 reply_id INTEGER CHECK (reply_id > 0),
 created_at_utc TEXT NOT NULL,
 PRIMARY KEY(identity_name, operation_id),
 UNIQUE(ticket_id, trigger_reply_id),
 CHECK ((status='pending' AND reply_id IS NULL) OR
        (status='succeeded' AND reply_id IS NOT NULL))
)
;
CREATE INDEX public_reply_claims_pending_ticket
 ON public_reply_claims(ticket_id, status)
 WHERE status='pending'
;

CREATE TABLE IF NOT EXISTS ilfa.patient_contacts_private (
 patient_id bigint PRIMARY KEY REFERENCES ilfa.patients(patient_id) ON DELETE CASCADE,
 phone text CHECK(phone ~ '^\+7[0-9]{10}$'), phone_hash text, email text, id_telegram bigint, max_contact text,
 tg_bot_started boolean NOT NULL DEFAULT false, max_status text DEFAULT 'UNKNOWN', email_status text DEFAULT 'UNKNOWN',
 consent_pdn boolean NOT NULL DEFAULT false, consent_pdn_at timestamptz,
 consent_marketing boolean NOT NULL DEFAULT false, opt_out_channels text[] NOT NULL DEFAULT '{}',
 preferred_channel text NOT NULL DEFAULT 'auto',quiet_hours_tz text NOT NULL DEFAULT 'Europe/Moscow',
 updated_at timestamptz DEFAULT now(), source text NOT NULL DEFAULT 'manual');
CREATE TABLE IF NOT EXISTS ilfa.clinic_settings (
 singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),clinic_name text NOT NULL DEFAULT 'Ильфа',
 booking_url text, telegram_channel_url text, clinic_phone text, quiet_start_hour int DEFAULT 20,
 quiet_end_hour int DEFAULT 9, freq_cap_days int DEFAULT 14);
INSERT INTO ilfa.clinic_settings(singleton) VALUES(true) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS ilfa.communication_deliveries (
 delivery_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), msg_id bigint NOT NULL REFERENCES ilfa.communications_cache(msg_id),
 patient_id bigint NOT NULL REFERENCES ilfa.patients(patient_id), channel text NOT NULL, status text NOT NULL DEFAULT 'QUEUED',
 tracking_uuid uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(), unsubscribe_token uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(),
 is_dry_run boolean NOT NULL, idempotency_key uuid NOT NULL, attempts int DEFAULT 0,next_retry_at timestamptz DEFAULT now(),
 created_at timestamptz DEFAULT now(),sent_at timestamptz, delivered_at timestamptz,clicked_at timestamptz,
 error_code text,provider_id text,override_reason text, UNIQUE(msg_id,is_dry_run,idempotency_key,channel));
CREATE INDEX IF NOT EXISTS delivery_poll ON ilfa.communication_deliveries(next_retry_at) WHERE status='QUEUED';
CREATE INDEX IF NOT EXISTS delivery_patient ON ilfa.communication_deliveries(patient_id,sent_at);
CREATE OR REPLACE VIEW ilfa.patient_channel_flags_v AS SELECT p.patient_id,
 c.phone IS NOT NULL AND c.consent_pdn AND c.consent_marketing AND NOT 'sms'=ANY(c.opt_out_channels) AS has_phone,c.email IS NOT NULL AND c.consent_pdn AND c.consent_marketing AND NOT 'email'=ANY(c.opt_out_channels) AND c.email_status='VALID' AS has_email,
 coalesce(c.id_telegram IS NOT NULL AND c.consent_pdn AND c.consent_marketing AND NOT 'telegram'=ANY(c.opt_out_channels) AND c.tg_bot_started,false) AS has_telegram_active,
 coalesce(c.max_contact IS NOT NULL AND c.consent_pdn AND c.consent_marketing AND NOT 'max'=ANY(c.opt_out_channels) AND c.max_status<>'BLOCKED',false) AS has_max_active,
 coalesce(c.consent_marketing,false) AS consent_marketing,coalesce(c.preferred_channel,'auto') AS preferred_channel
 FROM ilfa.patients p LEFT JOIN ilfa.patient_contacts_private c USING(patient_id);
REVOKE ALL ON ilfa.patient_contacts_private,ilfa.communication_deliveries FROM PUBLIC;
DO $$ BEGIN IF EXISTS(SELECT FROM pg_roles WHERE rolname='ilfa_analytics_reader') THEN
REVOKE ALL ON ilfa.patient_contacts_private,ilfa.communication_deliveries FROM ilfa_analytics_reader;
GRANT SELECT ON ilfa.patient_channel_flags_v TO ilfa_analytics_reader; END IF; END $$;

ALTER TABLE ilfa.patient_contacts_private ADD COLUMN IF NOT EXISTS telegram_username text;
CREATE UNIQUE INDEX IF NOT EXISTS contacts_unique_tg ON ilfa.patient_contacts_private(id_telegram);
CREATE INDEX IF NOT EXISTS contacts_phone_hash ON ilfa.patient_contacts_private(phone_hash);
CREATE INDEX IF NOT EXISTS contacts_max ON ilfa.patient_contacts_private(max_contact) WHERE max_contact IS NOT NULL;
ALTER TABLE ilfa.clinic_settings ADD COLUMN IF NOT EXISTS clinic_address text,
    ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE ilfa.communication_deliveries ADD COLUMN IF NOT EXISTS rendered_text text,
    ADD COLUMN IF NOT EXISTS booking_link_final text;

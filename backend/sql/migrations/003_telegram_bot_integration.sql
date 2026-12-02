ALTER TABLE ilfa.patient_contacts_private
    ADD COLUMN IF NOT EXISTS telegram_consent_given boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS telegram_status text NOT NULL DEFAULT 'NOT_LINKED',
    ADD COLUMN IF NOT EXISTS telegram_consent_at timestamptz;

CREATE TABLE IF NOT EXISTS ilfa.tg_link_tokens (
    token_hash text PRIMARY KEY,
    patient_id bigint NOT NULL REFERENCES ilfa.patients ON DELETE CASCADE,
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    chat_id bigint,
    method text NOT NULL DEFAULT 'deep_link'
);
CREATE TABLE IF NOT EXISTS ilfa.telegram_consent_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    patient_id bigint NOT NULL REFERENCES ilfa.patients ON DELETE CASCADE,
    telegram_chat_id bigint NOT NULL,
    action text NOT NULL,
    consent_version text NOT NULL,
    link_method text,
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE ilfa.clinic_settings
    ADD COLUMN IF NOT EXISTS support_contact text,
    ADD COLUMN IF NOT EXISTS privacy_policy_url text;
REVOKE ALL ON ilfa.tg_link_tokens, ilfa.telegram_consent_log FROM PUBLIC;

CREATE OR REPLACE VIEW ilfa.patient_channel_flags_v AS
SELECT p.patient_id,
       c.phone IS NOT NULL AND c.consent_pdn AND c.consent_marketing
           AND NOT 'sms'=ANY(c.opt_out_channels) AS has_phone,
       c.email IS NOT NULL AND c.consent_pdn AND c.consent_marketing
           AND NOT 'email'=ANY(c.opt_out_channels) AND c.email_status='VALID' AS has_email,
       coalesce(c.id_telegram IS NOT NULL AND c.consent_pdn AND c.consent_marketing
           AND NOT 'telegram'=ANY(c.opt_out_channels) AND c.tg_bot_started
           AND c.telegram_consent_given AND c.telegram_status='ACTIVE', false) AS has_telegram_active,
       coalesce(c.max_contact IS NOT NULL AND c.consent_pdn AND c.consent_marketing
           AND NOT 'max'=ANY(c.opt_out_channels) AND c.max_status<>'BLOCKED', false) AS has_max_active,
       coalesce(c.consent_marketing, false) AS consent_marketing,
       coalesce(c.preferred_channel, 'auto') AS preferred_channel
FROM ilfa.patients p LEFT JOIN ilfa.patient_contacts_private c USING(patient_id);

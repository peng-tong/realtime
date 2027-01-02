CREATE SCHEMA IF NOT EXISTS ops;

CREATE TABLE IF NOT EXISTS ops.hospital (
    id integer PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    name text NOT NULL,
    address text NOT NULL,
    phone text NOT NULL,
    emergency_phone text NOT NULL,
    hours text NOT NULL,
    notice text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ops.departments (
    id bigserial PRIMARY KEY,
    code text UNIQUE NOT NULL,
    name text NOT NULL,
    aliases text[] NOT NULL DEFAULT '{}',
    symptom_keywords text[] NOT NULL DEFAULT '{}',
    description text NOT NULL DEFAULT '',
    location text NOT NULL DEFAULT '',
    phone text NOT NULL DEFAULT '',
    hours text NOT NULL DEFAULT '',
    emergency boolean NOT NULL DEFAULT false,
    age_min integer,
    age_max integer,
    active boolean NOT NULL DEFAULT true
);

CREATE TABLE IF NOT EXISTS ops.doctors (
    id bigserial PRIMARY KEY,
    code text UNIQUE NOT NULL,
    name text NOT NULL,
    title text NOT NULL,
    department_id bigint NOT NULL REFERENCES ops.departments(id),
    specialties text[] NOT NULL DEFAULT '{}',
    profile text NOT NULL DEFAULT '',
    languages text[] NOT NULL DEFAULT ARRAY['中文'],
    active boolean NOT NULL DEFAULT true
);

CREATE TABLE IF NOT EXISTS ops.clinic_schedules (
    id bigserial PRIMARY KEY,
    doctor_id bigint NOT NULL REFERENCES ops.doctors(id),
    department_id bigint NOT NULL REFERENCES ops.departments(id),
    clinic_date date NOT NULL,
    start_time time NOT NULL,
    end_time time NOT NULL,
    registration_type text NOT NULL DEFAULT '普通号',
    fee numeric(10, 2) NOT NULL DEFAULT 20,
    capacity integer NOT NULL DEFAULT 4 CHECK (capacity >= 0),
    remaining integer NOT NULL DEFAULT 4 CHECK (remaining >= 0),
    active boolean NOT NULL DEFAULT true,
    UNIQUE (doctor_id, clinic_date, start_time, registration_type)
);

CREATE TABLE IF NOT EXISTS ops.conversations (
    id text PRIMARY KEY,
    mode text NOT NULL DEFAULT 'hospital',
    started_at timestamptz NOT NULL DEFAULT now(),
    ended_at timestamptz,
    risk_level text NOT NULL DEFAULT 'normal'
);

CREATE TABLE IF NOT EXISTS ops.appointments (
    id uuid PRIMARY KEY,
    appointment_no text UNIQUE NOT NULL,
    conversation_id text REFERENCES ops.conversations(id),
    schedule_id bigint NOT NULL REFERENCES ops.clinic_schedules(id),
    patient_ref text NOT NULL,
    patient_name text NOT NULL,
    patient_phone_encrypted text NOT NULL,
    patient_age smallint NOT NULL CHECK (patient_age BETWEEN 0 AND 120),
    patient_display_name text NOT NULL DEFAULT '匿名用户',
    status text NOT NULL DEFAULT 'held'
        CHECK (status IN ('held', 'booked', 'cancelled', 'expired')),
    idempotency_key text UNIQUE,
    confirmation_token_hash text NOT NULL,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    confirmed_at timestamptz,
    cancelled_at timestamptz,
    cancel_reason text,
    supersedes_appointment_id uuid REFERENCES ops.appointments(id),
    rescheduled_to_appointment_id uuid REFERENCES ops.appointments(id)
);

ALTER TABLE ops.appointments
    ADD COLUMN IF NOT EXISTS supersedes_appointment_id uuid REFERENCES ops.appointments(id);
ALTER TABLE ops.appointments
    ADD COLUMN IF NOT EXISTS rescheduled_to_appointment_id uuid REFERENCES ops.appointments(id);

CREATE TABLE IF NOT EXISTS ops.appointment_events (
    id bigserial PRIMARY KEY,
    appointment_id uuid NOT NULL REFERENCES ops.appointments(id),
    event_type text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ops.handoffs (
    id bigserial PRIMARY KEY,
    conversation_id text REFERENCES ops.conversations(id),
    reason text NOT NULL,
    urgency text NOT NULL DEFAULT 'normal',
    contact text,
    status text NOT NULL DEFAULT 'pending',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ops.tool_calls (
    id bigserial PRIMARY KEY,
    conversation_id text REFERENCES ops.conversations(id),
    tool_name text NOT NULL,
    arguments jsonb NOT NULL DEFAULT '{}',
    result jsonb NOT NULL DEFAULT '{}',
    status text NOT NULL DEFAULT 'done',
    latency_ms integer,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_departments_name_trgm
    ON ops.departments USING gin (name gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_schedules_lookup
    ON ops.clinic_schedules (department_id, clinic_date, start_time);
CREATE INDEX IF NOT EXISTS idx_schedules_available_lookup
    ON ops.clinic_schedules (department_id, clinic_date, start_time)
    WHERE active AND remaining > 0;
CREATE INDEX IF NOT EXISTS idx_schedules_doctor_available
    ON ops.clinic_schedules (doctor_id, clinic_date, start_time)
    WHERE active AND remaining > 0;
CREATE INDEX IF NOT EXISTS idx_appointments_conversation
    ON ops.appointments (conversation_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_appointments_conversation_status
    ON ops.appointments (conversation_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_appointments_supersedes
    ON ops.appointments (supersedes_appointment_id);
CREATE INDEX IF NOT EXISTS idx_handoffs_status
    ON ops.handoffs (status, created_at DESC);


# Hospital pgvector

This stack is isolated from FlowNex. It runs PostgreSQL 17 with pgvector and exposes PostgreSQL only on `127.0.0.1:5433`.

## Deploy

```bash
ssh root@your-server
mkdir -p /opt/hospital-cs
cd /opt/hospital-cs
# upload compose.yml, init/ and .env
docker compose up -d
docker compose ps
```

Generate `.env` on the server. Do not commit real passwords.

## Local access

```powershell
ssh -N -L 15432:127.0.0.1:5433 my-server
```

Then use:

```text
postgresql://hospital_ops:<password>@127.0.0.1:15432/hospital_ops
postgresql://hospital_kb:<password>@127.0.0.1:15432/hospital_kb
```

The database port is not exposed publicly.

## Migrations

`migrations/ops.sql` is the baseline schema. Apply incremental migrations in
filename order, for example:

```powershell
uv run python scripts/apply_hospital_migration.py deploy/hospital/migrations/02-appointment-patient-fields.sql
```

Patient phone numbers are encrypted with AES-GCM before being written to
`ops.appointments.patient_phone_encrypted`. Set `HOSPITAL_FIELD_KEY` to a
32-byte Base64 key before creating appointments. Losing this key makes existing
ciphertexts unreadable; rotate it only together with a re-encryption job.


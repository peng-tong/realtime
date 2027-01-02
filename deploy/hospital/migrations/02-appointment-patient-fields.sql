-- 为预约增加患者姓名、手机号和年龄。
-- 手机号使用应用层 AES-GCM 加密后写入 patient_phone_encrypted。
-- 注意：历史预约已在 2026-12-23 按产品确认清空，本脚本不再删除数据。

BEGIN;

ALTER TABLE ops.appointments
    ADD COLUMN IF NOT EXISTS patient_name text,
    ADD COLUMN IF NOT EXISTS patient_phone_encrypted text,
    ADD COLUMN IF NOT EXISTS patient_age smallint;

-- 历史数据已清空，可以直接收紧为必填。
ALTER TABLE ops.appointments
    ALTER COLUMN patient_age SET NOT NULL;
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'appointments_patient_age_check'
          AND conrelid = 'ops.appointments'::regclass
    ) THEN
        ALTER TABLE ops.appointments
            DROP CONSTRAINT appointments_patient_age_check;
    END IF;

    ALTER TABLE ops.appointments
        ADD CONSTRAINT appointments_patient_age_check
            CHECK (patient_age BETWEEN 0 AND 120);
END $$;

ALTER TABLE ops.appointments
    ALTER COLUMN patient_name SET NOT NULL,
    ALTER COLUMN patient_phone_encrypted SET NOT NULL;

COMMENT ON COLUMN ops.appointments.patient_phone_encrypted IS
    'AES-GCM encrypted patient phone, v1.<nonce>.<ciphertext>';
COMMENT ON COLUMN ops.appointments.patient_age IS
    'Patient age at booking time, 0-120';

COMMIT;

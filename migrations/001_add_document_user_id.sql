-- 001: user-owned documents. Existing documents MUST be empty.
-- create_all only creates absent tables; it cannot add this column to an existing table.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';
SET LOCAL search_path TO public;
LOCK TABLE public.documents IN ACCESS EXCLUSIVE MODE;

DO $migration$
DECLARE
    owner_attribute smallint;
    users_id_attribute smallint;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Migration requires READ COMMITTED';
    END IF;
    IF EXISTS (SELECT 1 FROM public.documents LIMIT 1) THEN
        RAISE EXCEPTION 'documents is not empty; historical ownership must be reviewed separately';
    END IF;
    SELECT attnum INTO owner_attribute FROM pg_attribute
    WHERE attrelid='public.documents'::regclass AND attname='user_id' AND NOT attisdropped;
    IF owner_attribute IS NULL THEN
        IF to_regclass('public.ix_documents_user_id') IS NOT NULL OR EXISTS (
            SELECT 1 FROM pg_constraint WHERE conrelid='public.documents'::regclass
            AND conname='documents_user_id_fkey'
        ) THEN
            RAISE EXCEPTION 'Partial or conflicting ownership migration exists';
        END IF;
        ALTER TABLE public.documents ADD COLUMN user_id INTEGER NOT NULL;
        ALTER TABLE public.documents ADD CONSTRAINT documents_user_id_fkey
            FOREIGN KEY (user_id) REFERENCES public.users(id);
        CREATE INDEX ix_documents_user_id ON public.documents (user_id);
    END IF;

    SELECT attnum INTO owner_attribute FROM pg_attribute
    WHERE attrelid='public.documents'::regclass AND attname='user_id' AND NOT attisdropped
      AND atttypid='integer'::regtype AND attnotnull AND NOT atthasdef;
    IF owner_attribute IS NULL THEN
        RAISE EXCEPTION 'user_id type, NOT NULL or default is inconsistent';
    END IF;
    SELECT attnum INTO users_id_attribute FROM pg_attribute
    WHERE attrelid='public.users'::regclass AND attname='id' AND NOT attisdropped;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid='public.documents'::regclass AND contype='f'
          AND conkey=ARRAY[owner_attribute]::smallint[]
          AND confrelid='public.users'::regclass AND confkey=ARRAY[users_id_attribute]::smallint[]
          AND convalidated AND NOT condeferrable AND NOT condeferred
          AND confdeltype='a' AND confupdtype='a'
    ) THEN
        RAISE EXCEPTION 'user_id foreign key is missing or inconsistent';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_index i JOIN pg_class idx ON idx.oid=i.indexrelid
        JOIN pg_am method ON method.oid=idx.relam
        WHERE i.indrelid='public.documents'::regclass
          AND i.indisvalid AND i.indisready AND NOT i.indisunique
          AND i.indnatts=1 AND i.indnkeyatts=1 AND i.indkey[0]=owner_attribute
          AND i.indpred IS NULL AND i.indexprs IS NULL AND method.amname='btree'
    ) THEN
        RAISE EXCEPTION 'user_id index is missing or inconsistent';
    END IF;
END
$migration$;
COMMIT;

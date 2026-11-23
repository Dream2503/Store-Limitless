-- One-time migration after every existing file has been verified as Discord-backed.
-- Run the diagnostic query below first:
-- SELECT data_center, COUNT(*) FROM public.files GROUP BY data_center;
-- SELECT id, name, size, data_center FROM public.files WHERE data_center IS DISTINCT FROM 'Discord';
--
-- This intentionally refuses to drop the column while any non-Discord row exists.
-- Such rows contain message references that the Discord-only application cannot read.
BEGIN;

DO $remove_legacy_storage_selector$
DECLARE
    has_non_discord_files BOOLEAN := FALSE;
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'files'
          AND column_name = 'data_center'
    ) THEN
        EXECUTE
            'SELECT EXISTS (
                SELECT 1 FROM public.files
                WHERE data_center IS DISTINCT FROM ''Discord''
            )'
        INTO has_non_discord_files;

        IF has_non_discord_files THEN
            RAISE EXCEPTION
                'Migration stopped: public.files still contains non-Discord rows. Export or migrate those files to Discord before dropping data_center.';
        END IF;

        ALTER TABLE public.files DROP COLUMN data_center;
    END IF;
END;
$remove_legacy_storage_selector$;

COMMIT;

-- Remove the obsolete storage-provider selector. Existing Discord chunk references in files.links are preserved.
BEGIN;
ALTER TABLE public.files DROP COLUMN IF EXISTS data_center;
COMMIT;

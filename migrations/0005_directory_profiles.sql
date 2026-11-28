-- Adds directory-sourced display data to customer-scoped people records.
-- Used by the directory refresh operator and the People page.
-- Without it the portal cannot show tenant names and photos.
SET LOCAL lock_timeout = '5s';
ALTER TABLE people
    ADD COLUMN directory_tenant_id uuid,
    ADD COLUMN directory_object_id uuid,
    ADD COLUMN directory_display_name text,
    ADD COLUMN directory_photo bytea,
    ADD COLUMN directory_photo_type text,
    ADD CONSTRAINT people_directory_pair CHECK (
        (directory_tenant_id IS NULL AND directory_object_id IS NULL AND directory_display_name IS NULL)
        OR (directory_tenant_id IS NOT NULL AND directory_object_id IS NOT NULL
            AND directory_display_name IS NOT NULL AND length(btrim(directory_display_name)) > 0)
    ),
    ADD CONSTRAINT people_directory_photo CHECK (
        (directory_photo IS NULL AND directory_photo_type IS NULL)
        OR (directory_tenant_id IS NOT NULL AND directory_photo IS NOT NULL
            AND octet_length(directory_photo) BETWEEN 1 AND 262144
            AND directory_photo_type IS NOT NULL AND directory_photo_type IN ('image/jpeg', 'image/png'))
    );
CREATE UNIQUE INDEX people_directory_identity ON people (directory_tenant_id, directory_object_id)
    WHERE directory_object_id IS NOT NULL;

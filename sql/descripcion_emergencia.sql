-- "Cuéntanos qué pasó". Después de pedir ayuda, la persona cuenta con su voz qué pasó,
-- el celular lo resume y ella lo confirma. PATCH /usuarios/{id}/emergencias/{emergencia_id} lo guarda aquí
-- y GET /emergencias lo manda al panel de Cruz Roja.
--
-- Correr una sola vez en la base del servidor ANTES de subir la API nueva,
-- porque GET /emergencias ya pide estas columnas.

ALTER TABLE emergencia
    ADD COLUMN descripcion VARCHAR(500) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NULL,
    ADD COLUMN transcripcion TEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NULL,
    ADD COLUMN descrita_en DATETIME NULL;

-- Para revisar que quedaron:
-- SHOW COLUMNS FROM emergencia;

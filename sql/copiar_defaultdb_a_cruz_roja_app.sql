-- Copia todo lo de defaultdb a cruz_roja_app (mismo servidor Aiven). Los anuncios ya están en cruz_roja_app y no se tocan.
-- Correr una sola vez, con un usuario que vea las dos bases:
--   mysql --ssl-mode=REQUIRED -h HOST -P PUERTO -u USUARIO -p < sql/copiar_defaultdb_a_cruz_roja_app.sql
-- Si un INSERT falla, el cliente se detiene y la transacción no se confirma: no queda nada a medias.

USE cruz_roja_app;

-- 1) Igualar columnas que en cruz_roja_app eran más estrictas que lo que la API guarda.
--    (Son DDL: se aplican aunque falle algo después, pero solo aflojan restricciones.)
-- Cuentas solo con teléfono: correo y apellido materno pueden ir vacíos.
ALTER TABLE usuario MODIFY correo VARCHAR(255) NULL, MODIFY apellido_materno VARCHAR(100) NULL;
-- El reloj sin cuenta manda emergencias sin usuario.
ALTER TABLE emergencia MODIFY usuario_id CHAR(36) NULL;
-- La app manda y espera el tipo de sangre en mayúsculas.
ALTER TABLE historial_medico MODIFY tipo_sangre ENUM('A+','A-','B+','B-','AB+','AB-','O+','O-') NULL;

-- 2) aviso no existía en cruz_roja_app (la API la usa para los avisos del SOS).
CREATE TABLE IF NOT EXISTS aviso (
    id CHAR(36) NOT NULL,
    usuario_id CHAR(36) NOT NULL,
    titulo VARCHAR(120) NOT NULL,
    contenido VARCHAR(500) NOT NULL,
    creado_en DATETIME NOT NULL,
    PRIMARY KEY (id),
    KEY idx_aviso_usuario (usuario_id, creado_en),
    CONSTRAINT fk_aviso_usuario FOREIGN KEY (usuario_id) REFERENCES usuario (id) ON DELETE CASCADE
);

-- 3) Copiar los datos, padres antes que hijos.
START TRANSACTION;

INSERT INTO usuario (id, telefono, correo, contrasena_hash, nombre, apellido_paterno, apellido_materno, fecha_nacimiento, activo, creado_en, actualizado_en)
SELECT id, telefono, correo, contrasena_hash, nombre, apellido_paterno, apellido_materno, fecha_nacimiento, activo, creado_en, actualizado_en
FROM defaultdb.usuario;

INSERT INTO enfermedad (id, titulo, activa)
SELECT id, titulo, activa FROM defaultdb.enfermedad;

INSERT INTO historial_medico (id, usuario_id, tipo_sangre, alergias, notas, creado_en, actualizado_en)
SELECT id, usuario_id, tipo_sangre, alergias, notas, creado_en, actualizado_en FROM defaultdb.historial_medico;

INSERT INTO antecedente (id, historial_id, descripcion, creado_en, actualizado_en)
SELECT id, historial_id, descripcion, creado_en, actualizado_en FROM defaultdb.antecedente;

INSERT INTO cita (id, usuario_id, nombre_doctor, especialidad_doctor, telefono_doctor, fecha_hora, motivo, lugar, estado, notas, creado_en, actualizado_en)
SELECT id, usuario_id, nombre_doctor, especialidad_doctor, telefono_doctor, fecha_hora, motivo, lugar, estado, notas, creado_en, actualizado_en
FROM defaultdb.cita;

-- defaultdb.medicina no tiene actualizado_en; se usa creado_en.
INSERT INTO medicina (id, historial_id, cita_id, nombre, dosis, indicaciones, creado_en, actualizado_en)
SELECT id, historial_id, cita_id, nombre, dosis, indicaciones, creado_en, creado_en FROM defaultdb.medicina;

INSERT INTO enfermedad_medicina (medicina_id, enfermedad_id)
SELECT medicina_id, enfermedad_id FROM defaultdb.enfermedad_medicina;

INSERT INTO usuario_enfermedad (usuario_id, enfermedad_id, creado_en)
SELECT usuario_id, enfermedad_id, creado_en FROM defaultdb.usuario_enfermedad;

INSERT INTO contacto (id, usuario_id, nombre, telefono, parentesco, creado_en)
SELECT id, usuario_id, nombre, telefono, parentesco, creado_en FROM defaultdb.contacto;

INSERT INTO codigo_recuperacion (id, usuario_id, codigo, vence_en, usado)
SELECT id, usuario_id, codigo, vence_en, usado FROM defaultdb.codigo_recuperacion;

INSERT INTO emergencia (id, usuario_id, latitud, longitud, telefono_llamado, origen, datos_enviados, creado_en)
SELECT id, usuario_id, latitud, longitud, telefono_llamado, origen, datos_enviados, creado_en FROM defaultdb.emergencia;

INSERT INTO aviso (id, usuario_id, titulo, contenido, creado_en)
SELECT id, usuario_id, titulo, contenido, creado_en FROM defaultdb.aviso;

COMMIT;

-- 4) Revisar: las dos columnas deben coincidir.
SELECT 'usuario' AS tabla, (SELECT COUNT(*) FROM defaultdb.usuario) AS defaultdb, (SELECT COUNT(*) FROM usuario) AS cruz_roja_app
UNION ALL SELECT 'enfermedad', (SELECT COUNT(*) FROM defaultdb.enfermedad), (SELECT COUNT(*) FROM enfermedad)
UNION ALL SELECT 'historial_medico', (SELECT COUNT(*) FROM defaultdb.historial_medico), (SELECT COUNT(*) FROM historial_medico)
UNION ALL SELECT 'antecedente', (SELECT COUNT(*) FROM defaultdb.antecedente), (SELECT COUNT(*) FROM antecedente)
UNION ALL SELECT 'cita', (SELECT COUNT(*) FROM defaultdb.cita), (SELECT COUNT(*) FROM cita)
UNION ALL SELECT 'medicina', (SELECT COUNT(*) FROM defaultdb.medicina), (SELECT COUNT(*) FROM medicina)
UNION ALL SELECT 'usuario_enfermedad', (SELECT COUNT(*) FROM defaultdb.usuario_enfermedad), (SELECT COUNT(*) FROM usuario_enfermedad)
UNION ALL SELECT 'emergencia', (SELECT COUNT(*) FROM defaultdb.emergencia), (SELECT COUNT(*) FROM emergencia)
UNION ALL SELECT 'aviso', (SELECT COUNT(*) FROM defaultdb.aviso), (SELECT COUNT(*) FROM aviso);

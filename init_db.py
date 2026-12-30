import os

import psycopg2
from dotenv import load_dotenv

load_dotenv()


def main():
    from database import get_connection
    conn = get_connection()

    try:
        with conn.cursor() as cur:
            cur.execute("SHOW transaction_read_only")

            if cur.fetchone()[0] != "off":
                raise RuntimeError(
                    "La conexión permanece en modo de solo lectura"
                )

            cur.execute("""
                CREATE SCHEMA IF NOT EXISTS oraneta;

                CREATE TABLE IF NOT EXISTS oraneta.clientes (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    nombre TEXT NOT NULL,
                    activo BOOLEAN NOT NULL DEFAULT TRUE,
                    creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS oraneta.meta_conexiones (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    cliente_id UUID NOT NULL
                        REFERENCES oraneta.clientes(id),
                    meta_app_id TEXT NOT NULL,
                    meta_business_id TEXT NOT NULL,
                    token_cifrado TEXT NOT NULL,
                    tipo_token TEXT,
                    permisos TEXT[] NOT NULL DEFAULT '{}',
                    expira_en TIMESTAMPTZ,
                    estado TEXT NOT NULL DEFAULT 'pendiente'
                        CHECK (estado IN (
                            'pendiente',
                            'activa',
                            'revocada',
                            'expirada',
                            'error'
                        )),
                    creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (cliente_id, id)
                );

                CREATE TABLE IF NOT EXISTS oraneta.meta_activos (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    cliente_id UUID NOT NULL,
                    conexion_id UUID NOT NULL,
                    canal TEXT NOT NULL
                        CHECK (canal IN (
                            'whatsapp',
                            'messenger',
                            'instagram'
                        )),
                    meta_asset_id TEXT NOT NULL,
                    nombre TEXT,
                    metadata JSONB NOT NULL DEFAULT '{}',
                    webhook_suscrito BOOLEAN NOT NULL DEFAULT FALSE,
                    activo BOOLEAN NOT NULL DEFAULT FALSE,
                    creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),

                    FOREIGN KEY (cliente_id, conexion_id)
                        REFERENCES oraneta.meta_conexiones(cliente_id, id),

                    UNIQUE (canal, meta_asset_id)
                );

                ALTER TABLE oraneta.clientes
                    ADD COLUMN IF NOT EXISTS owner_key TEXT NOT NULL DEFAULT 'legacy';
                ALTER TABLE oraneta.meta_conexiones
                    ALTER COLUMN meta_business_id DROP NOT NULL;
                ALTER TABLE oraneta.meta_conexiones
                    ADD COLUMN IF NOT EXISTS meta_user_id TEXT;
                CREATE INDEX IF NOT EXISTS idx_clientes_owner
                    ON oraneta.clientes(owner_key);

                CREATE INDEX IF NOT EXISTS idx_meta_conexiones_cliente
                    ON oraneta.meta_conexiones(cliente_id);

                CREATE INDEX IF NOT EXISTS idx_meta_activos_conexion
                    ON oraneta.meta_activos(conexion_id);
            """)

            cur.execute("""
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'oraneta'
                AND table_type = 'BASE TABLE'
                ORDER BY table_name
            """)

            tablas = cur.fetchall()

        conn.commit()

        print("Conexión PostgreSQL: OK")
        print("Esquema oraneta: OK")

        for tabla in tablas:
            print(f"Tabla {tabla[0]}: OK")

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


if __name__ == "__main__":
    main()
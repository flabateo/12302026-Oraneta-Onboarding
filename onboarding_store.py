"""Persistencia de activos sin devolver tokens al navegador; aislamiento por operador/revisor."""
import uuid
from contextlib import closing
from datetime import datetime, timezone
from psycopg2.extras import RealDictCursor, Json
from database import get_connection
from token_crypto import encrypt_token, decrypt_token
from config import META_APP_ID

class AssetConflict(Exception):
    pass

def new_client(owner, description):
    with closing(get_connection()) as conn, conn, conn.cursor() as cur:
        cur.execute("INSERT INTO oraneta.clientes(nombre,owner_key) VALUES(%s,%s) RETURNING id",
                    (description[:250],owner))
        return str(cur.fetchone()[0])

def persist_asset(owner, client_id, channel, asset_id, name, token, details, debug,
                  subscribed=False, business_id=None):
    encrypted = encrypt_token(token)
    expirations = [v for v in (debug.get("expires_at"),debug.get("data_access_expires_at")) if isinstance(v,(int,float)) and v>0]
    expiry = datetime.fromtimestamp(min(expirations),timezone.utc) if expirations else None
    with closing(get_connection()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id FROM oraneta.clientes WHERE id=%s AND owner_key=%s AND activo FOR UPDATE",
                    (client_id, owner))
        if not cur.fetchone():
            raise AssetConflict("La sesión del cliente ya no está disponible.")
        # Serializa altas del mismo activo, incluso cuando todavía no existe.
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (channel+":"+asset_id,))
        cur.execute("""SELECT a.id,a.cliente_id,a.conexion_id,c.owner_key
                       FROM oraneta.meta_activos a JOIN oraneta.clientes c ON c.id=a.cliente_id
                       WHERE canal=%s AND meta_asset_id=%s""", (channel,asset_id))
        existing = cur.fetchone()
        if existing and (existing["owner_key"] != owner or str(existing["cliente_id"]) != client_id):
            raise AssetConflict("El activo ya está vinculado a otro registro. Usa su registro existente o desconéctalo primero.")
        if existing:
            cur.execute("""UPDATE oraneta.meta_conexiones SET token_cifrado=%s,meta_business_id=%s,
                         meta_user_id=%s,tipo_token=%s,permisos=%s,expira_en=%s,estado='activa',actualizado_en=NOW()
                         WHERE id=%s""",
                        (encrypted,business_id,str(debug.get("user_id") or "") or None,
                         debug.get("type"),debug.get("scopes") or [],expiry,existing["conexion_id"]))
            cur.execute("""UPDATE oraneta.meta_activos SET nombre=%s,metadata=%s,webhook_suscrito=%s,activo=TRUE,
                        actualizado_en=NOW() WHERE id=%s RETURNING id""",
                        (name,Json(details),subscribed,existing["id"]))
        else:
            cur.execute("""INSERT INTO oraneta.meta_conexiones
                (cliente_id,meta_app_id,meta_business_id,meta_user_id,token_cifrado,tipo_token,permisos,expira_en,estado)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'activa') RETURNING id""",
                (client_id,META_APP_ID,business_id,str(debug.get("user_id") or "") or None,encrypted,
                 debug.get("type"),debug.get("scopes") or [],expiry))
            cid=cur.fetchone()["id"]
            cur.execute("""INSERT INTO oraneta.meta_activos
                (cliente_id,conexion_id,canal,meta_asset_id,nombre,metadata,webhook_suscrito,activo)
                VALUES(%s,%s,%s,%s,%s,%s,%s,TRUE) RETURNING id""",
                (client_id,cid,channel,asset_id,name,Json(details),subscribed))
        return str(cur.fetchone()["id"])

SELECT = """SELECT a.id,a.cliente_id,a.canal,a.meta_asset_id,a.nombre,a.metadata,a.webhook_suscrito,
            a.activo,x.meta_business_id,x.expira_en,x.estado,c.owner_key
            FROM oraneta.meta_activos a JOIN oraneta.meta_conexiones x ON a.conexion_id=x.id
            JOIN oraneta.clientes c ON c.id=a.cliente_id"""

def list_assets(owner, client_id=None):
    with closing(get_connection()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        sql=SELECT+" WHERE c.owner_key=%s AND c.activo AND a.activo"
        params=[owner]
        if client_id:
            sql+=" AND a.cliente_id=%s";params.append(client_id)
        cur.execute(sql+" ORDER BY a.creado_en DESC",params)
        return [dict(row) for row in cur.fetchall()]

def get_asset(owner, record_id, with_token=False):
    try: uuid.UUID(str(record_id))
    except (ValueError, TypeError): return None
    with closing(get_connection()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        sql=SELECT
        if with_token: sql=sql.replace("SELECT a.id", "SELECT x.token_cifrado,a.id")
        cur.execute(sql+" WHERE a.id=%s AND c.owner_key=%s AND c.activo AND a.activo",
                    (record_id,owner))
        row=cur.fetchone()
        if not row: return None
        result=dict(row)
        if with_token:
            encrypted=result.pop("token_cifrado")
            if result["estado"]!="activa" or (result["expira_en"] and result["expira_en"] <= datetime.now(timezone.utc)):
                raise AssetConflict("La autorización expiró. Vuelve a conectar el canal.")
            result["token"]=decrypt_token(encrypted)
        return result

def get_inbound_asset(channel, asset_id):
    with closing(get_connection()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(SELECT+" WHERE a.canal=%s AND a.meta_asset_id=%s AND a.activo AND c.activo",
                    (channel,asset_id))
        row=cur.fetchone()
        return dict(row) if row else None

def update_asset(owner, record_id, details=None, subscribed=None):
    with closing(get_connection()) as conn, conn, conn.cursor() as cur:
        cur.execute("""UPDATE oraneta.meta_activos a SET metadata=COALESCE(%s,metadata),
                        webhook_suscrito=COALESCE(%s,webhook_suscrito),actualizado_en=NOW()
                        FROM oraneta.clientes c WHERE a.cliente_id=c.id AND c.owner_key=%s AND a.id=%s""",
                    (Json(details) if details is not None else None,subscribed,owner,record_id))

def delete_asset(owner, record_id):
    with closing(get_connection()) as conn, conn, conn.cursor() as cur:
        cur.execute("""DELETE FROM oraneta.meta_activos a USING oraneta.clientes c
                       WHERE a.cliente_id=c.id AND c.owner_key=%s AND a.id=%s RETURNING a.conexion_id,a.cliente_id""",
                    (owner,record_id))
        row=cur.fetchone()
        if row:
            cur.execute("""DELETE FROM oraneta.meta_conexiones WHERE id=%s AND NOT EXISTS
                        (SELECT 1 FROM oraneta.meta_activos WHERE conexion_id=%s)""",(row[0],row[0]))
            cur.execute("DELETE FROM oraneta.clientes WHERE id=%s AND NOT EXISTS (SELECT 1 FROM oraneta.meta_activos WHERE cliente_id=%s) AND NOT EXISTS (SELECT 1 FROM oraneta.meta_conexiones WHERE cliente_id=%s)",(row[1],row[1],row[1]))

def deletion_records(meta_user_id):
    with closing(get_connection()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(SELECT+" WHERE x.meta_user_id=%s",(meta_user_id,))
        return [dict(r) for r in cur.fetchall()]

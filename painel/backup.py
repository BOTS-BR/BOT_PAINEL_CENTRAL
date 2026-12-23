"""Backup geral e restauração do painel central.

O backup é um ZIP com:
- painel.sqlite  — cópia consistente do banco (sqlite3 backup API)
- manifest.json  — formato/versão/data e se a chave vai junto
- LEIA-ME.txt    — aviso de sigilo e instruções de restauração
- encryption.key — SOMENTE quando a chave vive em arquivo no DATA_DIR.
  Se a chave vem da variável ENCRYPTION_KEY, ela NÃO entra no backup
  (o LEIA-ME avisa que precisa ser guardada à parte).

O backup é sigiloso: contém os dados de todos os clientes (tokens e
credenciais criptografados, saldos, pedidos, estoque).
"""
import io
import json
import os
import sqlite3
import tempfile
import zipfile
from datetime import timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet, InvalidToken

FORMAT = "painel-central-backup"
VERSION = 1
DB_NAME = "painel.sqlite"
KEY_NAME = "encryption.key"
REQUIRED_TABLES = {"settings", "users", "tenants", "wallets", "orders",
                   "payments", "products"}
MAX_BACKUP_BYTES = 200 * 1024 * 1024  # teto de sanidade na validação


class BackupError(Exception):
    """Erro de backup/restauração com mensagem segura para mostrar à dona."""


def _brt(dt):
    return dt.astimezone(ZoneInfo("America/Sao_Paulo"))


def backup_filename(now):
    return "backup-painel-" + _brt(now).strftime("%Y%m%d-%H%M%S") + ".zip"


def _db_snapshot_bytes(db):
    """Cópia consistente do banco via sqlite3 backup API."""
    with db.lock:
        fd, tmp = tempfile.mkstemp(suffix=".sqlite")
        os.close(fd)
        try:
            dest = sqlite3.connect(tmp)
            try:
                db.conn.backup(dest)
            finally:
                dest.close()
            return Path(tmp).read_bytes()
        finally:
            Path(tmp).unlink(missing_ok=True)


def make_backup(db, now):
    """Retorna (nome_do_arquivo, bytes_do_zip)."""
    includes_key = db.key_source == "file" and db.key_file.exists()
    manifest = {
        "format": FORMAT,
        "version": VERSION,
        "created_at": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "created_at_brt": _brt(now).strftime("%d/%m/%Y às %H:%M:%S"),
        "database": DB_NAME,
        "includes_encryption_key": includes_key,
    }
    if includes_key:
        key_text = ("A chave de criptografia (encryption.key) ESTÁ dentro "
                    "deste backup. Guarde o arquivo em lugar seguro: quem "
                    "tiver o backup tem acesso aos dados de todos os clientes.")
    else:
        key_text = ("ATENÇÃO: a chave de criptografia NÃO está neste backup "
                    "(ela vem da variável ENCRYPTION_KEY do serviço). Guarde "
                    "o valor da ENCRYPTION_KEY à parte, em lugar seguro. Sem "
                    "ela, os tokens e credenciais deste banco não "
                    "descriptografam e a restauração não funciona.")
    readme = (
        "BACKUP GERAL — PAINEL CENTRAL DE BOTS\n"
        f"Gerado em {manifest['created_at_brt']} (horário de Brasília)\n\n"
        "🔒 ARQUIVO SIGILOSO: contém os dados de TODOS os clientes "
        "(bots, saldos, pedidos, estoque e credenciais criptografadas). "
        "Não compartilhe com ninguém.\n\n"
        + key_text + "\n\n"
        "COMO RESTAURAR:\n"
        "1. Abra o bot principal e entre no ADM do painel.\n"
        "2. Toque em Backup geral → Restaurar backup.\n"
        "3. Envie este arquivo ZIP e confirme a restauração.\n"
        "Antes de substituir, o painel salva automaticamente um backup do "
        "estado atual na pasta backups/ do volume.\n"
        "Obs.: o Telegram só aceita baixar arquivos de até 20 MB pelo bot; "
        "backups maiores precisam ser restaurados manualmente no volume.\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(DB_NAME, _db_snapshot_bytes(db))
        z.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        z.writestr("LEIA-ME.txt", readme)
        if includes_key:
            z.writestr(KEY_NAME, db.key_file.read_bytes())
    return backup_filename(now), buf.getvalue()


def _check_sqlite(db_bytes):
    """Valida integridade e tabelas; retorna contagens para a confirmação."""
    fd, tmp = tempfile.mkstemp(suffix=".sqlite")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(db_bytes)
        conn = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            if not row or row[0] != "ok":
                raise BackupError("O banco dentro do backup está corrompido.")
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            missing = REQUIRED_TABLES - tables
            if missing:
                raise BackupError(
                    "Este arquivo não é um backup válido do painel "
                    "(faltam tabelas: " + ", ".join(sorted(missing)) + ").")
            stats = {}
            for table in ("users", "tenants", "orders", "payments"):
                stats[table] = conn.execute(
                    f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            sample = conn.execute(
                "SELECT token_enc FROM tenants WHERE token_enc<>'' LIMIT 1"
            ).fetchone()
            stats["_sample_token_enc"] = sample[0] if sample else ""
            return stats
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise BackupError("O banco dentro do backup está ilegível.") from exc
    finally:
        Path(tmp).unlink(missing_ok=True)


def validate_backup(content):
    """Valida o ZIP enviado. Retorna dict com db_bytes, key_bytes, manifest, stats."""
    if not content or len(content) > MAX_BACKUP_BYTES:
        raise BackupError("Arquivo vazio ou grande demais para ser um backup.")
    try:
        z = zipfile.ZipFile(io.BytesIO(content))
        names = z.namelist()
    except zipfile.BadZipFile as exc:
        raise BackupError("Este arquivo não é um ZIP válido.") from exc
    for name in names:  # nada de caminho estranho dentro do ZIP
        if name.startswith(("/", "\\")) or ".." in Path(name).parts:
            raise BackupError("Backup com caminho inválido dentro do ZIP.")
    if "manifest.json" not in names or DB_NAME not in names:
        raise BackupError("Este arquivo não é um backup do painel central "
                          "(faltam manifest.json ou o banco de dados).")
    try:
        manifest = json.loads(z.read("manifest.json").decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise BackupError("O manifesto do backup está ilegível.") from exc
    if manifest.get("format") != FORMAT:
        raise BackupError("Este arquivo não é um backup do painel central.")
    if int(manifest.get("version") or 0) > VERSION:
        raise BackupError("Este backup é de uma versão mais nova do painel. "
                          "Atualize o código antes de restaurar.")
    db_bytes = z.read(DB_NAME)
    key_bytes = z.read(KEY_NAME).strip() if KEY_NAME in names else None
    if key_bytes:
        try:
            Fernet(key_bytes)
        except (ValueError, TypeError) as exc:
            raise BackupError("A chave dentro do backup é inválida.") from exc
    stats = _check_sqlite(db_bytes)
    return {"db_bytes": db_bytes, "key_bytes": key_bytes,
            "manifest": manifest, "stats": stats}


def restore_backup(db, content, now):
    """Restaura o backup validado. Retorna (nome_do_backup_anterior, manifest).

    - valida o arquivo antes de tocar em qualquer coisa;
    - confere que a chave efetiva (a do backup, se houver; senão a atual)
      descriptografa um token de exemplo do banco restaurado;
    - salva backup do estado atual em DATA_DIR/backups/ antes de substituir;
    - se algo falhar no meio, tenta voltar ao estado anterior.
    """
    info = validate_backup(content)
    key_bytes = info["key_bytes"] or db._key_bytes
    sample = info["stats"].get("_sample_token_enc") or ""
    if sample:
        try:
            Fernet(key_bytes).decrypt(sample.encode())
        except (InvalidToken, ValueError, TypeError) as exc:
            raise BackupError(
                "A chave de criptografia não bate com este backup: os tokens "
                "dos clientes não descriptografariam. Restauração cancelada — "
                "confira a ENCRYPTION_KEY do serviço ou use um backup que "
                "inclua a chave.") from exc
    with db.lock:
        # backup do estado atual antes de substituir
        prev_name, prev_zip = make_backup(db, now)
        prev_name = "pre-restauracao-" + prev_name
        backups_dir = db.dir / "backups"
        backups_dir.mkdir(parents=True, exist_ok=True)
        (backups_dir / prev_name).write_bytes(prev_zip)
        try:
            db.conn.close()
            for suffix in ("-wal", "-shm"):
                Path(str(db.path) + suffix).unlink(missing_ok=True)
            tmp = db.path.with_suffix(".sqlite.restore-tmp")
            tmp.write_bytes(info["db_bytes"])
            os.replace(tmp, db.path)
            if info["key_bytes"] and db.key_source == "file":
                db.key_file.write_bytes(info["key_bytes"])
                try:
                    os.chmod(db.key_file, 0o600)
                except OSError:
                    pass
            db.reopen(key_bytes=info["key_bytes"] or None)
            # sessões antigas (wizard/ADM) não fazem sentido pós-restauração
            db.x("DELETE FROM sessions")
        except Exception as exc:
            # tenta voltar ao estado anterior a partir do backup salvo
            try:
                prev = validate_backup(prev_zip)
                db.conn.close()
                for suffix in ("-wal", "-shm"):
                    Path(str(db.path) + suffix).unlink(missing_ok=True)
                tmp = db.path.with_suffix(".sqlite.restore-tmp")
                tmp.write_bytes(prev["db_bytes"])
                os.replace(tmp, db.path)
                db.reopen()
            except Exception:
                pass
            raise BackupError(
                "Falha durante a restauração; tentei manter o estado "
                f"anterior (backup salvo em backups/{prev_name}).") from exc
    return prev_name, info["manifest"]

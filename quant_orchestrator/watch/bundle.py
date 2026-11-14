"""加密打包与跨机恢复「实盘做T工作台」设置和本地数据（支持运行中 WAL 数据库在线一致备份）。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .settings import ROOT

MAGIC = b"QOWATCH1"
SALT_LEN = 16
NONCE_LEN = 12
KDF_ITERS = 600_000
MANIFEST_NAME = "MANIFEST.json"

BUNDLE_FILES: tuple[str, ...] = (
    "quant_orchestrator/.env",
    "data/ai_watch.json",
    "data/ai_watch_calib.json",
    "data/ai_watch_pre_magpie.json",
    "data/a_share_trade_days.json",
)
BUNDLE_DIRS: tuple[str, ...] = ("data/ai_watch_minutes",)
DB_REL = "data/ai_watch.db"
PAPER_DB_REL = "data/paper_trading.db"
_DB_SIDECARS = ("-wal", "-shm", "-journal")


def _derive_key(passphrase: str, salt: bytes) -> bytes:
    """用 PBKDF2-HMAC-SHA256 从口令派生 256 位对称密钥。"""
    if not passphrase:
        raise ValueError("迁移包口令不能为空")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=KDF_ITERS,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def _sha256(path: Path) -> str:
    """分块计算文件 SHA-256，避免大库占用过多内存。"""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _backup_sqlite(src: Path, dst: Path) -> None:
    """使用 SQLite Online Backup API 导出并发 WAL 事务一致的独立库副本。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(str(src), timeout=30.0)
    dst_conn = sqlite3.connect(str(dst), timeout=30.0)
    try:
        src_conn.execute("PRAGMA busy_timeout=10000")
        src_conn.backup(dst_conn, pages=4096, sleep=0.01)
        chk = dst_conn.execute("PRAGMA integrity_check").fetchone()
        if not chk or chk[0] != "ok":
            raise RuntimeError(f"SQLite 备份完整性校验失败: {chk}")
    finally:
        dst_conn.close()
        src_conn.close()


def _validate_rel_path(rel: str, root: Path) -> Path:
    """校验包内相对路径安全且位于允许恢复的工作台设置/数据白名单下。"""
    if not rel or "\\" in rel or ":" in rel or rel.startswith("/"):
        raise ValueError(f"非法包内路径: {rel!r}")
    posix = PurePosixPath(rel)
    parts = posix.parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"禁止路径穿越: {rel!r}")
    norm = posix.as_posix()
    allowed = norm == "quant_orchestrator/.env" or (
        parts[0] == "data" and len(parts) >= 2 and not norm.endswith(_DB_SIDECARS)
    )
    if not allowed:
        raise ValueError(f"超出允许恢复范围的路径: {rel!r}")
    root_resolved = root.resolve()
    target = (root_resolved / norm).resolve()
    if not target.is_relative_to(root_resolved):
        raise ValueError(f"目标路径逃逸根目录: {rel!r}")
    return target


def _collect_sources(root: Path, stage_dir: Path, include_paper: bool) -> list[tuple[str, Path]]:
    """收集工作台设置与数据文件，对 SQLite 库执行热备份至临时区。"""
    items: list[tuple[str, Path]] = []
    for rel in BUNDLE_FILES:
        src = root / rel
        if src.is_file():
            items.append((rel, src))
    for drel in BUNDLE_DIRS:
        ddir = root / drel
        if ddir.is_dir():
            for child in sorted(ddir.rglob("*")):
                if child.is_file():
                    rel = child.relative_to(root).as_posix()
                    items.append((rel, child))
    db_rels = [DB_REL] + ([PAPER_DB_REL] if include_paper else [])
    for dbrel in db_rels:
        src_db = root / dbrel
        if src_db.is_file():
            snap = stage_dir / dbrel
            _backup_sqlite(src_db, snap)
            items.append((dbrel, snap))
    return items


def export_bundle(
    out_path: Path,
    passphrase: str,
    root: Path | None = None,
    include_paper: bool = False,
) -> dict:
    """将工作台 .env、配置、校准与热备份数据库打包并用 AES-256-GCM 加密。"""
    root_dir = ROOT if root is None else Path(root)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        items = _collect_sources(root_dir, td_path / "snap", include_paper=include_paper)
        if not items:
            raise FileNotFoundError(f"未在 {root_dir} 找到任何可打包的工作台设置或数据文件")

        zip_path = td_path / "bundle.zip"
        manifest_files = []
        raw_bytes = 0
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for rel, src in items:
                _validate_rel_path(rel, root_dir)
                size = src.stat().st_size
                raw_bytes += size
                manifest_files.append({"path": rel, "size": size, "sha256": _sha256(src)})
                zf.write(src, arcname=rel)
            manifest = {
                "version": 1,
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "files": manifest_files,
            }
            zf.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))

        salt = os.urandom(SALT_LEN)
        nonce = os.urandom(NONCE_LEN)
        key = _derive_key(passphrase, salt)
        ct = AESGCM(key).encrypt(nonce, zip_path.read_bytes(), MAGIC)

    tmp_out = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp_out.write_bytes(MAGIC + salt + nonce + ct)
    tmp_out.replace(out_path)
    return {
        "out_path": str(out_path),
        "file_count": len(manifest_files),
        "raw_bytes": raw_bytes,
        "bundle_bytes": out_path.stat().st_size,
        "files": [m["path"] for m in manifest_files],
    }


def _check_sqlite_ok(path: Path) -> None:
    conn = sqlite3.connect(str(path), timeout=10.0)
    try:
        chk = conn.execute("PRAGMA integrity_check").fetchone()
        if not chk or chk[0] != "ok":
            raise ValueError(f"迁移包内数据库校验异常 ({path.name}): {chk}")
    finally:
        conn.close()


def _install_file(src: Path, target: Path, force: bool) -> bool:
    if target.exists():
        if not force:
            return False
        if target.is_symlink():
            raise ValueError(f"目标路径为符号链接，拒绝写入: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".import_tmp")
    shutil.copy2(src, tmp)
    try:
        tmp.replace(target)
    except PermissionError as exc:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"无法覆盖 {target}（请先停止正在运行的实盘做T工作台后再导入）") from exc
    if target.suffix == ".db":
        for suffix in _DB_SIDECARS:
            Path(str(target) + suffix).unlink(missing_ok=True)
    return True


def import_bundle(
    bundle_path: Path,
    passphrase: str,
    root: Path | None = None,
    force: bool = True,
) -> dict:
    """校验口令与完整性后将加密迁移包恢复至工作区。"""
    root_dir = ROOT if root is None else Path(root)
    blob = Path(bundle_path).read_bytes()
    header_len = len(MAGIC) + SALT_LEN + NONCE_LEN
    if len(blob) <= header_len + 16 or not blob.startswith(MAGIC):
        raise ValueError("不是有效的 Quant-Agent 工作台迁移包")

    salt = blob[len(MAGIC):len(MAGIC) + SALT_LEN]
    nonce = blob[len(MAGIC) + SALT_LEN:header_len]
    ct = blob[header_len:]
    key = _derive_key(passphrase, salt)
    try:
        raw_zip = AESGCM(key).decrypt(nonce, ct, MAGIC)
    except InvalidTag as exc:
        raise ValueError("解密失败：口令错误或迁移包已损坏") from exc

    restored: list[str] = []
    skipped: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        zip_path = td_path / "bundle.zip"
        zip_path.write_bytes(raw_zip)
        stage_dir = td_path / "stage"
        stage_dir.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(zip_path, "r") as zf:
            if MANIFEST_NAME not in zf.namelist():
                raise ValueError("迁移包缺少 MANIFEST.json")
            manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
            expected = {entry["path"]: entry for entry in manifest.get("files", [])}
            payload_names = []
            for info in zf.infolist():
                if info.is_dir() or info.filename == MANIFEST_NAME:
                    continue
                if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    raise ValueError(f"拒绝包含符号链接的包条目: {info.filename!r}")
                _validate_rel_path(info.filename, root_dir)
                if info.filename not in expected:
                    raise ValueError(f"存在未列入清单的包条目: {info.filename!r}")
                dest = (stage_dir / info.filename).resolve()
                if not dest.is_relative_to(stage_dir.resolve()):
                    raise ValueError(f"包条目解压路径越界: {info.filename!r}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_f, dest.open("wb") as out_f:
                    shutil.copyfileobj(src_f, out_f, length=1 << 20)
                if _sha256(dest) != expected[info.filename]["sha256"]:
                    raise ValueError(f"包内文件 SHA-256 校验失败: {info.filename}")
                if dest.suffix == ".db":
                    _check_sqlite_ok(dest)
                payload_names.append(info.filename)

            if set(payload_names) != set(expected):
                raise ValueError("迁移包清单与实际文件内容不一致")

        for rel in payload_names:
            target = _validate_rel_path(rel, root_dir)
            if _install_file(stage_dir / rel, target, force=force):
                restored.append(rel)
            else:
                skipped.append(rel)

    return {"restored": restored, "skipped": skipped, "root": str(root_dir)}

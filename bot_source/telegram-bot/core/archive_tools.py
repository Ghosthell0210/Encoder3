"""Explorador seguro de archivos /ls y extractor rootless ZIP/TAR/7z/RAR."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import tarfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

from core.ffmpeg_bootstrap import ensure_7zz

logger = logging.getLogger("hydrocompress.archives")

ARCHIVE_EXTENSIONS = {
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".gz",
    ".tgz",
    ".bz2",
    ".xz",
    ".tar.gz",
    ".tar.xz",
    ".tar.bz2",
    ".z01",
    ".r00",
    ".001",
}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".ts", ".m4v", ".3gp"}

_MULTIPART_RAR_RE = re.compile(r"^(.+)\.part0*(\d+)\.rar$", re.IGNORECASE)
_MULTIPART_SEQ_RE = re.compile(r"^(.+\.(?:zip|7z|rar|tar))\.(0*\d{2,3})$", re.IGNORECASE)
_MULTIPART_GENERIC_001_RE = re.compile(r"^(.+)\.(0*\d{3})$", re.IGNORECASE)
_MULTIPART_Z_RE = re.compile(r"^(.+)\.z(\d{2})$", re.IGNORECASE)
_MULTIPART_R_RE = re.compile(r"^(.+)\.r(\d{2})$", re.IGNORECASE)


DEFAULT_WORKSPACE_TTL_HOURS: float = 48.0
_TTL_FILENAME = "workspace_ttl.json"


@dataclass(slots=True)
class WorkspaceEntry:
    name: str
    rel_path: str
    is_dir: bool
    size: int
    is_archive: bool
    is_video: bool
    ttl_remaining_sec: int = 0


def unique_workspace_path(workspace_root: Path, filename: str) -> Path:
    """Devuelve una ruta segura y sin colisiones dentro de workspace_root."""
    root = workspace_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    raw = (filename or "archivo.bin").strip()
    raw = re.sub(r"[®™©]+", "", raw)
    raw = re.sub(r"[:/\\|]+", " ", raw)
    clean = "".join(c if c.isalnum() or c in " -_.()[]" else " " for c in raw)
    clean = re.sub(r"_+", "_", clean)
    clean = " ".join(clean.split()).strip(" ._")
    if not clean:
        clean = "archivo.bin"
    candidate = resolve_workspace_path(root, clean)
    if not candidate.exists():
        return candidate
    stem = candidate.stem[:96] or "archivo"
    suffix = candidate.suffix
    idx = 2
    while True:
        alt = resolve_workspace_path(root, f"{stem} ({idx}){suffix}")
        if not alt.exists():
            return alt
        idx += 1


def _ttl_file(data_dir: Path) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / _TTL_FILENAME


def load_workspace_ttl(data_dir: Path) -> dict[str, float]:
    fp = _ttl_file(data_dir)
    if not fp.is_file():
        return {}
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        out: dict[str, float] = {}
        for k, v in raw.items():
            key = str(k or "").strip().replace("\\", "/").lstrip("/")
            if not key:
                continue
            with contextlib.suppress(TypeError, ValueError):
                ts = float(v)
                if ts > 0:
                    out[key] = ts
        return out
    except Exception:
        return {}


def _save_workspace_ttl(data_dir: Path, mapping: dict[str, float]) -> None:
    fp = _ttl_file(data_dir)
    tmp = fp.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(mapping, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(fp)
    except OSError as exc:
        logger.debug("No se pudo guardar %s: %s", fp, exc)
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def register_workspace_ttl(
    workspace_root: Path,
    data_dir: Path,
    saved_path: Path,
    ttl_hours: float = DEFAULT_WORKSPACE_TTL_HOURS,
) -> float:
    """Registra la expiración (48h por defecto) de un archivo guardado en /ls."""
    root = workspace_root.resolve()
    rel = saved_path.resolve().relative_to(root).as_posix()
    expires_at = time.time() + max(0.01, float(ttl_hours)) * 3600.0
    mapping = load_workspace_ttl(data_dir)
    mapping[rel] = expires_at
    _save_workspace_ttl(data_dir, mapping)
    return expires_at


def remove_workspace_ttl(data_dir: Path, rel_path: str) -> None:
    norm = (rel_path or "").strip().replace("\\", "/").strip("/")
    if not norm:
        return
    mapping = load_workspace_ttl(data_dir)
    changed = False
    prefix = f"{norm}/"
    for k in list(mapping.keys()):
        if k == norm or k.startswith(prefix):
            mapping.pop(k, None)
            changed = True
    if changed:
        _save_workspace_ttl(data_dir, mapping)


def cleanup_expired_workspace_files(workspace_root: Path, data_dir: Path) -> int:
    """Elimina archivos de /ls cuya ventana de 48h haya vencido y limpia el registro TTL."""
    mapping = load_workspace_ttl(data_dir)
    if not mapping:
        return 0
    root = workspace_root.resolve()
    now = time.time()
    removed = 0
    changed = False
    for rel, expires_at in list(mapping.items()):
        try:
            target = resolve_workspace_path(root, rel)
        except PermissionError:
            mapping.pop(rel, None)
            changed = True
            continue
        if not target.exists():
            mapping.pop(rel, None)
            changed = True
            continue
        if expires_at <= now:
            try:
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                else:
                    target.unlink(missing_ok=True)
                removed += 1
            except OSError as exc:
                logger.debug("No se pudo eliminar archivo expirado %s: %s", target, exc)
            if not target.exists():
                mapping.pop(rel, None)
                changed = True
    if changed:
        _save_workspace_ttl(data_dir, mapping)
    return removed


def resolve_workspace_path(workspace_root: Path, rel_path: str) -> Path:
    """Resuelve una ruta relativa dentro de workspace_root bloqueando path traversal."""
    root = workspace_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    clean_rel = (rel_path or "").strip().lstrip("/\\")
    candidate = (root / clean_rel).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise PermissionError("Ruta fuera del espacio de trabajo permitido.") from exc
    return candidate


def is_archive_file(path: Path) -> bool:
    low = path.name.lower()
    if any(low.endswith(ext) for ext in ARCHIVE_EXTENSIONS):
        return True
    return bool(
        _MULTIPART_RAR_RE.match(low)
        or _MULTIPART_Z_RE.match(low)
        or _MULTIPART_R_RE.match(low)
        or _MULTIPART_SEQ_RE.match(low)
    )


def is_video_file(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTENSIONS


def list_workspace_dir(
    workspace_root: Path,
    rel_path: str = "",
    data_dir: Path | None = None,
) -> list[WorkspaceEntry]:
    target = resolve_workspace_path(workspace_root, rel_path)
    if not target.exists() or not target.is_dir():
        return []
    root = workspace_root.resolve()
    ttl_map = load_workspace_ttl(data_dir) if data_dir is not None else {}
    now = time.time()
    entries: list[WorkspaceEntry] = []
    with os.scandir(target) as it:
        for item in it:
            if item.is_symlink():
                continue
            p = Path(item.path)
            is_dir = item.is_dir(follow_symlinks=False)
            size = 0 if is_dir else item.stat(follow_symlinks=False).st_size
            rel_posix = p.relative_to(root).as_posix()
            rel = str(p.relative_to(root))
            exp = ttl_map.get(rel_posix, 0.0)
            rem_sec = max(0, int(exp - now)) if exp > now else 0
            entries.append(
                WorkspaceEntry(
                    name=item.name,
                    rel_path=rel,
                    is_dir=is_dir,
                    size=size,
                    is_archive=(not is_dir and is_archive_file(p)),
                    is_video=(not is_dir and is_video_file(p)),
                    ttl_remaining_sec=rem_sec,
                )
            )
    entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
    return entries


def _max_extract_bytes(max_extract_gb: float | None = None) -> tuple[int, float]:
    gb = max_extract_gb
    if gb is None:
        raw = os.getenv("MAX_EXTRACT_GB", "20").strip()
        try:
            gb = float(raw) if raw else 20.0
        except ValueError:
            gb = 20.0
    gb = max(1e-6, float(gb))
    return int(gb * (1024**3)), gb


def _detect_multipart_archive(archive_path: Path) -> tuple[bool, Path]:
    """Detecta archivos divididos (.part1.rar, .z01, .r00, .001) y resuelve su volumen inicial."""
    name = archive_path.name
    parent = archive_path.parent

    m_rar = _MULTIPART_RAR_RE.match(name)
    if m_rar:
        stem, num_str = m_rar.group(1), m_rar.group(2)
        if int(num_str) == 1:
            return True, archive_path
        for cand_num in ("1", "01", "001"):
            cand = parent / f"{stem}.part{cand_num}.rar"
            if cand.is_file():
                return True, cand
        raise RuntimeError(f"Archivo dividido detectado ({name}), pero falta el volumen inicial (.part1.rar).")

    m_z = _MULTIPART_Z_RE.match(name)
    if m_z:
        stem = m_z.group(1)
        cand = parent / f"{stem}.zip"
        if cand.is_file():
            return True, cand
        raise RuntimeError(f"Archivo ZIP dividido detectado ({name}), pero falta el volumen principal {stem}.zip.")

    m_r = _MULTIPART_R_RE.match(name)
    if m_r:
        stem = m_r.group(1)
        cand = parent / f"{stem}.rar"
        if cand.is_file():
            return True, cand
        raise RuntimeError(f"Archivo RAR dividido detectado ({name}), pero falta el volumen principal {stem}.rar.")

    m_seq = _MULTIPART_SEQ_RE.match(name) or _MULTIPART_GENERIC_001_RE.match(name)
    if m_seq:
        stem, num_str = m_seq.group(1), m_seq.group(2)
        if int(num_str) == 1:
            return True, archive_path
        cand = parent / f"{stem}.001"
        if cand.is_file():
            return True, cand
        raise RuntimeError(f"Archivo dividido detectado ({name}), pero falta la primera parte ({stem}.001).")

    # Comprobar si un .zip o .rar tiene partes compañeras (.z01 / .r00)
    low = name.lower()
    if low.endswith(".zip") and (parent / f"{archive_path.stem}.z01").is_file():
        return True, archive_path
    if low.endswith(".rar") and (parent / f"{archive_path.stem}.r00").is_file():
        return True, archive_path

    return False, archive_path


def _cleanup_symlinks(dest_dir: Path) -> int:
    """Elimina cualquier enlace simbólico o ruta fuera de dest_dir creada durante la extracción."""
    removed = 0
    dest_root = dest_dir.resolve()
    for root, dirs, files in os.walk(dest_root, topdown=False, followlinks=False):
        root_p = Path(root)
        for fn in files:
            p = root_p / fn
            try:
                if p.is_symlink():
                    p.unlink(missing_ok=True)
                    removed += 1
                    continue
                p.resolve().relative_to(dest_root)
            except (OSError, ValueError):
                with contextlib.suppress(OSError):
                    p.unlink(missing_ok=True)
                removed += 1
        for dn in dirs:
            p = root_p / dn
            if p.is_symlink():
                with contextlib.suppress(OSError):
                    p.unlink(missing_ok=True)
                removed += 1
    return removed


def _dir_size_bytes(dest_dir: Path) -> int:
    total = 0
    for root, _, files in os.walk(dest_dir, followlinks=False):
        for fn in files:
            p = Path(root) / fn
            if p.is_symlink():
                continue
            with contextlib.suppress(OSError):
                total += p.stat(follow_symlinks=False).st_size
    return total


def _is_password_error_text(text: str) -> bool:
    low = (text or "").lower()
    if any(k in low for k in ("unexpected end of data", "unexpected end of archive", "can not open the file as archive")):
        if "wrong password" not in low and "encrypted" not in low:
            return False
    return any(
        k in low
        for k in (
            "wrong password",
            "can not open encrypted",
            "encrypted",
            "password",
            "contraseña",
            "data error in encrypted",
            "crc failed in encrypted",
            "headers error",
        )
    )


def _is_missing_volume_text(text: str) -> bool:
    low = (text or "").lower()
    return any(
        k in low
        for k in (
            "missing volume",
            "cannot find volume",
            "can not find volume",
            "next volume",
            "falta el volumen",
            "falta la primera parte",
        )
    )


def _is_corrupt_archive_text(text: str) -> bool:
    low = (text or "").lower()
    return any(
        k in low
        for k in (
            "unexpected end of data",
            "unexpected end of archive",
            "can not open the file as archive",
            "is not archive",
            "bad zipfile",
            "file is not a zip file",
            "truncated",
        )
    )


@dataclass(slots=True)
class ArchiveProbeResult:
    status: str  # ok | needs_password | wrong_password | missing_volume | corrupt | html | error
    detail: str
    is_encrypted: bool = False
    format_name: str = "unknown"


def _detect_archive_magic(archive_path: Path) -> tuple[str, bytes]:
    with contextlib.suppress(OSError):
        with archive_path.open("rb") as fh:
            head = fh.read(64)
        low_head = head.lstrip().lower()
        if low_head.startswith((b"<!doctype", b"<html", b"<head", b"<title", b"<?xml")):
            return ("html", head)
        if head.startswith(b"Rar!\x1a\x07\x01\x00") or head.startswith(b"Rar!\x1a\x07\x00"):
            return ("rar", head)
        if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
            return ("zip", head)
        if head.startswith(b"7z\xbc\xaf\x27\x1c"):
            return ("7z", head)
        if head.startswith(b"\x1f\x8b"):
            return ("tar.gz", head)
        if head.startswith(b"\xfd7zXZ\x00"):
            return ("tar.xz", head)
        if head.startswith(b"BZh"):
            return ("tar.bz2", head)
        return ("unknown", head)
    return ("unknown", b"")


async def probe_archive_status(
    archive_path: Path,
    bin_dir: Path,
    password: str | None = None,
    *,
    timeout_sec: float = 45.0,
) -> ArchiveProbeResult:
    """Inspecciona rápidamente un archivo comprimido para distinguir contraseña, corrupción o volumen faltante."""
    if not archive_path.is_file():
        return ArchiveProbeResult("corrupt", "El archivo comprimido no existe en disco.")
    try:
        if archive_path.stat().st_size <= 0:
            return ArchiveProbeResult("corrupt", "El archivo descargado está vacío (0 bytes).")
    except OSError as exc:
        return ArchiveProbeResult("error", f"No se pudo leer el archivo: {exc}")

    fmt, _ = _detect_archive_magic(archive_path)
    if fmt == "html":
        return ArchiveProbeResult(
            "html",
            "El servidor devolvió una página HTML en lugar del archivo comprimido.",
            format_name="html",
        )

    low_name = archive_path.name.lower()
    if fmt == "unknown" and low_name.endswith((".rar", ".zip", ".7z")):
        # No descartar .tar ni formatos poco comunes si no termina en rar/zip/7z
        return ArchiveProbeResult(
            "corrupt",
            f"El archivo {archive_path.name} no tiene una cabecera válida o quedó incompleto.",
            format_name=Path(low_name).suffix.lstrip("."),
        )

    try:
        is_multipart, target_archive = _detect_multipart_archive(archive_path)
    except Exception as exc:
        msg = str(exc)
        st = "missing_volume" if _is_missing_volume_text(msg) else "error"
        return ArchiveProbeResult(st, msg, format_name=fmt)

    low_target = target_archive.name.lower()
    if not is_multipart and low_target.endswith(".zip"):
        try:
            def _probe_zip() -> ArchiveProbeResult:
                with zipfile.ZipFile(target_archive, "r") as zf:
                    infos = [i for i in zf.infolist() if not i.is_dir()]
                    encrypted = any(bool(i.flag_bits & 0x1) for i in infos)
                    if encrypted and not password:
                        return ArchiveProbeResult(
                            "needs_password",
                            f"El archivo {target_archive.name} exige contraseña.",
                            is_encrypted=True,
                            format_name="zip",
                        )
                    pwd_b = password.encode("utf-8") if password else None
                    for info in infos:
                        if info.file_size <= 0 and not encrypted:
                            continue
                        try:
                            with zf.open(info, "r", pwd=pwd_b) as src:
                                src.read(4096)
                            return ArchiveProbeResult("ok", "Archivo ZIP verificado.", is_encrypted=encrypted, format_name="zip")
                        except NotImplementedError:
                            return ArchiveProbeResult("needs_7zz", "ZIP AES", is_encrypted=encrypted, format_name="zip")
                        except RuntimeError as zexc:
                            if _is_password_error_text(str(zexc)):
                                return ArchiveProbeResult(
                                    "wrong_password" if password else "needs_password",
                                    "Contraseña incorrecta para el archivo ZIP." if password else f"El archivo {target_archive.name} exige contraseña.",
                                    is_encrypted=True,
                                    format_name="zip",
                                )
                            return ArchiveProbeResult("corrupt", f"Archivo ZIP dañado: {zexc}", format_name="zip")
                    return ArchiveProbeResult("ok", "Archivo ZIP verificado.", is_encrypted=encrypted, format_name="zip")

            zip_res = await asyncio.to_thread(_probe_zip)
            if zip_res.status != "needs_7zz":
                return zip_res
        except zipfile.BadZipFile:
            return ArchiveProbeResult("corrupt", f"El archivo {target_archive.name} está dañado o incompleto.", format_name="zip")
        except Exception as exc:
            return ArchiveProbeResult("error", str(exc)[:180], format_name="zip")

    if not is_multipart and any(low_target.endswith(ext) for ext in (".tar", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2")):
        return ArchiveProbeResult("ok", "Archivo TAR válido.", format_name="tar")

    exe = await asyncio.to_thread(ensure_7zz, bin_dir)
    if not exe:
        return ArchiveProbeResult("error", "No hay herramienta 7zz o unrar disponible.", format_name=fmt)

    exe_name = Path(exe).name.lower()
    if exe_name != "unrar" and password is None:
        list_cmd = [exe, "l", "-slt", "-y", "-p", str(target_archive)]
        list_proc = await asyncio.create_subprocess_exec(
            *list_cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            l_out_b, l_err_b = await asyncio.wait_for(list_proc.communicate(), timeout=min(timeout_sec, 20.0))
            l_out = (l_out_b or b"").decode("utf-8", errors="replace")
            l_err = (l_err_b or b"").decode("utf-8", errors="replace")
            l_comb = l_err + "\n" + l_out
            if list_proc.returncode == 0:
                if "encrypted = +" in l_out.lower():
                    return ArchiveProbeResult(
                        "needs_password",
                        f"El archivo {target_archive.name} exige contraseña.",
                        is_encrypted=True,
                        format_name=fmt,
                    )
                if "headers error" in l_comb.lower():
                    return ArchiveProbeResult(
                        "corrupt",
                        f"La cabecera de {target_archive.name} está dañada o incompleta.",
                        format_name=fmt,
                    )
                return ArchiveProbeResult("ok", "Archivo listo para descomprimir.", is_encrypted=False, format_name=fmt)
            if _is_missing_volume_text(l_comb):
                return ArchiveProbeResult("missing_volume", f"Falta parte siguiente para {target_archive.name}.", format_name=fmt)
            if _is_corrupt_archive_text(l_comb):
                return ArchiveProbeResult("corrupt", f"El archivo {target_archive.name} está dañado o incompleto.", format_name=fmt)
            if _is_password_error_text(l_comb):
                return ArchiveProbeResult(
                    "needs_password",
                    f"El archivo {target_archive.name} exige contraseña.",
                    is_encrypted=True,
                    format_name=fmt,
                )
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                list_proc.kill()
            with contextlib.suppress(Exception):
                await list_proc.wait()

    if exe_name == "unrar":
        pwd_arg = f"-p{password}" if password else "-p-"
        cmd = [exe, "t", "-y", pwd_arg, str(target_archive)]
    else:
        pwd_arg = f"-p{password}" if password else "-p"
        cmd = [exe, "t", "-y", pwd_arg, str(target_archive)]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        return ArchiveProbeResult(
            "needs_password" if not password else "error",
            f"Tiempo límite ({int(timeout_sec)}s) verificando {target_archive.name}.",
            is_encrypted=not bool(password),
            format_name=fmt,
        )

    combined = (err_b or b"").decode("utf-8", errors="replace") + "\n" + (out_b or b"").decode("utf-8", errors="replace")
    if proc.returncode == 0:
        return ArchiveProbeResult("ok", "Archivo verificado.", is_encrypted=bool(password), format_name=fmt)
    if _is_missing_volume_text(combined):
        return ArchiveProbeResult("missing_volume", f"Falta parte siguiente para {target_archive.name}.", format_name=fmt)
    if _is_corrupt_archive_text(combined):
        return ArchiveProbeResult("corrupt", f"El archivo {target_archive.name} está dañado o incompleto.", format_name=fmt)
    if _is_password_error_text(combined):
        if password:
            return ArchiveProbeResult(
                "wrong_password",
                "La contraseña proporcionada es incorrecta.",
                is_encrypted=True,
                format_name=fmt,
            )
        return ArchiveProbeResult(
            "needs_password",
            f"El archivo {target_archive.name} exige contraseña.",
            is_encrypted=True,
            format_name=fmt,
        )
    detail = combined.strip()[:200] or f"código {proc.returncode}"
    return ArchiveProbeResult("error", f"No se pudo verificar {target_archive.name}: {detail}", format_name=fmt)


def _safe_extract_zip(
    archive_path: Path,
    dest_dir: Path,
    password: str | None = None,
    max_bytes: int = 20 * (1024**3),
    max_gb: float = 20.0,
) -> list[Path]:
    extracted: list[Path] = []
    dest_root = dest_dir.resolve()
    total_written = 0
    pwd_bytes = password.encode("utf-8") if password else None

    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            # Ignorar enlaces simbólicos POSIX dentro de ZIP
            if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                continue
            if info.file_size > 0 and (total_written + info.file_size) > max_bytes:
                raise RuntimeError(
                    f"El contenido descomprimido supera el límite configurado (MAX_EXTRACT_GB={max_gb:.1f} GB)."
                )
            target = (dest_root / info.filename).resolve()
            target.relative_to(dest_root)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(info, "r", pwd=pwd_bytes) as src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(256 * 1024)
                        if not chunk:
                            break
                        total_written += len(chunk)
                        if total_written > max_bytes:
                            raise RuntimeError(
                                f"El contenido descomprimido supera el límite configurado (MAX_EXTRACT_GB={max_gb:.1f} GB)."
                            )
                        dst.write(chunk)
            except RuntimeError as exc:
                if _is_password_error_text(str(exc)):
                    if password:
                        raise RuntimeError("Contraseña incorrecta para el archivo ZIP.") from exc
                    raise RuntimeError("El archivo ZIP exige contraseña. Indica una contraseña para extraerlo.") from exc
                raise
            extracted.append(target)
    return extracted


def _safe_extract_tar(
    archive_path: Path,
    dest_dir: Path,
    max_bytes: int = 20 * (1024**3),
    max_gb: float = 20.0,
) -> list[Path]:
    extracted: list[Path] = []
    dest_root = dest_dir.resolve()
    total_written = 0
    with tarfile.open(archive_path, "r:*") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            if member.size > 0 and (total_written + member.size) > max_bytes:
                raise RuntimeError(
                    f"El contenido descomprimido supera el límite configurado (MAX_EXTRACT_GB={max_gb:.1f} GB)."
                )
            target = (dest_root / member.name).resolve()
            target.relative_to(dest_root)
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is not None:
                with src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(256 * 1024)
                        if not chunk:
                            break
                        total_written += len(chunk)
                        if total_written > max_bytes:
                            raise RuntimeError(
                                f"El contenido descomprimido supera el límite configurado (MAX_EXTRACT_GB={max_gb:.1f} GB)."
                            )
                        dst.write(chunk)
                extracted.append(target)
    return extracted


async def extract_archive(
    archive_path: Path,
    dest_dir: Path,
    bin_dir: Path,
    password: str | None = None,
    max_extract_gb: float | None = None,
    timeout_sec: float = 300.0,
) -> list[Path]:
    """Descomprime .zip, .tar.*, .7z o .rar (incluyendo multiparte y contraseña) con límite MAX_EXTRACT_GB y sin symlinks."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    max_bytes, max_gb = _max_extract_bytes(max_extract_gb)
    is_multipart, target_archive = _detect_multipart_archive(archive_path)
    low = target_archive.name.lower()

    if not is_multipart and low.endswith(".zip"):
        try:
            return await asyncio.to_thread(
                _safe_extract_zip, target_archive, dest_dir, password, max_bytes, max_gb
            )
        except NotImplementedError:
            # ZIP con cifrado AES/Deflate64 no soportado por zipfile stdlib: usar 7zz
            pass

    if not is_multipart and any(low.endswith(ext) for ext in (".tar", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2")):
        return await asyncio.to_thread(_safe_extract_tar, target_archive, dest_dir, max_bytes, max_gb)

    exe = await asyncio.to_thread(ensure_7zz, bin_dir)
    if not exe:
        raise RuntimeError("No hay herramienta 7zz o unrar disponible para este formato.")

    exe_name = Path(exe).name.lower()
    if exe_name == "unrar":
        pwd_arg = f"-p{password}" if password else "-p-"
        cmd = [exe, "x", "-o+", "-y", pwd_arg, str(target_archive), str(dest_dir)]
    else:
        pwd_arg = f"-p{password}" if password else "-p"
        cmd = [exe, "x", "-y", pwd_arg, f"-o{dest_dir}", str(target_archive)]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def _watch_size() -> str | None:
        while proc.returncode is None:
            await asyncio.sleep(0.5)
            cur_bytes = await asyncio.to_thread(_dir_size_bytes, dest_dir)
            if cur_bytes > max_bytes:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
                return (
                    f"El tamaño descomprimido supera el límite configurado (MAX_EXTRACT_GB={max_gb:.1f} GB)."
                )
        return None

    watcher = asyncio.create_task(_watch_size())
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except asyncio.TimeoutError as exc:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        watcher.cancel()
        if not password:
            raise RuntimeError(
                f"Tiempo límite ({int(timeout_sec)}s) agotado: el archivo puede exigir contraseña y no se proporcionó ninguna."
            ) from exc
        raise RuntimeError(f"Tiempo límite ({int(timeout_sec)}s) agotado extrayendo {target_archive.name}.") from exc

    size_err = await watcher if watcher.done() else None
    if not watcher.done():
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher

    _cleanup_symlinks(dest_dir)

    if size_err:
        shutil.rmtree(dest_dir, ignore_errors=True)
        raise RuntimeError(size_err)

    if proc.returncode != 0:
        combined = (err_b or b"").decode("utf-8", errors="replace") + "\n" + (out_b or b"").decode("utf-8", errors="replace")
        if _is_missing_volume_text(combined):
            raise RuntimeError(f"Falta una parte compañera para descomprimir {target_archive.name}.")
        if _is_corrupt_archive_text(combined):
            raise RuntimeError(f"El archivo {target_archive.name} está dañado o incompleto.")
        if _is_password_error_text(combined):
            if password:
                raise RuntimeError("La contraseña proporcionada es incorrecta o el archivo está dañado.")
            raise RuntimeError(
                f"El archivo {target_archive.name} exige contraseña y no se proporcionó ninguna."
            )
        detail = (err_b or out_b).decode("utf-8", errors="replace").strip()[:240]
        raise RuntimeError(f"Error descomprimiendo {target_archive.name}: {detail}")

    total_after = _dir_size_bytes(dest_dir)
    if total_after > max_bytes:
        shutil.rmtree(dest_dir, ignore_errors=True)
        raise RuntimeError(
            f"El tamaño descomprimido supera el límite configurado (MAX_EXTRACT_GB={max_gb:.1f} GB)."
        )

    extracted: list[Path] = []
    for root, _, files in os.walk(dest_dir, followlinks=False):
        for fn in files:
            p = Path(root) / fn
            if not p.is_symlink():
                extracted.append(p)
    return sorted(extracted)

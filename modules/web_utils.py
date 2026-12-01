from __future__ import annotations

import hashlib
import json
import os
import re
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Iterable

from . import engine

MAX_PDF_FILES = 4000
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024
MAX_ARCHIVE_RATIO = 250
ZIP_PART_TARGET_BYTES = 80 * 1024 * 1024


def safe_name(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._ -]+", "_", str(value or "arquivo"))
    value = re.sub(r"\s+", " ", value).strip(" ._")
    return value[:150] or "arquivo"


def unique_path(folder: Path, filename: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    candidate = folder / safe_name(filename)
    if not candidate.exists():
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    short_hash = hashlib.sha256(filename.encode("utf-8", "ignore")).hexdigest()[:8]
    candidate = folder / f"{stem}_{short_hash}{suffix}"
    counter = 2
    while candidate.exists():
        candidate = folder / f"{stem}_{short_hash}_{counter}{suffix}"
        counter += 1
    return candidate


def save_streamlit_upload(uploaded, destination: Path, max_bytes: int | None = None) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    size = int(getattr(uploaded, "size", 0) or 0)
    if max_bytes is not None and size > max_bytes:
        raise ValueError(f"Arquivo {uploaded.name} excede o limite configurado.")
    # getbuffer evita criar uma segunda cópia grande do upload no Python.
    with destination.open("wb") as f:
        view = uploaded.getbuffer()
        for offset in range(0, len(view), 1024 * 1024):
            f.write(view[offset:offset + 1024 * 1024])
    return destination


def stage_pdf_uploads(uploaded_files: Iterable, entry_dir: Path) -> list[Path]:
    staged: list[Path] = []
    for upload in uploaded_files:
        suffix = Path(upload.name).suffix.lower()
        if suffix != ".pdf":
            raise ValueError(f"Arquivo não PDF recebido na seleção de documentos: {upload.name}")
        target = unique_path(entry_dir, Path(upload.name).name)
        save_streamlit_upload(upload, target)
        staged.append(target)
    return staged


def extract_document_zip(uploaded, entry_dir: Path, *, max_files: int = MAX_PDF_FILES) -> tuple[list[Path], list[str]]:
    """Extract only PDF files from a user ZIP; rejects traversal, symlinks and zip bombs."""
    staged: list[Path] = []
    skipped: list[str] = []
    archive_path = entry_dir.parent / f"upload_{hashlib.sha256(uploaded.name.encode()).hexdigest()[:10]}.zip"
    save_streamlit_upload(uploaded, archive_path)
    total_uncompressed = 0
    try:
        with zipfile.ZipFile(archive_path) as zf:
            members = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                posix = PurePosixPath(info.filename.replace("\\", "/"))
                if posix.is_absolute() or ".." in posix.parts:
                    skipped.append(f"Caminho inseguro ignorado: {info.filename}")
                    continue
                # Unix symlink mode, if present.
                mode = (info.external_attr >> 16) & 0xFFFF
                if (mode & 0o170000) == 0o120000:
                    skipped.append(f"Link simbólico ignorado: {info.filename}")
                    continue
                ext = posix.suffix.lower()
                if ext != ".pdf":
                    continue
                total_uncompressed += int(info.file_size)
                if total_uncompressed > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                    raise ValueError("O ZIP ultrapassa o limite de 2 GB descompactados.")
                ratio = info.file_size / max(1, info.compress_size)
                if ratio > MAX_ARCHIVE_RATIO and info.file_size > 10 * 1024 * 1024:
                    raise ValueError(f"Possível ZIP-bomb detectado no arquivo {info.filename}.")
                members.append((info, posix.name))
            if len(members) > max_files:
                raise ValueError(f"O ZIP contém {len(members)} PDFs; o limite deste lote é {max_files}.")
            for info, base_name in members:
                target = unique_path(entry_dir, base_name)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        dst.write(chunk)
                staged.append(target)
    finally:
        archive_path.unlink(missing_ok=True)
    return staged, skipped


def inspect_pdf_batch(pdf_paths: list[Path]) -> dict:
    result = {"files": len(pdf_paths), "pages": 0, "bytes": 0, "invalid": [], "encrypted": []}
    if len(pdf_paths) > MAX_PDF_FILES:
        raise ValueError(f"O lote possui {len(pdf_paths)} PDFs; o limite configurado é {MAX_PDF_FILES}.")
    for path in pdf_paths:
        result["bytes"] += path.stat().st_size
        try:
            with engine.fitz.open(path) as doc:
                if doc.is_encrypted:
                    result["encrypted"].append(path.name)
                    continue
                if len(doc) == 0:
                    result["invalid"].append(path.name)
                    continue
                result["pages"] += len(doc)
        except Exception:
            result["invalid"].append(path.name)
    return result


def _all_files(folder: Path) -> list[Path]:
    if not folder.exists():
        return []
    return sorted(p for p in folder.rglob("*") if p.is_file())


def _create_split_zip_archives(file_pairs: list[tuple[Path, str]], output_dir: Path,
                               prefix: str, target_bytes: int = ZIP_PART_TARGET_BYTES) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    archives: list[Path] = []
    current_zip = None
    current_path = None
    estimated = 0
    part = 0
    try:
        for source, arcname in file_pairs:
            if not source.exists() or not source.is_file():
                continue
            size = source.stat().st_size
            if current_zip is None or (estimated and estimated + size > target_bytes):
                if current_zip is not None:
                    current_zip.close()
                part += 1
                current_path = output_dir / f"{prefix}_PARTE_{part:03d}.zip"
                current_zip = zipfile.ZipFile(current_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1)
                archives.append(current_path)
                estimated = 0
            current_zip.write(source, arcname=arcname)
            estimated += size
        if current_zip is not None:
            current_zip.close()
            current_zip = None
    except Exception:
        if current_zip is not None:
            current_zip.close()
        for path in archives:
            path.unlink(missing_ok=True)
        raise
    return archives


def build_output_archives(workspace: Path, operation: str = "PROCESSAMENTO") -> dict:
    """Create only the final dossier ZIP; no separate pending/continuity ZIP is produced."""
    output_dir = workspace / "DOWNLOADS"
    output_dir.mkdir(parents=True, exist_ok=True)
    dossier_pairs: list[tuple[Path, str]] = []

    for file_path in _all_files(engine.DOSSIER_DIR):
        rel = file_path.relative_to(engine.DOSSIER_DIR).as_posix()
        dossier_pairs.append((file_path, rel))

    for file_path in _all_files(engine.REPORT_DIR):
        rel = file_path.relative_to(engine.REPORT_DIR).as_posix()
        dossier_pairs.append((file_path, f"RELATORIOS/{rel}"))

    # Qualquer arquivo que não pôde ser movimentado por erro técnico é preservado
    # dentro do ZIP principal, nunca em um ZIP separado de pendências.
    for file_path in _all_files(engine.ENTRY_DIR):
        rel = file_path.relative_to(engine.ENTRY_DIR).as_posix()
        dossier_pairs.append((file_path, f"ARQUIVOS_NAO_MOVIMENTADOS/{rel}"))

    for file_path in _all_files(engine.PENDING_DIR):
        rel = file_path.relative_to(engine.PENDING_DIR).as_posix()
        dossier_pairs.append((file_path, f"ARQUIVOS_NAO_MOVIMENTADOS/PENDENTES_CONFERENCIA/{rel}"))

    summary = {
        "application": "Organizador Medicina Web 2.2.0",
        "operation": operation,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "warning": "Pacote de dados médicos confidenciais. Armazene somente em local autorizado.",
        "pending_archive": False,
    }
    summary_path = output_dir / "manifesto_dossies.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    dossier_pairs.append((summary_path, "CONTROLE/manifesto_dossies.json"))

    dossier_archives = _create_split_zip_archives(
        dossier_pairs, output_dir, "DOSSIES_PRONTOS"
    )

    return {
        "dossier_archives": dossier_archives,
        "dossier_files": len(dossier_pairs),
        "pending_files": len([p for p in _all_files(engine.PENDING_DIR) if p.suffix.lower() == ".pdf"]),
        "unassociated_asos": len([p for p in _all_files(engine.ENTRY_DIR) if p.suffix.lower() == ".pdf"]),
    }


def safe_read_file(path: Path, max_bytes: int = 80 * 1024 * 1024) -> bytes:
    size = path.stat().st_size
    if size > max_bytes:
        raise ValueError(f"O arquivo de download tem {size / (1024*1024):.1f} MB e excede o limite de leitura do navegador configurado.")
    return path.read_bytes()

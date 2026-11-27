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


def load_continuity_archive(uploaded_archives, workspace: Path) -> tuple[list[Path], list[Path], list[str]]:
    """Restore pending PDFs, unassociated ASOs and compact index from one or more prior ZIP parts."""
    pending_dir = engine.PENDING_DIR
    entry_dir = engine.ENTRY_DIR
    pending_dir.mkdir(parents=True, exist_ok=True)
    entry_dir.mkdir(parents=True, exist_ok=True)
    if not isinstance(uploaded_archives, (list, tuple)):
        uploaded_archives = [uploaded_archives]
    restored_pending: list[Path] = []
    restored_asos: list[Path] = []
    warnings: list[str] = []
    total = 0
    index_payload = None
    for archive_index, uploaded in enumerate(uploaded_archives, start=1):
        archive_path = workspace / f"continuity_upload_{archive_index:03d}.zip"
        save_streamlit_upload(uploaded, archive_path)
        try:
            with zipfile.ZipFile(archive_path) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    posix = PurePosixPath(info.filename.replace("\\", "/"))
                    if posix.is_absolute() or ".." in posix.parts:
                        warnings.append(f"Caminho inseguro ignorado: {info.filename}")
                        continue
                    mode = (info.external_attr >> 16) & 0xFFFF
                    if (mode & 0o170000) == 0o120000:
                        warnings.append(f"Link simbólico ignorado: {info.filename}")
                        continue
                    ratio = info.file_size / max(1, info.compress_size)
                    if ratio > MAX_ARCHIVE_RATIO and info.file_size > 10 * 1024 * 1024:
                        raise ValueError(f"Possível ZIP-bomb detectado em {info.filename}.")
                    normalized = [part.upper() for part in posix.parts]
                    if len(normalized) >= 2 and normalized[0] == "PENDENTES_CONFERENCIA" and posix.suffix.lower() == ".pdf":
                        folder, target_list = pending_dir, restored_pending
                    elif len(normalized) >= 2 and normalized[0] == "ASOS_NAO_ASSOCIADOS" and posix.suffix.lower() == ".pdf":
                        folder, target_list = entry_dir, restored_asos
                    elif len(normalized) >= 2 and normalized[0] == "CONTROLE" and normalized[-1] == "INDICE_PENDENCIAS.JSON":
                        if info.file_size > 25 * 1024 * 1024:
                            warnings.append("Índice de pendências muito grande; será recriado durante a análise.")
                            continue
                        index_payload = zf.read(info)
                        continue
                    else:
                        continue
                    total += info.file_size
                    if total > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                        raise ValueError("O pacote de continuidade ultrapassa 2 GB descompactados.")
                    if len(restored_pending) + len(restored_asos) >= MAX_PDF_FILES:
                        raise ValueError(f"O pacote de continuidade ultrapassa o limite de {MAX_PDF_FILES} PDFs.")
                    target = unique_path(folder, posix.name)
                    with zf.open(info, "r") as src, target.open("wb") as dst:
                        while True:
                            chunk = src.read(1024 * 1024)
                            if not chunk:
                                break
                            dst.write(chunk)
                    target_list.append(target)
        finally:
            archive_path.unlink(missing_ok=True)

    if index_payload:
        try:
            records = json.loads(index_payload.decode("utf-8"))
            if not isinstance(records, list):
                raise ValueError("Formato de índice inválido")
            engine.init_db()
            with engine.db_connect() as con:
                for record in records:
                    if not isinstance(record, dict):
                        continue
                    sha = str(record.get("sha256", ""))
                    original_name = str(record.get("original_name", ""))
                    metadata_json = record.get("metadata_json", "")
                    indexed_at = str(record.get("indexed_at", ""))
                    if len(sha) != 64 or not isinstance(metadata_json, str):
                        continue
                    con.execute(
                        "INSERT OR REPLACE INTO pending_document_index(sha256,original_name,metadata_json,indexed_at) VALUES(?,?,?,?)",
                        (sha, original_name, metadata_json, indexed_at or datetime.now().isoformat()),
                    )
                con.commit()
        except Exception as exc:
            warnings.append(f"Índice anterior não pôde ser recuperado; os documentos serão indexados novamente: {exc}")
    return restored_pending, restored_asos, warnings


def export_pending_index() -> bytes:
    engine.init_db()
    if not engine.PENDING_DIR.exists():
        return b"[]"
    pending_hashes = set()
    for path in engine.PENDING_DIR.glob("*.pdf"):
        try:
            pending_hashes.add(engine.file_sha256(path))
        except Exception:
            pass
    rows = []
    with engine.db_connect() as con:
        for sha, original_name, metadata_json, indexed_at in con.execute(
            "SELECT sha256,original_name,metadata_json,indexed_at FROM pending_document_index"
        ):
            if sha in pending_hashes:
                rows.append({
                    "sha256": sha,
                    "original_name": original_name,
                    "metadata_json": metadata_json,
                    "indexed_at": indexed_at,
                })
    return json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8")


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
    """Create downloadable dossier parts and a continuity archive for future ASO completion."""
    output_dir = workspace / "DOWNLOADS"
    output_dir.mkdir(parents=True, exist_ok=True)
    dossier_pairs: list[tuple[Path, str]] = []
    for folder in _all_files(engine.DOSSIER_DIR):
        rel = folder.relative_to(engine.DOSSIER_DIR).as_posix()
        dossier_pairs.append((folder, rel))
    for folder in _all_files(engine.REPORT_DIR):
        rel = folder.relative_to(engine.REPORT_DIR).as_posix()
        dossier_pairs.append((folder, f"RELATORIOS/{rel}"))
    for folder in _all_files(engine.ENTRY_DIR):
        rel = folder.relative_to(engine.ENTRY_DIR).as_posix()
        dossier_pairs.append((folder, f"ARQUIVOS_NAO_MOVIMENTADOS/{rel}"))

    summary = {
        "application": "Organizador Medicina Web 2.0",
        "operation": operation,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "warning": "Pacote de dados médicos confidenciais. Armazene somente em local autorizado.",
    }
    summary_path = output_dir / "manifesto_dossies.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    dossier_pairs.append((summary_path, "CONTROLE/manifesto_dossies.json"))
    dossier_archives = _create_split_zip_archives(dossier_pairs, output_dir, "DOSSIES_PRONTOS")

    continuity_pairs: list[tuple[Path, str]] = []
    for path in _all_files(engine.PENDING_DIR):
        rel = path.relative_to(engine.PENDING_DIR).as_posix()
        continuity_pairs.append((path, f"PENDENTES_CONFERENCIA/{rel}"))
    for path in _all_files(engine.ENTRY_DIR):
        rel = path.relative_to(engine.ENTRY_DIR).as_posix()
        continuity_pairs.append((path, f"ASOS_NAO_ASSOCIADOS/{rel}"))
    index_path = output_dir / "indice_pendencias.json"
    index_path.write_bytes(export_pending_index())
    continuity_pairs.append((index_path, "CONTROLE/indice_pendencias.json"))
    continuity_manifest = output_dir / "manifesto_continuidade.json"
    continuity_manifest.write_text(json.dumps({
        "application": "Organizador Medicina Web 2.0",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "pending_pdf_count": len([p for p in _all_files(engine.PENDING_DIR) if p.suffix.lower() == ".pdf"]),
        "unassociated_aso_count": len([p for p in _all_files(engine.ENTRY_DIR) if p.suffix.lower() == ".pdf"]),
        "instruction": "Na próxima complementação, envie este ZIP, a planilha Benner atualizada e os novos ASOs.",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    continuity_pairs.append((continuity_manifest, "CONTROLE/manifesto_continuidade.json"))
    continuity_archives = _create_split_zip_archives(continuity_pairs, output_dir, "CONTINUIDADE_PENDENCIAS")

    return {
        "dossier_archives": dossier_archives,
        "continuity_archives": continuity_archives,
        "dossier_files": len(dossier_pairs),
        "pending_files": len([p for p in _all_files(engine.PENDING_DIR) if p.suffix.lower() == ".pdf"]),
        "unassociated_asos": len([p for p in _all_files(engine.ENTRY_DIR) if p.suffix.lower() == ".pdf"]),
    }


def safe_read_file(path: Path, max_bytes: int = 80 * 1024 * 1024) -> bytes:
    size = path.stat().st_size
    if size > max_bytes:
        raise ValueError(f"O arquivo de download tem {size / (1024*1024):.1f} MB e excede o limite de leitura do navegador configurado.")
    return path.read_bytes()
